"""Plain-text Galaxy BS44 weighing report support (additive to TSPL/XPML).

The machine currently sends a short ASCII report framed by dashed lines rather
than an XPML print job. This module deliberately reuses the existing
``ParsedPackingSlip`` payload shape, so tare lookup, net-weight calculation,
queueing, dedupe and ERP forwarding remain unchanged.

Framing is delimiter-based (40 hyphens + line ending), not dependent on TCP
connection closure. Partial delimiters are retained across fragmented chunks.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timezone
from typing import Any

from .tspl_parser import (
    DEFAULT_ENCODING, DEFAULT_MACHINE_ID, END_MARKER, IST, MAX_FRAME_BYTES,
    FrameFeedResult, ParsedPackingSlip, TspParseError,
)

_DASH_LINE_RE = re.compile(rb"-{40}(?:\r\n|\n)")
_WEIGHT_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*kg\b", re.I)
_DATE_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
_TIME_RE = re.compile(
    r"^\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])?\s*$"
)
class AsciiReportError(TspParseError):
    """Controlled ASCII report parse failure."""


def _label_key(line: str) -> str:
    """Normalize a printed label: 'PLU NAME:' -> 'PLUNAME'."""
    head = line.split(":", 1)[0]
    return re.sub(r"[^A-Z0-9]", "", head.upper())


def _fields(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in re.split(r"\r\n|\r|\n", text):
        if ":" not in line:
            continue
        key = _label_key(line)
        if key:
            out[key] = line.split(":", 1)[1].strip()
    return out


def is_ascii_report(raw: bytes) -> bool:
    """Return True only for a complete-looking plain-text weighing report.

    Requiring both the framing and the distinctive labels prevents malformed
    XPML data from being silently reinterpreted as an ASCII report.
    """
    if not raw or b"<xpml" in raw.lower():
        return False
    if len(_DASH_LINE_RE.findall(raw)) < 2:
        return False
    fields = _fields(raw.decode(DEFAULT_ENCODING, errors="replace"))
    return all(key in fields for key in ("PLUNAME", "SERIALNO", "SIZE",
                                         "GROSSWEIGHT"))


def _required(fields: dict[str, str], key: str, label: str) -> str:
    value = (fields.get(key) or "").strip()
    if not value:
        raise AsciiReportError(f"Missing mandatory field: {label}")
    return value


def _parse_production_date(value: str) -> date:
    match = _DATE_RE.search(value or "")
    if match is None:
        raise AsciiReportError(f"Unparseable Start Date: {value!r}")
    try:
        return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    except ValueError as exc:
        raise AsciiReportError(f"Invalid Start Date: {value!r}") from exc


def _parse_start_time(value: str) -> time:
    match = _TIME_RE.match(value or "")
    if match is None:
        raise AsciiReportError(f"Unparseable Start Time: {value!r}")
    hour = int(match.group(1))
    minute = int(match.group(2))
    second = int(match.group(3) or 0)
    meridiem = (match.group(4) or "").upper()
    if meridiem:
        if hour < 1 or hour > 12:
            raise AsciiReportError(f"Invalid Start Time hour: {value!r}")
        if meridiem == "PM" and hour != 12:
            hour += 12
        elif meridiem == "AM" and hour == 12:
            hour = 0
    if not (0 <= hour <= 23 and 0 <= second <= 59):
        raise AsciiReportError(f"Invalid Start Time: {value!r}")
    return time(hour, minute, second)


def parse_ascii_report(
    raw: bytes, *, encoding: str = DEFAULT_ENCODING,
    machine_id: str = DEFAULT_MACHINE_ID,
) -> ParsedPackingSlip:
    """Parse one complete dashed-line ASCII weighing report."""
    if not is_ascii_report(raw):
        raise AsciiReportError("Not a recognized ASCII weighing report")

    text = raw.decode(encoding, errors="replace")
    fields = _fields(text)

    product = _required(fields, "PLUNAME", "PLU NAME")
    box_number = _required(fields, "SERIALNO", "Serial No.")
    size = _required(fields, "SIZE", "Size")
    gross_text = _required(fields, "GROSSWEIGHT", "Gross Weight")
    weight_match = _WEIGHT_RE.search(gross_text)
    if weight_match is None:
        raise AsciiReportError(f"No 'n.nnn kg' gross weight in {gross_text!r}")
    gross_weight = float(weight_match.group(1))
    if gross_weight <= 0:
        raise AsciiReportError("Gross Weight must be greater than zero")

    production_date = (
        _parse_production_date(fields.get("STARTDATE", ""))
        if fields.get("STARTDATE") else date.today()
    )
    weighed_at: datetime | None = None
    if fields.get("STARTTIME"):
        weighed_at = datetime.combine(
            production_date, _parse_start_time(fields["STARTTIME"]), tzinfo=IST
        ).astimezone(timezone.utc)

    batch = (fields.get("BATCHNO") or "").strip()
    return ParsedPackingSlip(
        product=product,
        box_number=box_number,
        size=size,
        grade=(fields.get("GRADE") or "").strip(),
        micron=(fields.get("MICRON") or "").strip(),
        production_date=production_date,
        gross_weight=gross_weight,
        remark=f"Batch No: {batch}" if batch else "",
        barcode_payload="",             # no unique barcode in this format
        raw_text=text,
        raw_hex=raw.hex(),
        machine_id=machine_id,
        weighed_at=weighed_at,
        weighed_at_source="MACHINE_ASCII" if weighed_at is not None else "",
    )


class DualFrameBuffer:
    """Frame both XPML jobs and dashed-line ASCII reports per TCP connection.

    The public contract mirrors ``TspFrameBuffer`` so the existing
    ``TcpReceiver._client_loop()`` needs no other changes.
    """

    def __init__(self, *, max_bytes: int = MAX_FRAME_BYTES):
        self.max_bytes = max_bytes
        self._buffer = bytearray()
        self.last_feed = FrameFeedResult()

    def feed_detailed(self, chunk: bytes) -> FrameFeedResult:
        if not chunk:
            self.last_feed = FrameFeedResult()
            return self.last_feed

        self._buffer.extend(chunk)
        frames: list[bytes] = []

        # Existing XPML jobs retain their original exact terminator behavior.
        marker = END_MARKER.encode("ascii")
        while True:
            index = self._buffer.find(marker)
            if index < 0:
                break
            end = index + len(marker)
            frames.append(bytes(self._buffer[:end]))
            del self._buffer[:end]

        # Then extract delimiter-framed ASCII reports from the remaining bytes.
        while True:
            frame = self._next_ascii_frame()
            if frame is None:
                break
            frames.append(frame)

        oversized = b""
        if len(self._buffer) > self.max_bytes:
            oversized = bytes(self._buffer)
            self._buffer.clear()

        self.last_feed = FrameFeedResult(frames=frames,
                                         oversized_incomplete=oversized)
        return self.last_feed

    def feed(self, chunk: bytes) -> list[bytes]:
        return self.feed_detailed(chunk).frames

    def _next_ascii_frame(self) -> bytes | None:
        while True:
            header = _DASH_LINE_RE.search(self._buffer)
            if header is None:
                return None
            trailer = _DASH_LINE_RE.search(self._buffer, header.end())
            if trailer is None:
                return None

            # Preserve an optional NUL byte immediately before the header so
            # the raw frame remains byte-for-byte identical for dedupe.
            start = header.start()
            if start > 0 and self._buffer[start - 1] == 0:
                start -= 1
            candidate = bytes(self._buffer[start:trailer.end()])
            if is_ascii_report(candidate):
                del self._buffer[:trailer.end()]
                return candidate

            # A dashed block that is not a weighing report is not allowed to
            # stall a later valid report in the same stream.
            del self._buffer[:header.end()]

    @property
    def pending_bytes(self) -> int:
        return len(self._buffer)

    def flush(self) -> list[bytes]:
        if not self._buffer:
            return []
        raw = bytes(self._buffer)
        self._buffer.clear()
        return [raw]
