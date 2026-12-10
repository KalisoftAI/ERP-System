"""Fetch the source Excel workbook and shared assets from Google Cloud Storage."""
import logging
from pathlib import Path

from ..config import settings

logger = logging.getLogger(__name__)

try:
    from google.cloud import storage
    _GCS_AVAILABLE = True
except ImportError:
    _GCS_AVAILABLE = False

_stamp_bytes: bytes | None = None
_stamp_loaded = False


def get_stamp_bytes() -> bytes | None:
    """Return the company stamp image, cached after the first call.

    Prefers the shared GCS copy so every deployment prints the same stamp. If
    GCS is unavailable (missing ADC, network, permissions) the backend-bundled
    copy is used and the failure is logged; returns None only when neither is
    readable, so callers can omit the stamp instead of emitting a broken PDF.
    """
    global _stamp_bytes, _stamp_loaded
    if _stamp_loaded:
        return _stamp_bytes
    _stamp_loaded = True

    if _GCS_AVAILABLE:
        try:
            client = storage.Client()
            blob = client.bucket(settings.GCS_BUCKET).blob(settings.GCS_STAMP_FILE)
            _stamp_bytes = blob.download_as_bytes()
            logger.info("Loaded stamp from gs://%s/%s", settings.GCS_BUCKET, settings.GCS_STAMP_FILE)
            return _stamp_bytes
        except Exception as exc:
            logger.warning("Could not load stamp from GCS (%s); using bundled copy", exc)

    fallback = Path(__file__).resolve().parent.parent / "assets" / "stamp.png"
    if fallback.exists():
        _stamp_bytes = fallback.read_bytes()
        logger.info("Loaded bundled stamp: %s", fallback)
    else:
        logger.error("Company stamp unavailable: GCS failed and %s is missing", fallback)
        _stamp_bytes = None
    return _stamp_bytes


def download_excel(dest: Path | None = None) -> Path:
    """Download GCS_EXCEL_FILE to the data directory. Returns local path."""
    dest = dest or (Path(__file__).resolve().parent.parent.parent.parent / "data"
                    / settings.GCS_EXCEL_FILE.split("/")[-1])
    dest.parent.mkdir(parents=True, exist_ok=True)

    if not _GCS_AVAILABLE:
        raise RuntimeError("google-cloud-storage not installed")

    client = storage.Client()
    bucket = client.bucket(settings.GCS_BUCKET)
    blob = bucket.blob(settings.GCS_EXCEL_FILE)
    if not blob.exists():
        raise FileNotFoundError(f"gs://{settings.GCS_BUCKET}/{settings.GCS_EXCEL_FILE} not found")
    blob.download_to_filename(str(dest))
    return dest


def upload_file_to_gcs(
    local_path: Path | str,
    target_blob_path: str,
    bucket_name: str | None = None,
) -> str:
    """Upload a local file to GCS and return the gs:// URI.

    Defaults to settings.GCS_BUCKET or bucket parsed from URI / argument.
    """
    path = Path(local_path)
    if not path.is_file():
        raise FileNotFoundError(f"Local file does not exist: {path}")

    if not _GCS_AVAILABLE:
        raise RuntimeError("google-cloud-storage not installed")

    bucket = bucket_name or settings.GCS_BUCKET
    client = storage.Client()
    b = client.bucket(bucket)
    blob = b.blob(target_blob_path)
    blob.upload_from_filename(str(path))
    uri = f"gs://{bucket}/{target_blob_path}"
    logger.info("Uploaded %s to %s", path, uri)
    return uri


def upload_dataset_to_gcs(
    source_dir_or_file: Path | str,
    target_prefix: str = "kalika_enterprises/ERP-V1",
    bucket_name: str | None = None,
) -> list[str]:
    """Upload data files/directories to GCS under target_prefix (e.g. kalika_enterprises/ERP-V1)."""
    p = Path(source_dir_or_file)
    if not p.exists():
        raise FileNotFoundError(f"Source path not found: {p}")

    bucket = bucket_name or settings.GCS_BUCKET
    uploaded_uris: list[str] = []

    if p.is_file():
        dest_blob = f"{target_prefix.rstrip('/')}/{p.name}"
        uploaded_uris.append(upload_file_to_gcs(p, dest_blob, bucket))
    elif p.is_dir():
        for file_path in p.rglob("*"):
            if file_path.is_file():
                rel = file_path.relative_to(p).as_posix()
                dest_blob = f"{target_prefix.rstrip('/')}/{rel}"
                uploaded_uris.append(upload_file_to_gcs(file_path, dest_blob, bucket))

    return uploaded_uris
