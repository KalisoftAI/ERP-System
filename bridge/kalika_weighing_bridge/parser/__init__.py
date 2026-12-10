"""DB-free TSPL/ASCII parsers and pure core-size mapping used by the Bridge."""

from .ascii_report import (
    AsciiReportError, DualFrameBuffer, is_ascii_report, parse_ascii_report,
)
from .core_mapping import derive_core_size_mm
from .tspl_parser import (
    FrameTooLargeError, IncompleteFrameError, TspFrameBuffer,
    make_transaction_id, parse_chunks, parse_frame,
)

__all__ = [
    "AsciiReportError", "DualFrameBuffer", "derive_core_size_mm",
    "FrameTooLargeError", "IncompleteFrameError", "TspFrameBuffer",
    "is_ascii_report", "make_transaction_id", "parse_ascii_report",
    "parse_chunks", "parse_frame",
]
