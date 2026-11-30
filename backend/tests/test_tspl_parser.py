"""Self-check for the Galaxy BS44 TSPL packing-slip parser.

Plain asserts (no pytest dependency). Run from the backend directory:

    python tests/test_tspl_parser.py

Fixtures are kept strictly separate:

  * Fixture A — the ACTUAL 1103-byte TCP capture (400+400+303 bytes).
  * Fixture B — the ACTUAL printed sticker values, but with SYNTHETIC TSPL
    bytes generated here because its raw TCP bytes were never captured.

Nothing in this file writes to the ERP database.
"""
import os
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.schemas import WeighingTransactionIn  # noqa: E402
from app.services.product_core_mapping import derive_core_size_mm  # noqa: E402
from app.services.tspl_parser import (  # noqa: E402
    FrameTooLargeError, IncompleteFrameError, TspFrameBuffer,
    make_transaction_id, parse_chunks, parse_frame,
)

# ---------------------------------------------------------------------------
# Fixture A — real captured bytes from the converter (do not edit these hexes)
# ---------------------------------------------------------------------------
FIXTURE_A_HEX = [
    "3C-78-70-6D-6C-3E-3C-70-61-67-65-20-71-75-61-6E-74-69-74-79-3D-27-30-27-20-70-69-74-63-68-3D-27-37-35-2E-31-20-6D-6D-27-3E-3C-2F-78-70-6D-6C-3E-53-49-5A-45-20-39-37-2E-35-20-6D-6D-2C-20-37-35-2E-31-20-6D-6D-0D-0A-47-41-50-20-33-20-6D-6D-2C-20-30-20-6D-6D-0D-0A-44-49-52-45-43-54-49-4F-4E-20-30-2C-30-0D-0A-52-45-46-45-52-45-4E-43-45-20-30-2C-30-0D-0A-4F-46-46-53-45-54-20-30-20-6D-6D-0D-0A-53-45-54-20-50-45-45-4C-20-4F-46-46-0D-0A-53-45-54-20-43-55-54-54-45-52-20-4F-46-46-0D-0A-53-45-54-20-50-41-52-54-49-41-4C-5F-43-55-54-54-45-52-20-4F-46-46-0D-0A-3C-78-70-6D-6C-3E-3C-2F-70-61-67-65-3E-3C-2F-78-70-6D-6C-3E-3C-78-70-6D-6C-3E-3C-70-61-67-65-20-71-75-61-6E-74-69-74-79-3D-27-31-27-20-70-69-74-63-68-3D-27-37-35-2E-31-20-6D-6D-27-3E-3C-2F-78-70-6D-6C-3E-53-45-54-20-54-45-41-52-20-4F-4E-0D-0A-43-4C-53-0D-0A-42-4F-58-20-31-34-2C-31-37-2C-37-36-32-2C-35-38-38-2C-33-0D-0A-42-41-52-20-31-36-2C-35-30-39-2C-20-37-34-36-2C-20-33-0D-0A-43-4F-44-45-50-41-47-45-20-31-32-35-32-0D-0A-45-52-41-53-45-20-32-33-36-2C-35-32-34-2C-33-30-35-2C-34-36-0D-0A-54-45-58-54-20-35-34-30-2C-35-36-39-2C-22-30-22-2C-31-38-30-2C-31-37-2C-31-33-2C-22-50-41-43-4B-49-4E-47-20-53-4C-49-50-22-0D-0A-52-45-56-45-52-53-45-20-32",
    "33-36-2C-35-32-34-2C-33-30-35-2C-34-36-0D-0A-54-45-58-54-20-37-33-35-2C-34-39-34-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-50-72-6F-64-75-63-74-3A-22-0D-0A-54-45-58-54-20-37-33-35-2C-34-34-30-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-42-6F-78-20-4E-6F-3A-22-0D-0A-54-45-58-54-20-34-32-34-2C-34-34-30-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-53-69-7A-65-3A-22-0D-0A-54-45-58-54-20-37-33-35-2C-33-38-34-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-47-72-61-64-65-3A-22-0D-0A-54-45-58-54-20-34-32-37-2C-33-38-34-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-44-61-74-65-3A-22-0D-0A-54-45-58-54-20-37-33-35-2C-33-32-39-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-4D-69-63-72-6F-6E-3A-22-0D-0A-54-45-58-54-20-37-33-35-2C-31-30-39-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-52-65-6D-61-72-6B-3A-22-0D-0A-42-4F-58-20-32-34-2C-33-37-2C-37-34-32-2C-31-32-36-2C-33-0D-0A-54-45-58-54-20-35-39-39-2C-34-39-34-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-53-54-52-45-54-43-48-20-46-49-4C-4D-20-2D-20-4C-22-0D-0A-54-45-58-54-20-35-39-39-2C-34-34-30-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-20-20-20-34-32-22-0D-0A-54-45-58-54-20-33-33-37-2C-34-34-30-2C-22-30-22-2C-31-38",
    "30-2C-31-32-2C-31-32-2C-22-35-30-30-22-0D-0A-54-45-58-54-20-35-39-39-2C-33-38-34-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-4D-47-22-0D-0A-54-45-58-54-20-33-33-37-2C-33-38-34-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-32-34-2F-31-31-2F-32-30-32-36-20-54-75-65-22-0D-0A-54-45-58-54-20-35-39-39-2C-33-32-39-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-35-31-22-0D-0A-54-45-58-54-20-37-33-35-2C-32-37-34-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-57-65-69-67-68-74-3A-22-0D-0A-54-45-58-54-20-35-39-39-2C-32-37-31-2C-22-30-22-2C-31-38-30-2C-31-32-2C-31-32-2C-22-20-20-33-2E-32-37-30-20-6B-67-22-0D-0A-42-41-52-43-4F-44-45-20-36-39-33-2C-32-31-31-2C-22-31-32-38-4D-22-2C-36-32-2C-30-2C-31-38-30-2C-34-2C-38-2C-22-21-31-30-34-33-2E-32-37-30-22-0D-50-52-49-4E-54-20-31-2C-31-0D-0A-3C-78-70-6D-6C-3E-3C-2F-70-61-67-65-3E-3C-2F-78-70-6D-6C-3E-3C-78-70-6D-6C-3E-3C-65-6E-64-2F-3E-3C-2F-78-70-6D-6C-3E",
]

