#!/usr/bin/env python3
"""Push ERP dataset and backup files to GCS under kalika_enterprises/ERP-V1.

Usage:
    python backend/scripts/push_to_gcs.py [--source <dir_or_file>] [--bucket <bucket_name>] [--prefix <prefix>]
"""
import argparse
import logging
import os
import sys
from pathlib import Path

# Add backend directory to sys.path
backend_dir = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(backend_dir))

from app.config import settings
from app.services.gcs import upload_dataset_to_gcs, _GCS_AVAILABLE

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("gcs_push")


def main() -> int:
    parser = argparse.ArgumentParser(description="Push files to GCS kalika_enterprises/ERP-V1")
    parser.add_argument(
        "--source",
        default=str(backend_dir.parent / "data"),
        help="Local file or directory to upload (default: ./data)",
    )
    parser.add_argument(
        "--bucket",
        default=os.getenv("GCS_BUCKET", settings.GCS_BUCKET),
        help="Target GCS bucket name (default: from settings)",
    )
    parser.add_argument(
        "--prefix",
        default="kalika_enterprises/ERP-V1",
        help="Target GCS object prefix (default: kalika_enterprises/ERP-V1)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List files that would be uploaded without contacting GCS",
    )

    args = parser.parse_args()
    source_path = Path(args.source).resolve()

    if not source_path.exists():
        logger.error("Source path does not exist: %s", source_path)
        return 1

    logger.info("Target GCS location : gs://%s/%s", args.bucket, args.prefix)
    logger.info("Source local path   : %s", source_path)

    if args.dry_run:
        logger.info("Dry run mode: scanning files...")
        if source_path.is_file():
            files = [source_path]
        else:
            files = [f for f in source_path.rglob("*") if f.is_file()]
        for f in files:
            rel = f.relative_to(source_path).as_posix() if source_path.is_dir() else f.name
            logger.info("  [dry-run] %s -> gs://%s/%s/%s", f, args.bucket, args.prefix, rel)
        logger.info("Dry run complete: %d file(s) found.", len(files))
        return 0

    if not _GCS_AVAILABLE:
        logger.error("google-cloud-storage is not installed.")
        return 1

    try:
        uploaded = upload_dataset_to_gcs(source_path, target_prefix=args.prefix, bucket_name=args.bucket)
        logger.info("Successfully uploaded %d file(s) to GCS:", len(uploaded))
        for uri in uploaded:
            logger.info("  ✓ %s", uri)
        return 0
    except Exception as exc:
        logger.error("Failed to upload to GCS: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
