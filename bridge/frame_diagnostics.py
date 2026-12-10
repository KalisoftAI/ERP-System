"""Raw-frame HEX/ASCII diagnostics for hardware capture.

Frames are labelled by source; a simulated frame is never recorded as hardware.
"""
from __future__ import annotations

from datetime import datetime, timezone

DELIMITERS = (b"\r\n", b"\n", b"\r", b"\x00")


def describe_frame(raw: bytes, *, source: str = "simulation") -> dict:
    """Return an evidence record for one raw frame."""
    delimiter = next((item for item in DELIMITERS if raw.endswith(item)), b"")
    return {
        "source": source,
        "utc": datetime.now(timezone.utc).isoformat(),
        "length": len(raw),
        "hex": raw.hex().upper(),
        "ascii": raw.decode("utf-8", errors="replace"),
        "delimiter": delimiter.hex().upper(),
        "suffix": delimiter.decode("latin-1"),
    }
