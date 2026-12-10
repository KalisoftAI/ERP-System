"""Standalone Kalika Weighing Machine Bridge.

This package is intentionally independent of the ERP application. It receives
raw TSPL/XPML print jobs, persists them locally, and forwards parsed payloads
to the Cloud Run ERP over authenticated HTTPS.
"""

__version__ = "1.0.0"
