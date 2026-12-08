from datetime import datetime

import pytest

from agent import config
from agent.data_loader import load_workbook
from agent.outcomes import OutcomeStore
from agent.tools import CallSession

# A fixed business clock: the data snapshot date, inside most calling windows.
NOW = datetime(2026, 11, 20, 15, 30)


@pytest.fixture(scope="session")
def store():
    if not config.WORKBOOK_PATH.exists():
        pytest.skip(f"Workbook not found at {config.WORKBOOK_PATH}")
    return load_workbook(config.WORKBOOK_PATH)


@pytest.fixture
def outcomes(tmp_path):
    return OutcomeStore(tmp_path / "test.db", tmp_path / "out")


@pytest.fixture
def call(store, outcomes):
    """Factory: call("R003", verified=True) -> CallSession with a fixed clock."""
    def make(retailer_id="R003", verified=True, now=NOW, language=None):
        s = CallSession(store, retailer_id, outcomes, clock=lambda: now, language=language)
        if verified:
            assert s.execute("verify_identity", {"is_correct_retailer": True})["ok"]
        return s
    return make
