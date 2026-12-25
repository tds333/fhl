"""The Responses WebSocket is kept between model calls of one agent."""

import threading
import time

from fake_ws import FakeResponsesWS
from fakes import load_runtime, make_session, say


def steerable_agent(tmp_path, url, **config):
    h = make_session(tmp_path, url, mid_turn_steering=True, **config)
    agent = load_runtime(h).Agent(h)
    agent.start()
    agent.steerable = True
    return h, agent


def test_two_turns_reuse_one_websocket(tmp_path):
    srv = FakeResponsesWS([[say("one")], [say("two")]])
    try:
        _h, agent = steerable_agent(tmp_path, srv.url)
        assert agent.submit("hi") == ("replied", "one")
        assert agent.submit("again") == ("replied", "two")
    finally:
        srv.close()
    assert srv.handshakes == 1 and srv.http == [] and len(srv.creates) == 2


def test_a_changed_authorization_opens_a_new_websocket(tmp_path):
    srv = FakeResponsesWS([[say("one")], [say("two")]])
    token = ["key-1"]
    try:
        _h, agent = steerable_agent(tmp_path, srv.url)
        agent.credentials = lambda force_refresh=False: (token[0], "api_key")
        assert agent.submit("hi") == ("replied", "one")
        token[0] = "key-2"
        assert agent.submit("again") == ("replied", "two")
    finally:
        srv.close()
    assert srv.handshakes == 2 and srv.http == []


def test_a_websocket_closed_between_calls_is_reopened(tmp_path):
    srv = FakeResponsesWS([{"output": [say("one")], "close_after": True}, [say("two")]])
    try:
        _h, agent = steerable_agent(tmp_path, srv.url)
        assert agent.submit("hi") == ("replied", "one")
        assert agent.submit("again") == ("replied", "two")
    finally:
        srv.close()
    assert srv.handshakes == 2 and srv.http == [] and len(srv.creates) == 2


def test_a_connection_cut_mid_response_is_not_reused(tmp_path):
    srv = FakeResponsesWS([{"output": [say("half")], "cut": True}, [say("whole")]])
    try:
        _h, agent = steerable_agent(tmp_path, srv.url)
        agent._sleep = lambda _s: None
        assert agent.submit("hi") == ("replied", "whole")
    finally:
        srv.close()
    assert srv.handshakes == 2 and srv.http == []


def test_an_idle_websocket_is_reopened_after_the_ttl(tmp_path, monkeypatch):
    srv = FakeResponsesWS([[say("one")], [say("two")]])
    try:
        h, agent = steerable_agent(tmp_path, srv.url)
        monkeypatch.setattr(load_runtime(h)._providers, "WS_IDLE_TTL_S", 0.05)
        assert agent.submit("hi") == ("replied", "one")
        time.sleep(0.1)
        assert agent.submit("again") == ("replied", "two")
    finally:
        srv.close()
    assert srv.handshakes == 2 and srv.http == []


def test_a_cancelled_call_does_not_leave_its_websocket_for_reuse(tmp_path):
    srv = FakeResponsesWS([{"output": [say("half")], "hold": True, "continue": None}, [say("after")]])
    try:
        h, agent = steerable_agent(tmp_path, srv.url)
        cancelled = load_runtime(h).Cancelled

        def stop():
            try:
                agent.submit("stop")
            except cancelled:
                pass

        t = threading.Thread(target=stop, daemon=True)
        t.start()
        assert srv.holding.wait(10)
        agent.cancel()
        t.join(10)
        assert agent._ws_conn is None
        assert agent.submit("after") == ("replied", "after")
    finally:
        srv.close()
    assert srv.handshakes == 2 and srv.http == []


def test_switching_off_steering_closes_the_websocket(tmp_path):
    srv = FakeResponsesWS([[say("one")], [say("two")]])
    try:
        _h, agent = steerable_agent(tmp_path, srv.url)
        assert agent.submit("hi") == ("replied", "one")
        agent.cfg["mid_turn_steering"] = False
        assert agent.submit("again") == ("replied", "two")
        assert agent._ws_conn is None
    finally:
        srv.close()
    assert srv.handshakes == 1 and len(srv.http) == 1
