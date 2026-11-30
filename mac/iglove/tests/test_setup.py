import pytest

from iglove import config
from iglove.setup import normalize_url
from iglove.stick import Stick, StickNotConfigured


def test_normalize_url():
    assert normalize_url("192.168.1.50") == "http://192.168.1.50:7310"
    assert normalize_url("http://stick.local:8000/") == "http://stick.local:8000"
    assert normalize_url("stick.local") == "http://stick.local:7310"


@pytest.mark.asyncio
async def test_unconfigured_stick_explains(monkeypatch, tmp_path):
    monkeypatch.delenv("IGLOVE_STICK_URL", raising=False)
    monkeypatch.setattr(config, "SETTINGS", tmp_path / "settings.json")
    s = Stick()
    assert not s.configured
    with pytest.raises(StickNotConfigured, match="iglove setup --stick"):
        await s.status()
