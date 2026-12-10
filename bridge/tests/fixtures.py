"""Load the existing ERP test fixtures without duplicating raw capture bytes."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
ERP_FIXTURE_FILE = REPO_ROOT / "backend" / "tests" / "test_tspl_parser.py"


def load_erp_fixtures() -> ModuleType:
    spec = importlib.util.spec_from_file_location("erp_tspl_fixtures", ERP_FIXTURE_FILE)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load ERP fixtures from {ERP_FIXTURE_FILE}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture_b_variant(*, box: str = "6", gross: str = "30.680",
                      suffix: str = "S") -> bytes:
    """Build a synthetic sticker variant while preserving TSPL structure."""
    fixtures = load_erp_fixtures()
    text = fixtures.SYNTHETIC_FIXTURE_B.decode("cp1252")
    text = text.replace('TEXT 599,494,"0",180,12,12,"STRETCH FILM - S"',
                        f'TEXT 599,494,"0",180,12,12,"STRETCH FILM - {suffix}"')
    text = text.replace('TEXT 599,440,"0",180,12,12,"6"',
                        f'TEXT 599,440,"0",180,12,12,"{box}"')
    text = text.replace('TEXT 599,271,"0",180,12,12,"  30.680 kg"',
                        f'TEXT 599,271,"0",180,12,12,"  {gross} kg"')
    return text.encode("cp1252")
