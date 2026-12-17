from pathlib import Path

import pytest
from dotenv import dotenv_values
from pydantic import ValidationError

from app.config import Settings


def test_public_example_can_start_without_a_feishu_account(monkeypatch):
    template = Path(__file__).resolve().parents[1] / ".env.example"
    values = dotenv_values(template, interpolate=False)
    for name in ("APP_ID", "APP_SECRET", "RECEIVE_ID"):
        if values.get(name) != "":
            pytest.fail(f"{name} must remain empty in the public example")
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
        monkeypatch.delenv(name, raising=False)
    config = Settings(_env_file=template)
    assert not config.feishu_enabled
    assert config.sqlite_path == Path("data/gold_monitor.db")


def test_settings_diagnostics_hide_private_values():
    private = dict(app_id="private-app", app_secret="private-secret", receive_id="private-recipient")
    config = Settings(_env_file=None, **private)
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, poll_interval_seconds=0, **private)
    for value in private.values():
        assert value not in repr(config)
        assert value not in str(config)
        assert value not in str(error.value)