FIXTURE_A_CHUNKS = [bytes.fromhex(h.replace("-", "")) for h in FIXTURE_A_HEX]

# ---------------------------------------------------------------------------
# Fixture B — ACTUAL sticker values, SYNTHETIC TSPL bytes (raw bytes unavailable)
# ---------------------------------------------------------------------------
SYNTHETIC_FIXTURE_B = (
    "<xpml><page quantity='1' pitch='75.1 mm'></xpml>\r\n"
    'TEXT 735,494,"0",180,12,12,"Product:"\r\n'
    'TEXT 735,440,"0",180,12,12,"Box No:"\r\n'
    'TEXT 424,440,"0",180,12,12,"Size:"\r\n'
    'TEXT 735,384,"0",180,12,12,"Grade:"\r\n'
    'TEXT 427,384,"0",180,12,12,"Date:"\r\n'
    'TEXT 735,329,"0",180,12,12,"Micron:"\r\n'
    'TEXT 735,109,"0",180,12,12,"Remark:"\r\n'
    'TEXT 735,274,"0",180,12,12,"Weight:"\r\n'
    'TEXT 599,494,"0",180,12,12,"STRETCH FILM - S"\r\n'
    'TEXT 599,440,"0",180,12,12,"6"\r\n'
    'TEXT 337,440,"0",180,12,12,"500"\r\n'
    'TEXT 599,384,"0",180,12,12,"hg"\r\n'
    'TEXT 337,384,"0",180,12,12,"23/11/2026 Mon"\r\n'
    'TEXT 599,329,"0",180,12,12,"23"\r\n'
    'TEXT 599,271,"0",180,12,12,"  30.680 kg"\r'          # bare CR separator
    'BARCODE 693,211,"128M",62,0,180,4,8,"NOT-VISIBLE-ON-STICKER"\r\n'
    "PRINT 1,1\r\n"
    "<xpml></page></xpml><xpml><end/></xpml>"
).encode("cp1252")


def fixture_with_time_value(value: str) -> bytes:
    """Synthetic slip with an explicit Time label + matching value TEXT."""
    text = SYNTHETIC_FIXTURE_B.decode("cp1252")
    text = text.replace('TEXT 735,109,"0",180,12,12,"Remark:"\r\n',
                        'TEXT 735,109,"0",180,12,12,"Time:"\r\n', 1)
    marker = 'BARCODE 693,211,"128M",62,0,180,4,8,"NOT-VISIBLE-ON-STICKER"\r\n'
    value_line = f'TEXT 599,109,"0",180,12,12,"{value}"\r\n'
    return text.replace(marker, value_line + marker, 1).encode("cp1252")


# ---------------------------------------------------------------------------
def test_fixture_a_real_bytes():
    assert [len(c) for c in FIXTURE_A_CHUNKS] == [400, 400, 303]
    slips = parse_chunks(FIXTURE_A_CHUNKS)
    assert len(slips) == 1, "the 3 TCP chunks must form ONE print job"
    s = slips[0]
    assert s.product == "STRETCH FILM - L"
    assert s.box_number == "42"
    assert s.size == "500"
    assert s.grade == "MG"
    assert s.production_date == date(2026, 11, 24)
    assert s.micron == "51"
    assert abs(s.gross_weight - 3.270) < 1e-9
    assert s.remark == ""
    assert s.barcode_payload == "!1043.270"
    assert len(bytes.fromhex(s.raw_hex)) == 1103
    assert s.raw_hex.startswith("3c786d6c") or s.raw_hex.startswith("3c78706d6c")

    payload = s.to_payload(transaction_id=make_transaction_id(s.machine_id, bytes.fromhex(s.raw_hex)))
    WeighingTransactionIn(**payload)                     # schema-compatible
    assert payload["barcode"] is None                    # weight-like payload is not an id
    assert "1043.270" not in payload["transaction_id"]
    assert payload["gross_weight"] > 0


