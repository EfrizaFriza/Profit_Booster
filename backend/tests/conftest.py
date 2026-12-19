"""Pytest isolation: force the zero-network MOCK defaults regardless of the developer's local .env."""
import pytest


@pytest.fixture(autouse=True)
def _offline_mock_defaults(monkeypatch):
    monkeypatch.setenv("OFFLINE_MODE", "true")
    monkeypatch.setenv("EXECUTION_MODE", "MOCK")
    monkeypatch.setenv("AGENT_MODE", "AUTO")
    for key in ("GEMINI_API_KEY", "BINANCE_TESTNET_API_KEY", "BINANCE_TESTNET_API_SECRET"):
        monkeypatch.delenv(key, raising=False)
    yield
