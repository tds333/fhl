"""Built-in message commands and the `python -m fhl` entry point."""

import runpy

import pytest

from fhl import cli, commands


def test_available_lists_sorted_builtins_and_hides_taken_names():
    items = commands.available(taken={"/review"})
    assert [i["name"] for i in items] == ["init"]
    assert items[0]["kind"] == "builtin" and items[0]["path"] == "" and items[0]["description"]
    assert [i["name"] for i in commands.available()] == ["init", "review"]


def test_expand_substitutes_arguments_and_respects_taken_names():
    text = commands.expand(None, "/INIT fix the tests")
    assert text is not None and "fix the tests" in text and "$ARGUMENTS" not in text
    review = commands.expand(None, "/review", project=False)
    assert review is not None and "Review my uncommitted changes" in review
    assert commands.expand(None, "plain text") is None
    assert commands.expand(None, "/unknown") is None
    assert commands.expand(None, "/init", taken={"/init"}) is None


def test_expand_appends_arguments_when_the_template_has_no_placeholder(monkeypatch):
    monkeypatch.setitem(commands.BUILTIN, "plain", ("plain message", "Do it"))
    assert commands.expand(None, "/plain") == "Do it"
    assert commands.expand(None, "/plain now") == "Do it\n\nnow"


def test_module_entry_point_calls_cli_main(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "main", lambda: calls.append(True) or 7)
    with pytest.raises(SystemExit) as got:
        runpy.run_module("fhl", run_name="__main__")
    assert got.value.code == 7 and calls == [True]


def test_acp_command_is_listed_and_hands_over(monkeypatch, capsys):
    assert cli.ACP_ENABLED is True
    with pytest.raises(SystemExit) as got:
        cli.main(["--help"])
    assert got.value.code == 0 and "acp" in capsys.readouterr().out
    from fhl import acp

    calls = []
    monkeypatch.setattr(acp, "run", lambda overrides: calls.append(overrides) or 0)
    assert cli.main(["--model", "test-model", "acp"]) == 0
    assert calls == [{"model": "test-model"}]
