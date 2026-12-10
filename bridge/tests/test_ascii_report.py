"""ASCII weighing-report parser/framing tests. Plain asserts; no pytest.

Run from the repository root:

    python bridge/tests/test_ascii_report.py
"""
from __future__ import annotations

import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

BRIDGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BRIDGE_ROOT.parent
sys.path.insert(0, str(BRIDGE_ROOT))
sys.path.insert(0, str(REPO_ROOT / "backend"))

from kalika_weighing_bridge.bridge import WeighingBridge
from kalika_weighing_bridge.config import (
    BridgeConfig, ErpConfig, LoggingConfig, QueueConfig, ServerConfig,
)
from kalika_weighing_bridge.parser import (
    AsciiReportError, DualFrameBuffer, is_ascii_report, make_transaction_id,
    parse_ascii_report, parse_frame,
)


def _line(text: str) -> bytes:
    return text.encode("cp1252") + b"\r\n"


RAW = (
    b"\x00" + b"-" * 40 + b"\r\n"
    + _line("Batch No: 021226w")
    + _line("Serial No.:    19")
    + _line("Start Date: 03/12/2026 Thu")
    + _line("Start Time: 07:02:52 PM ")
    + _line("Size: 300")
    + _line("Grade: HG")
    + _line("Micron: 51")
    + _line("PLU NAME: STRETCH FILM - XL")
    + _line("Gross Weight:   4.905 kg")
    + b"-" * 40 + b"\r\n"
)


def _config(tmp: str):
    root = Path(tmp)
    return BridgeConfig(
        server=ServerConfig(host="127.0.0.1", port=0,
                            allowed_client_ips=("127.0.0.1",)),
        erp=ErpConfig(base_url="http://127.0.0.1:1", token_provider="text",
                      token="unit-token", timeout_seconds=3),
        queue=QueueConfig(db_path=root / "queue.sqlite3", retry_base_seconds=0.05,
                          retry_max_seconds=0.2, poll_seconds=0.05, dry_run=False),
        logging=LoggingConfig(level="ERROR", directory=root / "logs"),
    )


def test_parse_real_ascii_report():
    assert is_ascii_report(RAW)
    slip = parse_ascii_report(RAW)
    assert slip.product == "STRETCH FILM - XL"
    assert slip.box_number == "19"
    assert slip.size == "300"
    assert slip.grade == "HG"
    assert slip.micron == "51"
    assert slip.production_date == date(2026, 12, 3)
    assert slip.gross_weight == 4.905
    assert slip.remark == "Batch No: 021226w"
    assert slip.weighed_at == datetime(2026, 12, 3, 13, 32, 52,
                                       tzinfo=timezone.utc)
    assert slip.weighed_at_source == "MACHINE_ASCII"

    payload = slip.to_payload(transaction_id="TEST-UID")
    assert payload["core_size_mm"] == 12
    assert payload["barcode"] is None
    assert payload["box_number"] == "19"
    assert payload["gross_weight"] == 4.905


def test_fragmented_report_is_only_emitted_after_trailer():
    buf = DualFrameBuffer()
    frames = []
    for index, byte in enumerate(RAW):
        frames.extend(buf.feed_detailed(bytes([byte])).frames)
        if index < len(RAW) - 1:
            assert not frames, f"frame emitted too early at byte {index}"
    assert len(frames) == 1
    assert frames[0] == RAW
    assert buf.pending_bytes == 0


def test_two_reports_on_one_connection_and_delimiter_split():
    combined = RAW + RAW
    # Split directly inside the dashed-line delimiters as well as the body.
    for size in (1, 2, 3, 7, 13, 29, 41):
        buf = DualFrameBuffer()
        frames = []
        for start in range(0, len(combined), size):
            frames.extend(buf.feed_detailed(combined[start:start + size]).frames)
        assert len(frames) == 2, f"chunk size {size}"
        assert frames[0] == RAW and frames[1] == RAW
        assert buf.pending_bytes == 0


def test_incomplete_report_is_not_forwarded():
    buf = DualFrameBuffer()
    partial = RAW[:-45]
    assert buf.feed_detailed(partial).frames == []
    assert buf.pending_bytes > 0
    assert buf.flush() == [partial]


def test_existing_xpml_path_still_works():
    raw = (
        b"<xpml><page quantity='1'></xpml>\r\n"
        b'TEXT 735,494,"0",180,12,12,"Product:"\r\n'
        b'TEXT 599,494,"0",180,12,12,"STRETCH FILM - S"\r\n'
        b'TEXT 735,440,"0",180,12,12,"Box No:"\r\n'
        b'TEXT 599,440,"0",180,12,12,"6"\r\n'
        b'TEXT 424,440,"0",180,12,12,"Size:"\r\n'
        b'TEXT 337,440,"0",180,12,12,"500"\r\n'
        b'TEXT 427,384,"0",180,12,12,"Date:"\r\n'
        b'TEXT 337,384,"0",180,12,12,"24/11/2026"\r\n'
        b'TEXT 735,274,"0",180,12,12,"Weight:"\r\n'
        b'TEXT 599,271,"0",180,12,12,"  3.270 kg"\r\n'
        b"<xpml></page></xpml><xpml><end/></xpml>"
    )
    frames = DualFrameBuffer().feed_detailed(raw).frames
    assert frames == [raw]
    slip = parse_frame(frames[0])
    assert slip.product == "STRETCH FILM - S"
    assert slip.gross_weight == 3.270


def test_mandatory_fields_and_time_validation():
    no_weight = RAW.replace(_line("Gross Weight:   4.905 kg"), _line("Gross Weight:"))
    try:
        parse_ascii_report(no_weight)
        raise AssertionError("missing gross weight should fail")
    except AsciiReportError:
        pass

    bad_time = RAW.replace(_line("Start Time: 07:02:52 PM "),
                           _line("Start Time: 99:99:99 PM"))
    try:
        parse_ascii_report(bad_time)
        raise AssertionError("invalid start time should fail")
    except AsciiReportError:
        pass


def test_duplicate_detection_and_bridge_queue_integration():
    assert make_transaction_id("office-pc-bs44", RAW) == \
        make_transaction_id("office-pc-bs44", RAW)

    with tempfile.TemporaryDirectory() as tmp:
        bridge = WeighingBridge(_config(tmp))
        bridge.handle_frame(RAW, "192.168.0.7")
        assert bridge.store.stats()["total"] == 1
        assert bridge.heartbeat_payload()["last_weight_received_at"] is not None

        # Replaying identical bytes increments the local duplicate counter and
        # never inserts a second queue row.
        bridge.handle_frame(RAW, "192.168.0.7")
        assert bridge.store.stats()["total"] == 1
        assert bridge.status()["local_duplicates"] == 1

        # Close the rotating file handler before TemporaryDirectory cleanup
        # on Windows.
        for handler in list(bridge.log.handlers):
            handler.close()
            bridge.log.removeHandler(handler)


if __name__ == "__main__":
    test_parse_real_ascii_report()
    test_fragmented_report_is_only_emitted_after_trailer()
    test_two_reports_on_one_connection_and_delimiter_split()
    test_incomplete_report_is_not_forwarded()
    test_existing_xpml_path_still_works()
    test_mandatory_fields_and_time_validation()
    test_duplicate_detection_and_bridge_queue_integration()
    print("ASCII report parser/framing tests passed.")
