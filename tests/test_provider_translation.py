"""Provider request translation, chat effort mapping and agent helper branches."""

import base64
import json
import socket
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

from fhl.runtime import agent, auth, providers

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f"
    b"\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00"
    b"\x00\x00\x00IEND\xaeB`\x82"
)
PNG_DATA = "data:image/png;base64," + base64.b64encode(PNG).decode()


def test_chat_effort_table():
    cases = [
        (None, "x", "x", {}),
        ("high", "openrouter.ai", "x", {"reasoning": {"effort": "high"}}),
        ("none", "openrouter.ai", "x", {"reasoning": {"effort": "none"}}),
        ("high", "api.mistral.ai", "deepseek-v4", {"reasoning_effort": "high"}),
        ("off", "api.mistral.ai", "deepseek-v4", {"reasoning_effort": "none"}),
        ("none", "api.deepseek.com", "deepseek-v3.2", {"thinking": {"type": "disabled"}}),
        ("high", "api.deepseek.com", "deepseek-v4-pro", {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}),
        ("high", "api.deepseek.com", "deepseek-reasoner", {"thinking": {"type": "enabled"}}),
        ("high", "api.moonshot.ai", "kimi-k3", {"reasoning_effort": "high"}),
        ("off", "api.moonshot.ai", "kimi-k3", {}),
        ("high", "api.moonshot.ai", "kimi-k2.7", {"thinking": {"type": "enabled"}}),
        ("off", "api.moonshot.ai", "kimi-k2.5", {"thinking": {"type": "disabled"}}),
        ("high", "api.moonshot.ai", "kimi-k2.5", {"thinking": {"type": "enabled"}}),
        ("high", "api.moonshot.ai", "kimi-k2", {}),
        ("off", "open.bigmodel.cn", "glm-5.3", {"thinking": {"type": "enabled"}}),
        ("high", "open.bigmodel.cn", "glm-5.3", {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}),
        ("high", "open.bigmodel.cn", "glm-5.2", {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}),
        ("off", "open.bigmodel.cn", "glm-5.2", {"thinking": {"type": "disabled"}}),
        ("high", "api.minimax.io", "minimax-m4", {"reasoning_effort": "high"}),
        ("none", "api.minimax.io", "minimax-m4", {}),
        ("off", "api.minimax.io", "minimax-m3.1", {}),
        ("high", "api.minimax.io", "minimax-m3.1", {"reasoning_effort": "high"}),
        ("off", "api.minimax.io", "minimax-m3", {"thinking": {"type": "disabled"}}),
        ("high", "api.minimax.io", "minimax-m3", {"thinking": {"type": "adaptive"}}),
        ("high", "api.minimax.io", "minimax-m2", {}),
        ("off", "dashscope.aliyuncs.com", "qwen3", {"enable_thinking": False}),
        ("high", "dashscope.aliyuncs.com", "qwen3.8", {"enable_thinking": True, "reasoning_effort": "high"}),
        ("high", "dashscope.aliyuncs.com", "qwen3", {"enable_thinking": True}),
        ("off", "api.mistral.ai", "mistral-large-4", {}),
        ("high", "api.mistral.ai", "mistral-large-4", {"reasoning_effort": "high"}),
        ("high", "api.mistral.ai", "mistral-medium-26", {"reasoning_effort": "high"}),
        ("high", "api.mistral.ai", "other", {}),
        ("off", "api.groq.com", "gpt-oss-120b", {}),
        ("off", "api.groq.com", "qwen3", {"reasoning_effort": "none"}),
        ("high", "api.groq.com", "qwen3", {"reasoning_effort": "high"}),
        ("off", "generativelanguage.googleapis.com", "gemini-2.5", {}),
        ("high", "generativelanguage.googleapis.com", "gemini-2.5", {"reasoning_effort": "high"}),
        ("high", "x", "gpt-5", {"reasoning_effort": "high"}),
        ("high", "x", "unknown", {}),
    ]
    for effort, host, slug, expected in cases:
        assert providers._chat_effort(effort, host, slug) == expected, (effort, host, slug)


