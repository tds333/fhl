import pytest

from fhl import session as _session

# The autouse fixture below replaces session.auto_titles; tests of it use the real function.
real_auto_titles = _session.auto_titles


def pytest_sessionstart(session):
    # A shell without job control starts a background job (`pytest &`) with SIGINT ignored, and every process the
    # tests start would inherit that: the tests that interrupt one would then wait for an exit that never comes.
    import signal

    if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.default_int_handler)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Never read or write the real fhl homes (a real sign-in must not reach the fake servers)."""
    home = tmp_path / "fhl-home"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FHL_CONFIG_HOME", str(home))
    monkeypatch.setenv("FHL_DATA_HOME", str(home))
    monkeypatch.setenv("FHL_CACHE_HOME", str(home))
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("FHL_AUTH_BASE", raising=False)
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)  # tests talk to fake servers only
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_ZEN_API_KEY", raising=False)
    # naming a session takes a model call of its own, which scripted fake servers do not expect; tests of it turn it on
    monkeypatch.setattr("fhl.session.auto_titles", lambda: False)
    # nor a model list fetched ahead of a picker (the tests of it turn it on); each test starts with none kept
    monkeypatch.setattr("fhl.ui.WARM", False)
    monkeypatch.setattr("fhl.ui._models_seen", {})
    # Background catalog sync must not reach the network in tests; its own tests turn it on explicitly.
    monkeypatch.setattr("fhl.config.CATALOG_AUTO", False)
    return home
