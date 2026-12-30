"""Sign in with ChatGPT against a fake OpenAI auth server; the browser is simulated by following the redirect."""

import base64
import fcntl
import hashlib
import http.client
import json
import stat
import urllib.error
import urllib.parse
import urllib.request

import pytest
from fakes import FakeAuth, signed_in_store

from fhl.runtime import auth


@pytest.fixture()
def fake_auth(monkeypatch):
    srv = FakeAuth()
    monkeypatch.setenv("FHL_AUTH_BASE", srv.url)
    yield srv
    srv.close()


def browser(srv, *, client_id="oaiapp_test", state=None, seen=None, pages=None):
    """Plays the user's browser: records the authorize URL, then lands on the redirect URI."""

    def open_browser(url):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
        if seen is not None:
            seen.update(q)
        srv.nonce = q["nonce"]
        params = {
            "code": "code-1",
            "state": state or q["state"],
            "scope": "chatgpt.tokens.use.direct email offline_access openid profile resource.invoke",
        }
        if client_id:
            params["client_id"] = client_id
        try:
            with urllib.request.urlopen(f"{q['redirect_uri']}?{urllib.parse.urlencode(params)}") as response:
                page = response.read()
                if pages is not None:
                    pages.append(page)
        except urllib.error.HTTPError:
            pass

    return open_browser


def test_first_sign_in_registers_and_stores_credentials_privately(fake_auth, isolated_home):
    store = auth.Store()
    seen: dict = {}
    acct, first = auth.login(store, port=0, open_browser=browser(fake_auth, seen=seen), notify=lambda s: None)

    assert first and acct["client_id"] == "oaiapp_test" and acct["email"] == "dev@example.com"
    assert acct["plan_usage"] is True and store.has_login()
    assert seen["client_id"] == "dynamic_agent_client" and seen["agent_name_hint"] == "fhl"
    assert seen["ext_agent_host_id"].startswith("urn:uuid:") and seen["ext_agent_host_id"] == store.host_id()
    assert seen["scope"].split() == [
        "openid",
        "profile",
        "email",
        "offline_access",
        "resource.invoke",
        "chatgpt.tokens.use.direct",
    ]
    assert seen["resource"] == "https://api.openai.com/v1" and seen["code_challenge_method"] == "S256"
    assert seen["redirect_uri"].startswith("http://127.0.0.1:") and seen["redirect_uri"].endswith("/auth/callback")

    form = fake_auth.forms[0]
    assert form["grant_type"] == "authorization_code" and form["client_id"] == "oaiapp_test"
    assert form["redirect_uri"] == seen["redirect_uri"] and form["resource"] == "https://api.openai.com/v1"
    challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert challenge == seen["code_challenge"]

    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    saved = json.loads(store.path.read_text())
    assert saved["active"] == "user-1" and saved["accounts"]["user-1"]["refresh_token"] == "refresh-1"


def test_wrong_state_is_ignored_and_the_real_callback_still_completes(fake_auth):
    store = auth.Store()
    real = browser(fake_auth)

    def open_browser(url):
        browser(fake_auth, state="forged")(url)  # rejected with 400, sign-in keeps waiting
        real(url)

    acct, _ = auth.login(store, port=0, open_browser=open_browser, notify=lambda s: None)
    assert acct["client_id"] == "oaiapp_test" and len(fake_auth.forms) == 1


def test_registration_without_issued_client_id_is_incomplete(fake_auth):
    with pytest.raises(auth.AuthError, match="registration incomplete"):
        auth.login(auth.Store(), port=0, open_browser=browser(fake_auth, client_id=None), notify=lambda s: None)
    assert not fake_auth.forms


def test_later_sign_in_reuses_the_issued_client_id(fake_auth):
    store = auth.Store()
    auth.login(store, port=0, open_browser=browser(fake_auth), notify=lambda s: None)
    auth.logout(store)
    seen: dict = {}
    acct, first = auth.login(
        store, port=0, open_browser=browser(fake_auth, client_id=None, seen=seen), notify=lambda s: None
    )
    assert not first and acct["client_id"] == "oaiapp_test"
    assert seen["client_id"] == "oaiapp_test" and "agent_name_hint" not in seen
    assert seen["login_hint"] == "dev@example.com" and seen["ext_agent_host_id"] == store.host_id()


def test_nonce_mismatch_is_rejected(fake_auth, monkeypatch):
    real_post = auth.post_form

    def post_form(url, fields, timeout=60):
        fake_auth.nonce = "another-sign-in"  # the ID token now answers a different sign-in
        return real_post(url, fields, timeout)

    monkeypatch.setattr(auth, "post_form", post_form)
    with pytest.raises(auth.AuthError, match="nonce"):
        auth.login(auth.Store(), port=0, open_browser=browser(fake_auth), notify=lambda s: None)
    assert not auth.Store().active()