def test_chat_reasoning_merge_ids_and_normalize(monkeypatch):
    assert providers._chat_sends_reasoning(True, "x", "x", []) == (True, False)
    assert providers._chat_sends_reasoning("off", "x", "x", []) == (False, False)
    assert providers._chat_sends_reasoning("auto", "api.deepseek.com", "deepseek-reasoner", []) == (True, True)
    assert providers._chat_sends_reasoning("auto", "openrouter.ai", "x", [{"reasoning_details": [1]}]) == (True, False)
    assert providers._chat_sends_reasoning("auto", "x", "x", []) == (False, False)

    acc = [{"type": "text", "text": "a"}]
    providers._merge_stream_list(acc, "not list")
    providers._merge_stream_list(acc, ["bad", {"type": "text", "text": "b", "index": 0}, {"type": "other", "x": 1}])
    assert acc[0]["text"] == "ab" and len(acc) == 2

    mapping = {"known": "known"}
    assert providers._mistral_id("known", mapping) == "known"
    assert len(providers._mistral_id("abcdefghijklm", mapping)) == 9
    short = providers._mistral_id("x", mapping)
    assert len(short) == 9
    assert len(providers._mistral_id("", mapping)) == 9
    # collision loop
    mapping = {"a": "same00001"}
    first = providers._mistral_id("same00001", mapping)
    assert first != "same00001"

    chat = providers.Chat()
    parts = chat.normalize_parts(
        [
            {"role": "user", "content": "plain"},
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "hi", "cache_control": {"type": "ephemeral"}},
                    {"type": "image_url", "image_url": {"url": PNG_DATA}},
                    {"type": "image_url", "image_url": {"image_url": {"url": PNG_DATA, "detail": "low"}}},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "abc"}},
                    {"type": "image", "source": {"type": "url", "url": "https://x/y.png"}},
                    {"type": "input_image", "image_url": PNG_DATA, "detail": "high"},
                    {"type": "image_url", "image_url": "bad"},
                    {"type": "image", "source": {}},
                    {"type": "unknown", "x": 1},
                    "not dict",
                ],
            },
        ]
    )
    blocks = parts[1]["content"]
    assert blocks[0]["type"] == "text" and blocks[0]["cache_control"]
    assert blocks[1]["image_url"]["url"] == PNG_DATA
    assert blocks[2]["image_url"]["detail"] == "low"
    assert blocks[3]["image_url"]["url"].startswith("data:image/png;base64,")
    assert blocks[4]["image_url"]["url"] == "https://x/y.png"
    assert blocks[5]["image_url"]["detail"] == "high"
    assert blocks[6]["image_url"]["url"] == "bad"
    assert blocks[7]["type"] == "text" and "not sent" in blocks[7]["text"]
    assert blocks[8] == {"type": "unknown", "x": 1} and blocks[9] == "not dict"


def test_provider_format_conversion_roundtrips():
    items = [
        {"type": "message", "role": "developer", "content": "rules"},
        {"type": "message", "role": "user", "content": "hello"},
        {"type": "reasoning", "summary": [], "encrypted_content": "enc"},
        {
            "type": "message",
            "role": "assistant",
            "content": [
                {"type": "output_text", "text": "answer"},
                {"type": "refusal", "refusal": "no"},
            ],
        },
        {"type": "function_call", "call_id": "c1", "name": "bash", "arguments": '{"command":"true"}'},
        {"type": "function_call", "call_id": "c2", "name": "x", "arguments": "bad"},
        {"type": "function_call", "call_id": "c3", "name": "x", "arguments": "[]"},
        {"type": "function_call_output", "call_id": "c1", "output": "ok"},
        {
            "type": "function_call_output",
            "call_id": "c2",
            "output": [{"type": "input_text", "text": "out"}, {"type": "input_image", "image_url": PNG_DATA}],
        },
        {
            "type": "message",
            "role": "user",
            "content": [
                {"type": "input_text", "text": "look"},
                {"type": "input_image", "image_url": {"url": PNG_DATA}},
                {"type": "image_url", "image_url": "file://img"},
                {"type": "input_image", "image_url": "https://remote/image.png"},
            ],
        },
    ]
    anthropic = providers.to_anthropic(items)
    assert any(m["role"] == "system" for m in anthropic)
    assert any(b.get("type") == "tool_use" for m in anthropic if isinstance(m["content"], list) for b in m["content"])
    assert any(
        b.get("type") == "tool_result" for m in anthropic if isinstance(m["content"], list) for b in m["content"]
    )

    responses = providers.to_responses(anthropic)
    assert responses and any(i["type"] in ("message", "function_call", "function_call_output") for i in responses)

    chat = providers.responses_to_chat(items)
    assert any(m["role"] == "tool" for m in chat)
    assert any(m["role"] == "assistant" and m.get("tool_calls") for m in chat)
    assert any(m["role"] == "assistant" and m.get("content") for m in chat)

    converted = providers.chat_to_responses(chat)
    assert converted and any(i["type"] == "function_call_output" for i in converted)

    assert providers.convert(items, providers.RESPONSES, providers.RESPONSES) is items
    assert providers.convert(items, "unknown", providers.RESPONSES) is None
    assert providers.convert(items, providers.RESPONSES, "unknown") is None

    assert providers._anthropic_parts("") == []
    assert providers._anthropic_parts("text")[0]["text"] == "text"
    image_parts = providers._anthropic_parts(
        [
            {"type": "refusal", "refusal": "no"},
            {"type": "input_image", "image_url": "fhl-image:abc"},
            {"type": "image_url", "image_url": {"url": PNG_DATA}},
            {"type": "image_url", "image_url": "https://remote/x.png"},
        ]
    )
    assert image_parts[0]["text"] == "no"
    assert image_parts[1]["source"]["type"] == "url"
    assert image_parts[2]["source"]["type"] == "base64"
    assert "left out" in image_parts[3]["text"]


