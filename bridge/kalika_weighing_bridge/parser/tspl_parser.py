"""TSPL/TSPL2 packing-slip parser for the Galaxy BS44 label stream.

The Galaxy BS44 drives a TSC TDP-244 Pro and sends the *entire label print job*
over RS232; the USR-TCP232-302 forwards those bytes over TCP. One print job is
NOT one TCP chunk (PackLen=400 splits it), and it is NOT a plain weight string.

This module is deliberately free of database/auth dependencies. It converts raw
bytes into the standard internal weighing payload shape used by
``services.weighing_service.ingest_weighing_transaction``. It never invents a
product, a tare, a net weight or a barcode identity.

Key rules:
  * buffer per TCP connection until ``<xpml><end/></xpml>`` (complete job);
  * use only the ``quantity='1'`` data page, ignore the setup page;
  * pair each printed label (``Product:``, ``Box No:``, …) with the value TEXT
    command on the same row (y tolerance needed: ``Weight:`` y=274, value y=271);
  * keep a blank Remark as an empty string;
  * keep the original BARCODE payload for AUDIT only — a weight-like value such
    as ``!1043.270`` must never become the unique ``barcode`` field or the
    dedupe anchor; a separate transaction id is generated from the raw job.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

END_MARKER = "<xpml><end/></xpml>"
DEFAULT_ENCODING = "cp1252"          # CODEPAGE 1252 in the stream; sample is ASCII
DEFAULT_MACHINE_ID = "BS44"
Y_TOLERANCE = 5                      # px; Weight label/value differ by 3 px
MAX_FRAME_BYTES = 64 * 1024          # guard against an unbounded TCP buffer
IST = timezone(timedelta(hours=5, minutes=30))   # Asia/Kolkata has no DST


from .core_mapping import derive_core_size_mm


class TspParseError(ValueError):
    """Base class for controlled parser failures (logged, never fatal)."""


class IncompleteFrameError(TspParseError):
    """Job is missing its end marker — wait for more bytes or log and drop."""


class FrameTooLargeError(TspParseError):
    """Buffer exceeded the configured limit; caller should log and reset."""


class DataPageNotFoundError(TspParseError):
    """No ``quantity>0`` XPML page found in the captured job."""


class WeightNotFoundError(TspParseError):
    """No numeric ``n.nnn kg`` value found on the Weight row."""


@dataclass(frozen=True)
class TextItem:
    x: int
    y: int
    value: str


@dataclass(frozen=True)
class ParsedPackingSlip:
    """One complete packing slip, already mapped to ERP field names."""

    product: str
    box_number: str
    size: str
    grade: str
    micron: str
    production_date: date
    gross_weight: float
    remark: str
    barcode_payload: str             # AUDIT ONLY — never copied to `barcode`
    raw_text: str
    raw_hex: str
    machine_id: str = DEFAULT_MACHINE_ID
    # UTC instant captured from the sticker (if any). None means the sender must
    # fall back to its first-received timestamp; it is NEVER replaced later.
    weighed_at: datetime | None = None
    weighed_at_source: str = ""

    def to_payload(
        self, *, transaction_id: str, product_id: int | None = None,
        item_code: str = "", core_size_mm: int | None = None,
    ) -> dict[str, Any]:
        """Build a ``WeighingTransactionIn``-compatible dict.

        ``barcode`` is intentionally None: the printed payload is weight-like
        and is not a unique identifier. Core size is derived from the product
        suffix (S=6, M=8, L=10, XL=12) unless the caller overrides it. Film
        ``size`` is left untouched. Product master/tare resolution happens in
        the business service, not here.
        """
        payload: dict[str, Any] = {
            "product": self.product,
            "size": self.size,
            "core_size_mm": (core_size_mm if core_size_mm is not None
                             else derive_core_size_mm(self.product)),
            "grade": self.grade,
            "micron": self.micron,
            "production_date": self.production_date,
            "box_number": self.box_number,
            "gross_weight": self.gross_weight,
            "remark": self.remark,
            "barcode": None,
            "transaction_id": transaction_id,
            "machine_id": self.machine_id,
            "weighed_at": (self.weighed_at.isoformat()
                           if self.weighed_at is not None else None),
            "weighed_at_source": self.weighed_at_source or (
                "MACHINE_TSPL" if self.weighed_at is not None else ""
            ),
        }
        if product_id is not None:
            payload["product_id"] = product_id
        if item_code:
            payload["item_code"] = item_code
        return payload


# ---------------------------------------------------------------------------
# Receive buffering
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FrameFeedResult:
    """Result of one TCP chunk feed.

    Complete frames are always returned before the oversized-incomplete guard
    is applied. The receiver must handle ``oversized_incomplete`` after it has
    processed ``frames`` so a valid job is never lost because a later job in
    the same TCP segment is malformed.
    """

    frames: list[bytes] = field(default_factory=list)
    oversized_incomplete: bytes = b""

    @property
    def has_oversized_incomplete(self) -> bool:
        return bool(self.oversized_incomplete)


class TspFrameBuffer:
    """Accumulate TCP chunks for ONE connection into complete print jobs."""

    def __init__(self, *, end_marker: str = END_MARKER,
                 max_bytes: int = MAX_FRAME_BYTES):
        self._marker = end_marker.encode("ascii")
        self.max_bytes = max_bytes
        self._buffer = bytearray()
        self.last_feed: FrameFeedResult = FrameFeedResult()

    def feed_detailed(self, chunk: bytes) -> FrameFeedResult:
        """Extract complete frames and report any oversized unterminated tail."""
        if not chunk:
            self.last_feed = FrameFeedResult()
            return self.last_feed

        self._buffer.extend(chunk)
        frames: list[bytes] = []
        while True:
            index = self._buffer.find(self._marker)
            if index < 0:
                break
            end = index + len(self._marker)
            frames.append(bytes(self._buffer[:end]))
            del self._buffer[:end]

        oversized = b""
        if len(self._buffer) > self.max_bytes:
            oversized = bytes(self._buffer)
            self._buffer.clear()

        self.last_feed = FrameFeedResult(frames=frames,
                                         oversized_incomplete=oversized)
        return self.last_feed

    def feed(self, chunk: bytes) -> list[bytes]:
        """Return complete frames; inspect ``last_feed`` for oversized data.

        ``feed_detailed()`` is preferred by receivers that need to count or log
        an oversized incomplete tail without losing the valid frames returned
        in the same call.
        """
        return self.feed_detailed(chunk).frames

    @property
    def pending_bytes(self) -> int:
        """Unterminated bytes buffered so far (used to time the next frame)."""
        return len(self._buffer)

    def flush(self) -> list[bytes]:
        """Return whatever is left (incomplete) at disconnect/shutdown."""
        if not self._buffer:
            return []
        raw = bytes(self._buffer)
        self._buffer.clear()
        return [raw]


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------
_PAGE_RE = re.compile(r"<xpml><page\b([^>]*)>", re.I)
_QUANTITY_RE = re.compile(r"quantity\s*=\s*['\"]?(\d+)", re.I)
_TEXT_RE = re.compile(
    # TEXT x,y,"font",rotation,xmult,ymult,"value"
    # (the sample uses "0",180,12,12 — three numeric params after the font)
    r'^\s*TEXT\s+(-?\d+)\s*,\s*(-?\d+)\s*,\s*"?-?\d+"?\s*,\s*\d+'
    r'\s*,\s*\d+\s*,\s*\d+\s*,\s*"(.*)"\s*$',
    re.I,
)
_BARCODE_RE = re.compile(r'^\s*BARCODE\b.*,\s*"([^"]*)"\s*$', re.I)
_WEIGHT_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*kg\b", re.I)
_DATE_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
_CLOCK_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?")
_TIMESTAMP_RE = re.compile(
    r"(?<!\d)(?:(?P<iso>\d{4}-\d{2}-\d{2})|(?P<dmy>\d{1,2}[/-]\d{1,2}[/-]\d{4}))"
    r"[ T]+(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?"
    r"\s*(?P<tz>Z|[+-]\d{2}:?\d{2})?",
    re.I,
)

_LABEL_FIELDS = {
    "product:": "product",
    "box no:": "box_number",
    "size:": "size",
    "grade:": "grade",
    "date:": "date",
    "micron:": "micron",
    "remark:": "remark",
    "weight:": "gross_weight",
    "time:": "weighing_time",
    "weigh time:": "weighing_time",
    "weighing time:": "weighing_time",
    "date time:": "weighing_datetime",
    "datetime:": "weighing_datetime",
    "timestamp:": "weighing_datetime",
}


def _data_page(text: str) -> str:
    for match in _PAGE_RE.finditer(text):
        quantity = _QUANTITY_RE.search(match.group(1))
        if not quantity or int(quantity.group(1)) <= 0:
            continue                      # quantity='0' = printer setup page
        end = text.find("</page>", match.end())
        return text[match.end(): end if end >= 0 else len(text)]
    raise DataPageNotFoundError("No XPML data page with quantity>0 was found")


def _text_items(page_text: str) -> list[TextItem]:
    items: list[TextItem] = []
    for line in re.split(r"\r\n|\r|\n", page_text):   # bare CR and CRLF both occur
        match = _TEXT_RE.match(line)
        if match is None:
            continue
        items.append(TextItem(int(match.group(1)), int(match.group(2)),
                              match.group(3).replace('""', '"')))
    return items


def _value_for_label(label: TextItem, values: list[TextItem]) -> str:
    candidates = [v for v in values
                  if v.x != label.x and abs(v.y - label.y) <= Y_TOLERANCE]
    if not candidates:
        return ""                         # e.g. blank Remark has no value TEXT
    candidates.sort(key=lambda v: (abs(v.y - label.y), abs(v.x - label.x)))
    return candidates[0].value.strip()


def _parse_date(raw: str) -> date:
    match = _DATE_RE.search(raw)
    if match is None:
        raise TspParseError(f"Unparseable production date: {raw!r}")
    try:
        return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    except ValueError as exc:
        raise TspParseError(f"Invalid production date: {raw!r}") from exc


def _parse_gross_weight(raw: str) -> float:
    match = _WEIGHT_RE.search(raw)
    if match is None:
        raise WeightNotFoundError(f"No 'n.nnn kg' gross weight in {raw!r}")
    return float(match.group(1))


def _to_utc(value: datetime) -> datetime:
    """Normalize a parsed instant to aware UTC (naive input means local IST)."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=IST)
    return value.astimezone(timezone.utc)