def test_chunk_splits_mid_command():
    raw = b"".join(FIXTURE_A_CHUNKS)
    # One byte at a time is the harshest split (covers REVERSE 2|36 and 18|0).
    slips = parse_chunks([raw[i:i + 1] for i in range(len(raw))])
    assert len(slips) == 1
    assert slips[0].box_number == "42"
    assert abs(slips[0].gross_weight - 3.270) < 1e-9


def test_fixture_b_synthetic():
    s = parse_frame(SYNTHETIC_FIXTURE_B)
    assert s.product == "STRETCH FILM - S"
    assert s.box_number == "6"
    assert s.size == "500"
    assert s.grade == "hg"
    assert s.production_date == date(2026, 11, 23)
    assert s.micron == "23"
    assert abs(s.gross_weight - 30.680) < 1e-9
    assert s.remark == ""
    assert s.barcode_payload == "NOT-VISIBLE-ON-STICKER"   # synthetic marker


def test_parser_payload_derives_core_but_keeps_film_size():
    # Fixture A: suffix L => 10 mm core; printed Size 500 stays the FILM size.
    a = parse_chunks(FIXTURE_A_CHUNKS)[0]
    payload_a = a.to_payload(transaction_id=make_transaction_id(a.machine_id, b"raw"))
    assert payload_a["core_size_mm"] == 10
    assert payload_a["size"] == "500"
    WeighingTransactionIn(**payload_a)

    # Fixture B: suffix S => 6 mm core.
    b = parse_frame(SYNTHETIC_FIXTURE_B)
    payload_b = b.to_payload(transaction_id="synthetic-1")
    assert payload_b["core_size_mm"] == 6
    assert payload_b["size"] == "500"

    # Unknown/legacy names never produce a guessed core.
    assert derive_core_size_mm("Stretch Film 400") is None
    assert derive_core_size_mm("STRETCH FILM - XX") is None


def test_incomplete_and_oversize_frames():
    buffer = TspFrameBuffer()
    assert buffer.feed(FIXTURE_A_CHUNKS[0]) == []
    partial = buffer.flush()
    assert len(partial) == 1
    try:
        parse_frame(partial[0])
    except IncompleteFrameError:
        pass
    else:
        raise AssertionError("incomplete frame must be reported, not parsed")

    small = TspFrameBuffer(max_bytes=16)
    try:
        small.feed(b"x" * 17)
    except FrameTooLargeError:
        pass
    else:
        raise AssertionError("oversize unterminated buffer must be rejected")


def test_transaction_id_is_deterministic_and_independent_of_barcode():
    raw = b"".join(FIXTURE_A_CHUNKS)
    a = make_transaction_id("BS44", raw)
    b = make_transaction_id("BS44", raw)
    assert a == b and a.startswith("BS44-") and "1043.270" not in a
    assert a != make_transaction_id("BS44", raw + b" ")


def test_machine_timestamp_capture_and_utc_normalization():
    # Real captured stickers have only a printed DATE — never invent a time.
    for raw in (b"".join(FIXTURE_A_CHUNKS), SYNTHETIC_FIXTURE_B):
        slip = parse_frame(raw)
        assert slip.weighed_at is None
        assert slip.to_payload(transaction_id="x")["weighed_at"] is None

    # Labeled clock is interpreted in IST and stored as UTC.
    slip = parse_frame(fixture_with_time_value("14:05:33"))
    assert slip.weighed_at == datetime(2026, 11, 23, 8, 35, 33, tzinfo=timezone.utc)
    payload = slip.to_payload(transaction_id="x")
    assert payload["weighed_at"] == "2026-11-23T08:35:33+00:00"
    assert payload["weighed_at_source"] == "MACHINE_TSPL"

    # A full printed timestamp with explicit offset is honoured as-is.
    slip = parse_frame(fixture_with_time_value("2026-11-23T14:05:33+05:30"))
    assert slip.weighed_at == datetime(2026, 11, 23, 8, 35, 33, tzinfo=timezone.utc)


if __name__ == "__main__":
    test_fixture_a_real_bytes()
    test_chunk_splits_mid_command()
    test_fixture_b_synthetic()
    test_parser_payload_derives_core_but_keeps_film_size()
    test_incomplete_and_oversize_frames()
    test_transaction_id_is_deterministic_and_independent_of_barcode()
    test_machine_timestamp_capture_and_utc_normalization()
    print("TSPL parser self-check passed.")