def test_anthropic_cache_points_sendable_and_pricing(tmp_path, monkeypatch):
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "a"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "b"}]},
        {"role": "user", "content": [{"type": "thinking", "thinking": "x"}]},
        {"role": "assistant", "content": [{"type": "text", "text": ""}]},
        {"role": "user", "content": [{"type": "text", "text": "c", "cache_control": {"type": "ephemeral"}}]},
        {"role": "user", "content": "string"},
    ]
    points = providers.Anthropic.cache_points([1, 2, 4, 6], messages)
    assert isinstance(points, list)

    items = [
        {"role": "user", "content": [{"type": "thinking", "thinking": "x"}, {"type": "text", "text": "ok"}]},
        {"role": "user", "content": [{"type": "thinking", "signature": "s"}]},
        {"role": "user", "content": [{"type": "redacted_thinking", "data": "d"}]},
        {"role": "user", "content": ""},
        {"role": "user", "content": []},
        {"role": "user", "content": [None, {"type": "text", "text": "keep"}]},
    ]
    sendable = providers.Anthropic.sendable(items)
    assert len(sendable) == 4

    assert providers.get(None).name == providers.RESPONSES
    with pytest.raises(ValueError):
        providers.get("unknown")

    monkeypatch.setattr(providers, "api_key_env", providers.api_key_env)
    assert providers.api_key_env({"api_key_env": "X"}, SimpleNamespace(api_base="https://a", api_key_env="Y")) == "X"
    assert providers.api_key_env({}, SimpleNamespace(api_base="https://a", api_key_env="Y")) == "Y"
    assert (
        providers.api_key_env({"api_base": "https://other"}, SimpleNamespace(api_base="https://a", api_key_env="Y"))
        is None
    )

    monkeypatch.delenv("X", raising=False)
    monkeypatch.setattr(providers._auth, "Store", lambda: (_ for _ in ()).throw(OSError("no home")))
    assert providers.api_key("X") is None
    assert providers.api_key(None) is None
    monkeypatch.setenv("X", " value ")
    assert providers.api_key("X") == "value"
    assert providers.request_key("X") == "value"
    monkeypatch.setenv("X", "bad\nkey")
    with pytest.raises(auth.NeedLogin):
        providers.request_key("X")

    def use(folder_name: str, content: str) -> None:
        folder = tmp_path / folder_name
        folder.mkdir()
        (folder / "models.json").write_text(content, encoding="utf-8")
        monkeypatch.setattr(auth, "cache_home", lambda: folder)

    use("bad", "bad")
    assert agent.cached_pricing("m") is None
    use(
        "services",
        json.dumps(
            {
                "schema": 2,
                "services": {
                    "openai": {
                        "models": {"gpt": {"pricing": {"input": 1, "output": 2}}},
                    }
                },
                "catalog": {"services": {"openai": {"gpt": {"pricing": {"input": 3, "output": 4}}}}},
            }
        ),
    )
    assert agent.cached_pricing("gpt", api_base="https://api.openai.com/v1") == {"input": 1, "output": 2}
    assert agent.cached_pricing("gpt", api_base="https://unknown.example") is None
    use(
        "agreeing",
        json.dumps(
            {
                "schema": 2,
                "services": {"openai": {"models": {"gpt": {"pricing": {"input": 1, "output": 2}}}}},
                "catalog": {"services": {"openai": {"gpt": {"pricing": {"input": 1, "output": 2}}}}},
            }
        ),
    )
    assert agent.cached_pricing("gpt") == {"input": 1, "output": 2}