def test_grant_without_plan_scope_disables_plan_usage(monkeypatch):
    srv = FakeAuth(scope="openid profile email offline_access")
    monkeypatch.setenv("FHL_AUTH_BASE", srv.url)
    try:
        acct, _ = auth.login(auth.Store(), port=0, open_browser=browser(srv), notify=lambda s: None)
    finally:
        srv.close()
    assert acct["plan_usage"] is False and not auth.Store().has_login()


def test_refresh_rotates_tokens_without_sending_scope(fake_auth, isolated_home):
    signed_in_store(isolated_home, expires_in=10)  # inside the refresh margin
    store = auth.Store()
    assert store.access_token() == "access-1"
    form = fake_auth.forms[0]
    assert form == {
        "grant_type": "refresh_token",
        "client_id": "oaiapp_test",
        "refresh_token": "refresh-0",
        "resource": "https://api.openai.com/v1",
    }
    active = store.active()
    assert active is not None and active["refresh_token"] == "refresh-1"
    assert store.access_token() == "access-1" and len(fake_auth.forms) == 1  # still valid: no second refresh


def test_terminal_refresh_error_clears_tokens_but_keeps_the_registration(fake_auth, isolated_home):
    signed_in_store(isolated_home, expires_in=10)
    fake_auth.refresh_error = "refresh_token_reused"
    store = auth.Store()
    with pytest.raises(auth.NeedLogin):
        store.access_token()
    acct = store.active()
    assert acct is not None and "refresh_token" not in acct and "access_token" not in acct
    assert acct["client_id"] == "oaiapp_test"


def test_logout_revokes_the_refresh_token(fake_auth, isolated_home):
    signed_in_store(isolated_home)
    store = auth.Store()
    host = store.host_id()
    assert auth.logout(store) is True
    assert fake_auth.revoked == [{"token": "refresh-0", "token_type_hint": "refresh_token", "client_id": "oaiapp_test"}]
    acct = store.active()
    assert acct is not None and "refresh_token" not in acct
    assert acct["client_id"] == "oaiapp_test" and store.host_id() == host


def test_list_models_shows_only_listed_plan_models_and_reads_api_key_lists(fake_auth, monkeypatch):
    assert auth.list_models("t", fake_auth.url + "/v1") == [{"slug": "gpt-6.1-sol", "name": "GPT-6.1 Sol"}]
    monkeypatch.setattr(
        auth, "get_json", lambda url, token=None, timeout=5: {"data": [{"id": "gpt-x"}, {"object": "model"}]}
    )
    assert auth.list_models("sk-test") == [{"slug": "gpt-x", "name": "gpt-x"}]


def test_a_chatgpt_sign_in_is_never_sent_to_another_address_or_over_a_named_key(monkeypatch):
    from fhl.runtime import agent as agent_mod

    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setenv("FAKEKEY", "k")
    resp = {"api_format": "openai-responses", "auth": "auto"}
    assert agent_mod.plan_signs(resp)  # OpenAI's own address
    assert agent_mod.plan_signs({**resp, "api_base": "https://api.openai.com/v1/"})
    assert not agent_mod.plan_signs({**resp, "api_base": "http://127.0.0.1:18990/v1"})  # a gateway, a local server
    assert not agent_mod.plan_signs({**resp, "api_key_env": "FAKEKEY"})  # a key of its own, named
    assert not agent_mod.plan_signs({**resp, "auth": "api_key"})
    assert agent_mod.plan_signs({**resp, "auth": "chatgpt", "api_base": "http://127.0.0.1:1/v1"})  # asked for
    assert not agent_mod.plan_signs({"api_format": "anthropic", "auth": "auto"})


def test_the_homes_are_private_to_their_owner_even_if_an_older_version_left_them_open(tmp_path, monkeypatch):
    fresh = tmp_path / "fresh"
    monkeypatch.setenv("FHL_CONFIG_HOME", str(fresh))
    monkeypatch.setenv("FHL_DATA_HOME", str(fresh / "data"))
    assert auth.config_home() == fresh
    assert auth.data_home() == fresh / "data"
    assert stat.S_IMODE(fresh.stat().st_mode) == 0o700
    assert stat.S_IMODE((fresh / "data").stat().st_mode) == 0o700
    old = tmp_path / "old"
    old.mkdir(mode=0o755)
    old.chmod(0o755)
    monkeypatch.setenv("FHL_CONFIG_HOME", str(old))
    auth.config_home()
    assert stat.S_IMODE(old.stat().st_mode) == 0o700


def test_store_concurrent_writes_use_distinct_temporary_files(tmp_path, monkeypatch):
    import threading

    store = auth.Store(tmp_path)
    barrier = threading.Barrier(2, timeout=5)
    real_replace = auth.os.replace
    paths, errors = [], []

    def synchronized_replace(src, dst):
        paths.append(src)
        barrier.wait()
        real_replace(src, dst)

    monkeypatch.setattr(auth.os, "replace", synchronized_replace)

    def worker(i):
        try:
            store.save({"active": f"user-{i}", "accounts": {}})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors
    assert len(set(paths)) == 2
    assert store.load()["active"] in {"user-0", "user-1"}


