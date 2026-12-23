"""Config, data, and cache homes: XDG defaults and fhl-specific overrides."""

import stat

from fhl import config as fhl_config
from fhl import session
from fhl.runtime import auth, calltrace


def _clear_homes(monkeypatch):
    for key in (
        "FHL_CONFIG_HOME",
        "FHL_DATA_HOME",
        "FHL_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        monkeypatch.delenv(key, raising=False)


def test_default_homes_follow_xdg_and_stay_private(tmp_path, monkeypatch):
    _clear_homes(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    cfg, data, cache = auth.config_home(), auth.data_home(), auth.cache_home()
    assert cfg == tmp_path / "user" / ".config" / "fhl"
    assert data == tmp_path / "user" / ".local" / "share" / "fhl"
    assert cache == tmp_path / "user" / ".cache" / "fhl"
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o700
    assert stat.S_IMODE(data.stat().st_mode) == 0o700
    assert stat.S_IMODE(cache.stat().st_mode) == 0o700


def test_xdg_homes_are_used_when_set(tmp_path, monkeypatch):
    _clear_homes(monkeypatch)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    assert auth.config_home() == tmp_path / "xdg-config" / "fhl"
    assert auth.data_home() == tmp_path / "xdg-data" / "fhl"
    assert auth.cache_home() == tmp_path / "xdg-cache" / "fhl"


def test_empty_xdg_variables_fall_back_to_home(tmp_path, monkeypatch):
    _clear_homes(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("XDG_CONFIG_HOME", "")
    monkeypatch.setenv("XDG_DATA_HOME", "")
    monkeypatch.setenv("XDG_CACHE_HOME", "")
    assert auth.config_home() == tmp_path / "user" / ".config" / "fhl"
    assert auth.data_home() == tmp_path / "user" / ".local" / "share" / "fhl"
    assert auth.cache_home() == tmp_path / "user" / ".cache" / "fhl"


def test_specific_overrides_beat_xdg(tmp_path, monkeypatch):
    _clear_homes(monkeypatch)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("FHL_CONFIG_HOME", str(tmp_path / "mine-config"))
    monkeypatch.setenv("FHL_DATA_HOME", str(tmp_path / "mine-data"))
    monkeypatch.setenv("FHL_CACHE_HOME", str(tmp_path / "mine-cache"))
    assert auth.config_home() == tmp_path / "mine-config"
    assert auth.data_home() == tmp_path / "mine-data"
    assert auth.cache_home() == tmp_path / "mine-cache"


def test_settings_credentials_sessions_and_traces_land_in_the_right_home(tmp_path, monkeypatch):
    _clear_homes(monkeypatch)
    cfg, data, cache = tmp_path / "config", tmp_path / "data", tmp_path / "cache"
    monkeypatch.setenv("FHL_CONFIG_HOME", str(cfg))
    monkeypatch.setenv("FHL_DATA_HOME", str(data))
    monkeypatch.setenv("FHL_CACHE_HOME", str(cache))

    fhl_config.save_setting("theme", "light")
    store = auth.Store()
    work = tmp_path / "work"
    work.mkdir()
    d = session.create(work, interactive=False)

    assert (cfg / "config.json").is_file()
    assert store.path == cfg / "auth.json"
    assert d.parent == data / "sessions"
    assert calltrace.trace_dir(d) == data / "trace" / d.name
    assert session.sessions_dir() == data / "sessions"
    assert fhl_config.settings_path() == cfg / "config.json"
    assert fhl_config.models_cache() == {}
    fhl_config._atomic_write_json(
        cache / "models.json", {"schema": 2, "services": {"svc": {"models": {"m": {"context_window": 1}}}}}
    )
    assert fhl_config.models_cache()["services"]["svc"]["models"]["m"]["context_window"] == 1