def test_cached_pricing_loads_models_json_once_per_process(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "cache_home", lambda: tmp_path)
    path = tmp_path / "models.json"
    data = {
        "schema": 2,
        "services": {"openai": {"models": {"gpt": {"pricing": {"input": 1, "output": 2}}}}},
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    reads = 0
    original = Path.read_text

    def read_text(self, *args, **kwargs):
        nonlocal reads
        if self == path:
            reads += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    assert agent.cached_pricing("gpt", api_base="https://api.openai.com/v1") == {"input": 1, "output": 2}
    assert agent.cached_pricing("gpt", api_base="https://api.openai.com/v1") == {"input": 1, "output": 2}
    assert reads == 1
    data["services"]["openai"]["models"]["gpt"]["pricing"] = {"input": 3, "output": 4}
    path.write_text(json.dumps(data), encoding="utf-8")
    # Loaded once per process: a sync during the session takes effect at the next start.
    assert agent.cached_pricing("gpt", api_base="https://api.openai.com/v1") == {"input": 1, "output": 2}
    assert reads == 1


def test_agent_helpers_arguments_images_errors_and_viewed():
    assert "must be a JSON object" in (agent.invalid_arguments("bash", []) or "")
    assert "missing or invalid" in (agent.invalid_arguments("bash", {}) or "")
    assert "timeout_s" in (agent.invalid_arguments("bash", {"command": "x", "timeout_s": "bad"}) or "")
    assert agent.invalid_arguments("bash", {"command": "x", "timeout_s": 5}) is None
    assert agent.invalid_arguments("other", {}) is None

    bad_b64 = agent.image_size("not base64")
    assert "w" not in bad_b64
    assert agent.image_size(PNG_DATA)["w"] == 1
    gif = b"GIF89a" + (2).to_bytes(2, "little") + (3).to_bytes(2, "little")
    assert agent.image_size(base64.b64encode(gif).decode())["w"] == 2
    jpeg = b"\xff\xd8\xff\xc0\x00\x0b\x00\x00\x08\x00\x09\x00\x01"
    size = agent.image_size(base64.b64encode(jpeg + b"\0" * 20).decode())
    assert size["w"] == 9 and size["h"] == 8

    before = [{"role": "user", "content": [{"type": "input_text", "text": "hi"}]}]
    after = [
        {
            "role": "user",
            "content": [{"type": "input_text", "text": "hi"}, {"type": "input_image", "image_url": PNG_DATA}],
        }
    ]
    viewed = agent.viewed_images(before, after)
    assert viewed and viewed[0]["w"] == 1
    assert agent.viewed_images(after, after) is None
    assert agent.viewed_images(before, before + [{"role": "assistant", "content": "changed"}]) is None
    long_label = [
        {
            "role": "user",
            "content": [{"type": "input_text", "text": "x" * 401}, {"type": "input_image", "image_url": PNG_DATA}],
        }
    ]
    assert agent.viewed_images([], long_label) is None

    assert "cut before" in agent._connection_problem(agent.StreamInterrupted("x"))
    assert "did not answer" in agent._connection_problem(providers.StreamStalled("slow"))
    assert "did not answer" in agent._connection_problem(TimeoutError())
    assert "refused" in agent._connection_problem(urllib.error.URLError(ConnectionRefusedError()))
    assert "DNS" in agent._connection_problem(urllib.error.URLError(socket.gaierror()))
    assert "did not answer" in agent._connection_problem(urllib.error.URLError(TimeoutError()))
    assert "could not reach" in agent._connection_problem(urllib.error.URLError("other"))
    assert "connection failed" in agent._connection_problem(ConnectionError())
    assert "connection failed" in agent._connection_problem(ConnectionError("x"))
    assert agent._connection_problem(None) == "no answer"

    assert agent.error_detail('{"error": "inner"}') == "inner"
    assert agent.error_detail('{"error": {"message": "msg"}}') == "msg"
    assert agent.error_detail('{"detail": "detail"}') == "detail"
    assert agent.error_detail('[{"error": {"message": "first"}}]') == "first"
    assert agent.error_detail("<html><title>Oops</title><body>x</body></html>") == "Oops"
    assert agent.error_detail("<b>plain</b> text") == "plain text"
    assert agent.error_detail("") == "no details"
    nested = 'wrapper {"error": {"message": "deep"}} trailing'
    assert agent._innermost(nested) == "deep"
    assert agent._innermost("a   b") == "a b"


def test_cached_pricing_uses_shared_host_providers(tmp_path, monkeypatch):
    from fhl import modelmetadata

    monkeypatch.setattr(auth, "cache_home", lambda: tmp_path)
    monkeypatch.setattr(modelmetadata, "HOST_PROVIDERS", (("example.test", "custom"),))
    (tmp_path / "models.json").write_text(
        json.dumps({"schema": 2, "services": {"custom": {"models": {"m": {"pricing": {"input": 7}}}}}}),
        encoding="utf-8",
    )
    assert agent.cached_pricing("m", api_base="https://api.example.test:8443/v1") == {"input": 7}
    (tmp_path / "models.json").write_text(
        json.dumps(
            {
                "schema": 2,
                "services": {
                    "api.example.test": {"models": {"m": {"pricing": {"input": 1}}}},
                    "api.example.test:8443": {"models": {"m": {"pricing": {"input": 2}}}},
                },
            }
        ),
        encoding="utf-8",
    )
    agent._models_json.cache_clear()
    assert agent.cached_pricing("m", api_base="https://api.example.test:8443/v1") == {"input": 1}