def test_callback_does_not_claim_login_success_before_save(fake_auth, isolated_home, monkeypatch):
    store = auth.Store()
    pages = []

    def fail(*args):
        raise OSError("save failed")

    monkeypatch.setattr(store, "save", fail)
    with pytest.raises(OSError, match="save failed"):
        auth.login(store, port=0, open_browser=browser(fake_auth, pages=pages), notify=lambda s: None)
    assert len(pages) == 1 and b"Signed in" not in pages[0]
    assert b"Return to fhl" in pages[0]


def lock_is_held(store):
    """Whether another file description already holds Store._locked() (flock is per open file description)."""
    with open(store.root / "auth.lock", "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
        return False


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[]",
        "null",
        '"broken"',
        "42",
        '{"active": "user-1", "accounts": []}',
        '{"api_keys": []}',
        '{"active": ["u"], "accounts": {}}',
        '{"active": "u", "accounts": {"u": "x"}}',
        '{"active": "u", "accounts": {"u": []}}',
    ],
)
def test_store_load_treats_damaged_auth_json_as_signed_out(tmp_path, raw):
    store = auth.Store(tmp_path)
    store.path.write_text(raw, encoding="utf-8")
    data = store.load()
    assert data["accounts"] == {}
    assert not store.has_login() and store.active() is None
    assert store.api_keys() == {}


def test_login_and_logout_read_modify_write_under_the_store_lock(fake_auth, isolated_home, monkeypatch):
    store = auth.Store()
    events = []
    real_load, real_save = store.load, store.save
    monkeypatch.setattr(store, "load", lambda: events.append(("load", lock_is_held(store))) or real_load())
    monkeypatch.setattr(store, "save", lambda data: (events.append(("save", lock_is_held(store))), real_save(data)))
    auth.login(store, port=0, open_browser=browser(fake_auth), notify=lambda s: None)
    assert ("load", True) in events and ("save", True) in events
    events.clear()
    assert auth.logout(store) is True
    assert ("load", True) in events and ("save", True) in events


def test_logout_keeps_a_key_saved_while_revocation_is_in_flight(fake_auth, isolated_home, monkeypatch):
    signed_in_store(isolated_home)
    store = auth.Store()
    other = auth.Store()
    real_post = auth.post_form

    def post_while_another_window_saves(url, fields, timeout=60):
        result = real_post(url, fields, timeout)
        other.set_api_key("SAVED_KEY", "value")
        return result

    monkeypatch.setattr(auth, "post_form", post_while_another_window_saves)
    assert auth.logout(store) is True
    assert store.api_keys() == {"SAVED_KEY": "value"}


def test_logout_tolerates_the_account_disappearing_during_revocation(fake_auth, isolated_home, monkeypatch):
    signed_in_store(isolated_home)
    store = auth.Store()
    real_post = auth.post_form

    def post_while_account_is_removed(url, fields, timeout=60):
        result = real_post(url, fields, timeout)
        store.path.write_text(json.dumps({"active": None, "accounts": {}}), encoding="utf-8")
        return result

    monkeypatch.setattr(auth, "post_form", post_while_account_is_removed)
    assert auth.logout(store) is True
    assert store.active() is None


def test_logout_clears_tokens_when_the_account_has_no_client_id(isolated_home, monkeypatch):
    signed_in_store(isolated_home)
    store = auth.Store()
    data = json.loads(store.path.read_text(encoding="utf-8"))
    del data["accounts"]["user-1"]["client_id"]
    store.path.write_text(json.dumps(data), encoding="utf-8")
    calls = []
    monkeypatch.setattr(auth, "post_form", lambda *a, **k: calls.append(1) or {})
    assert auth.logout(store) is False
    assert calls == []
    acct = store.active()
    assert acct is not None and "refresh_token" not in acct and "access_token" not in acct


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("down"),
        TimeoutError("slow"),
        ConnectionError("reset"),
        ValueError("bad json"),
        http.client.IncompleteRead(b"x"),
    ],
)
def test_login_translates_exchange_errors(fake_auth, monkeypatch, error):
    monkeypatch.setattr(auth, "post_form", lambda *a, **k: (_ for _ in ()).throw(error))
    with pytest.raises(auth.AuthError, match="code exchange failed"):
        auth.login(auth.Store(), port=0, open_browser=browser(fake_auth), notify=lambda s: None)


def test_login_translates_malformed_token_claims(fake_auth, monkeypatch):
    monkeypatch.setattr(auth, "post_form", lambda *a, **k: {"access_token": "a", "refresh_token": "r", "id_token": "x"})
    monkeypatch.setattr(auth, "check_id_token", lambda *a: (_ for _ in ()).throw(ValueError("bad exp")))
    with pytest.raises(auth.AuthError, match="could not be read"):
        auth.login(auth.Store(), port=0, open_browser=browser(fake_auth), notify=lambda s: None)
