import copy
import json
import shutil
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from auction_pipeline.bundle import CaseBundle  # noqa: E402
from auction_pipeline.profile import InvestorProfile  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
CASE_DIR = FIX / "case_2026_100172"
TODAY = date(2026, 12, 7)


@pytest.fixture
def bundle() -> CaseBundle:
    return CaseBundle.load(CASE_DIR)


@pytest.fixture
def mutable_bundle(bundle) -> CaseBundle:
    return CaseBundle(bundle.case_key, copy.deepcopy(bundle.raw), None, bundle.root)


@pytest.fixture
def profile() -> InvestorProfile:
    return InvestorProfile()


@pytest.fixture
def run_dir(tmp_path) -> Path:
    d = tmp_path / "run"
    shutil.copytree(CASE_DIR, d / "raw")
    return d


def write_opinion(run: Path, agent: str, body: dict) -> None:
    (run / "opinions").mkdir(exist_ok=True)
    (run / "opinions" / f"{agent}.json").write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
