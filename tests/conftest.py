"""Shared fixtures. Tests never touch ./out: every `world` writes into pytest's tmp_path."""
import pytest

from app import config
from app.data import DataStore
from app.world import World


@pytest.fixture(scope="session")
def store() -> DataStore:
    """Read-only master data, loaded once."""
    return DataStore()


@pytest.fixture
def world(tmp_path) -> World:
    """Fresh stock, records and order book for each test."""
    return World(out_dir=tmp_path)


@pytest.fixture(autouse=True)
def model_does_every_step(monkeypatch):
    """Most tests script every model reply, including the greeting and the reply after each tool.
    Balanced mode (scripted greeting, speaking alongside tools) is switched on in tests/test_balanced.py."""
    monkeypatch.setattr(config, "SCRIPTED_GREETING", False)
    monkeypatch.setattr(config, "SPEAK_WITH_TOOLS", False)
    monkeypatch.setattr(config, "LLM_BUSY_PAUSE_S", 0)
