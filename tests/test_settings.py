"""config.local.yaml cambia solo le voci che contiene."""
import pytest

import settings


def test_local_settings_change_only_their_entries(tmp_path):
    (tmp_path / "config.yaml").write_text("symbols: [XAUUSD, EURUSD]\nrisk:\n  risk_pct: 1.0\n  min_rr: 2.0\n")
    (tmp_path / "config.local.yaml").write_text("symbols: [XAUUSD.m]\nrisk:\n  risk_pct: 0.5\n")
    cfg = settings.load(tmp_path / "config.yaml")
    assert cfg == {"symbols": ["XAUUSD.m"], "risk": {"risk_pct": 0.5, "min_rr": 2.0}}


def test_without_local_file_or_with_empty_one(tmp_path):
    (tmp_path / "config.yaml").write_text("a: 1\n")
    assert settings.load(tmp_path / "config.yaml") == {"a": 1}
    (tmp_path / "config.local.yaml").write_text("# solo commenti\n")
    assert settings.load(tmp_path / "config.yaml") == {"a": 1}


def test_local_file_that_is_not_a_list_of_entries(tmp_path):
    (tmp_path / "config.yaml").write_text("a: 1\n")
    (tmp_path / "config.local.yaml").write_text("- a\n")
    with pytest.raises(ValueError, match="config.local.yaml"):
        settings.load(tmp_path / "config.yaml")


def test_repository_config_has_auto_update():
    au = settings.load("config.yaml")["auto_update"]
    assert au["enabled"] is True and au["check_hours"] > 0
