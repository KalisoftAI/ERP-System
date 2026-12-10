"""Hardware discovery and barcode diagnostics tests.

Physical-device results are kept separate from simulated inputs. No simulated
frame is presented as a captured hardware reading.
"""
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ.setdefault(
    "DATABASE_URL",
    f"sqlite:///{Path(tempfile.gettempdir()) / 'hardware-discovery-test.sqlite3'}",
)
os.environ.setdefault("JWT_SECRET", "hardware-test-secret")
os.environ.setdefault("GCS_LOG_UPLOAD_ENABLED", "false")

REPO_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_DIR / "backend"
BRIDGE_DIR = REPO_DIR / "bridge"
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BRIDGE_DIR))

from sqlalchemy import create_engine, select, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.database import Base  # noqa: E402
from app.schemas import WeighingTransactionIn  # noqa: E402
from app.models import Product, ProductCategory, ProductSourceType, TareWeightSetting  # noqa: E402
from app.services import weighing_service as ws  # noqa: E402
from frame_diagnostics import describe_frame  # noqa: E402
from hardware_discovery import (  # noqa: E402
    active_baud_from_registry,
    classify_port,
    parse_pnp_json,
)

PNP_SAMPLE = '''
[PORTS_CLASS]
[
  {"FriendlyName":"USB Serial Port (COM3)","Status":"Unknown","Problem":45,"Driver":"USB Serial Port","InstanceId":"FTDIBUS\\\\VID_0403+PID_6001+FTB6SPL3A\\\\0000"},
  {"FriendlyName":"Communications Port (COM1)","Status":"OK","Problem":0,"Driver":"Communications Port","InstanceId":"ACPI\\\\PNP0501\\\\0"},
  {"FriendlyName":"USB-SERIAL CH340 (COM4)","Status":"Unknown","Problem":45,"Driver":"USB-SERIAL CH340","InstanceId":"USB\\\\VID_1A86&PID_7523\\\\6&2BA4AEC4&0&9"}
]
'''

REGISTRY_SAMPLE = '''
Path HKEY_LOCAL_MACHINE\\SYSTEM\\CurrentControlSet\\Enum\\FTDIBUS\\VID_0403+PID_6001\\Device Parameters
BaudRate=<empty> Parity=<empty> DataBits=<empty> StopBits=<empty> FlowControl=<empty>
'''


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE products ADD COLUMN barcode VARCHAR(160) DEFAULT ''"))
    return sessionmaker(bind=engine)()


def test_parse_and_classify_observed_ports():
    ports = parse_pnp_json(PNP_SAMPLE)
    assert len(ports) == 3
    classified = [classify_port(p) for p in ports]
    by_name = {item["name"]: item for item in classified}
    assert by_name["USB Serial Port (COM3)"]["openable"] is False
    assert by_name["USB Serial Port (COM3)"]["vid_pid"] == "0403:6001"
    assert by_name["USB-SERIAL CH340 (COM4)"]["problem"] == 45
    assert by_name["Communications Port (COM1)"]["openable"] is True


def test_no_active_baud_in_observed_registry_output():
    assert active_baud_from_registry(REGISTRY_SAMPLE) is None


def test_frame_diagnostics_labels_source_and_records_hex_ascii():
    raw = b"SIM,BC123,400mm,BOX1,26.5\r\n"
    result = describe_frame(raw, source="simulation")
    assert result["source"] == "simulation"
    assert result["length"] == len(raw)
    assert result["hex"] == raw.hex().upper()
    assert result["ascii"] == raw.decode("utf-8")
    assert result["delimiter"] == "0D0A"
    assert result["suffix"] == "\r\n"
    assert result["utc"].endswith("+00:00")


def test_barcode_maps_to_existing_product_without_creating_one():
    db = _session()
    known = Product(
        item_code="SF-400", model="Known Film", name="Known Film", uom="KG",
        category=ProductCategory.finished,
        source_type=ProductSourceType.manufactured,
    )
    db.add(known)
    db.flush()
    db.execute(text("UPDATE products SET barcode = :bc WHERE id = :id"),
               {"bc": "BC-USB-MAPPED", "id": known.id})
    db.flush()
    resolved = ws.resolve_weighing_product(
        db, None, "Different Typed Name", "", barcode="BC-USB-MAPPED"
    )
    assert resolved is not None and resolved.id == known.id
    stored = db.execute(
        text("SELECT barcode FROM products WHERE id = :id"), {"id": known.id}
    ).scalar()
    assert stored == "BC-USB-MAPPED"
    assert len(db.scalars(select(Product)).all()) == 1


def test_ingest_uses_barcode_mapped_product():
    db = _session()
    db.add(TareWeightSetting(size="400mm", tare_weight=5.0, uom="kg"))
    known = Product(
        item_code="SF-400", model="Known Film", name="Known Film", uom="KG",
        category=ProductCategory.finished,
        source_type=ProductSourceType.manufactured,
    )
    db.add(known)
    db.flush()
    db.execute(text("UPDATE products SET barcode = :bc WHERE id = :id"),
               {"bc": "BC-USB-MAPPED", "id": known.id})
    db.flush()
    payload = WeighingTransactionIn(
        product="Different Typed Name", size="400mm", box_number="1",
        gross_weight=26.5, barcode="BC-USB-MAPPED", production_date=date(2026, 12, 10),
    )
    result = ws.ingest_weighing_transaction(db, payload, source=ws.SOURCE_SIMULATION)
    assert result["ok"]
    assert result["record"].product.model == "Known Film"