def _parse_clock(raw: str) -> time | None:
    match = _CLOCK_RE.search(raw or "")
    if match is None:
        return None
    return time(int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def _parse_timestamp_token(raw: str) -> datetime | None:
    """Parse a date+time token from printer data; return UTC or None.

    Naive machine clocks are interpreted as Asia/Kolkata because the Galaxy
    BS44 is configured in IST. An explicit ``Z``/offset is always honoured.
    """
    match = _TIMESTAMP_RE.search(raw or "")
    if match is None:
        return None
    if match.group("iso"):
        year, month, day = (int(part) for part in match.group("iso").split("-"))
    else:
        day, month, year = (int(part) for part in re.split(r"[/-]", match.group("dmy")))
    tz_text = (match.group("tz") or "").upper()
    tzinfo: timezone | None = None
    if tz_text:
        if tz_text == "Z":
            tzinfo = timezone.utc
        else:
            sign = 1 if tz_text[0] == "+" else -1
            digits = tz_text[1:].replace(":", "")
            tzinfo = timezone(sign * timedelta(hours=int(digits[:2]),
                                               minutes=int(digits[2:])))
    try:
        return _to_utc(datetime(year, month, day, int(match.group("hour")),
                                int(match.group("minute")),
                                int(match.group("second") or 0), tzinfo=tzinfo))
    except ValueError:
        return None


def _extract_weighed_at(labels: dict[str, TextItem], values: list[TextItem],
                        production_date: date) -> datetime | None:
    """Use an explicit machine timestamp, then a bare clock + printed date."""
    for field in ("weighing_datetime", "weighing_time"):
        label = labels.get(field)
        if label is None:
            continue
        raw = _value_for_label(label, values)
        if field == "weighing_datetime":
            stamped = _parse_timestamp_token(raw)
            if stamped is not None:
                return stamped
        clock = _parse_clock(raw)
        if clock is not None:
            return _to_utc(datetime.combine(production_date, clock))
    for item in values:
        stamped = _parse_timestamp_token(item.value)
        if stamped is not None:
            return stamped
    return None


def _barcode_payload(page_text: str) -> str:
    for line in re.split(r"\r\n|\r|\n", page_text):
        match = _BARCODE_RE.match(line)
        if match:
            return match.group(1).strip()
    return ""


def parse_frame(
    raw: bytes, *, encoding: str = DEFAULT_ENCODING,
    machine_id: str = DEFAULT_MACHINE_ID,
) -> ParsedPackingSlip:
    """Parse one complete print job (bytes ending at the end marker)."""
    text = raw.decode(encoding, errors="replace")
    if END_MARKER not in text:
        raise IncompleteFrameError(
            f"Print job is incomplete: {END_MARKER!r} not found"
        )
    page = _data_page(text)
    items = _text_items(page)
    labels: dict[str, TextItem] = {}
    values: list[TextItem] = []
    for item in items:
        field = _LABEL_FIELDS.get(item.value.strip().lower())
        if field:
            labels[field] = item
        else:
            values.append(item)

    missing = [f for f in ("product", "box_number", "size", "gross_weight")
               if f not in labels]
    if missing:
        raise TspParseError("Missing packing-slip labels: " + ", ".join(missing))

    printed_date = (_parse_date(_value_for_label(labels["date"], values))
                    if "date" in labels else date.today())
    weighed_at = _extract_weighed_at(labels, values, printed_date)

    return ParsedPackingSlip(
        product=_value_for_label(labels["product"], values),
        box_number=_value_for_label(labels["box_number"], values),
        size=_value_for_label(labels["size"], values),
        grade=_value_for_label(labels["grade"], values) if "grade" in labels else "",
        micron=_value_for_label(labels["micron"], values) if "micron" in labels else "",
        production_date=printed_date,
        gross_weight=_parse_gross_weight(
            _value_for_label(labels["gross_weight"], values)
        ),
        remark=_value_for_label(labels["remark"], values) if "remark" in labels else "",
        barcode_payload=_barcode_payload(page),
        raw_text=text,
        raw_hex=raw.hex(),
        machine_id=machine_id,
        weighed_at=weighed_at,
        weighed_at_source=("MACHINE_TSPL" if weighed_at is not None else ""),
    )


def make_transaction_id(machine_id: str, raw: bytes) -> str:
    """Deterministic per-print-job id, independent of the printed barcode.

    Identical bytes replayed by the converter produce the same id, so the
    existing dedupe path increments ``duplicate_count`` instead of creating a
    second ProductionRecord or stock movement.
    """
    digest = hashlib.sha256(raw).hexdigest()[:24]
    return f"{machine_id}-{digest}"


def parse_chunks(chunks: list[bytes], **kwargs: Any) -> list[ParsedPackingSlip]:
    """Convenience helper: feed ordered TCP chunks and return complete slips."""
    buffer = TspFrameBuffer()
    slips: list[ParsedPackingSlip] = []
    oversized = b""
    for chunk in chunks:
        result = buffer.feed_detailed(chunk)
        for frame in result.frames:
            slips.append(parse_frame(frame, **kwargs))
        if result.oversized_incomplete:
            oversized = result.oversized_incomplete
            break
    if oversized:
        raise FrameTooLargeError(
            f"Unterminated print job exceeded {buffer.max_bytes} bytes; "
            f"complete frames before the overflow were preserved"
        )
    return slips
