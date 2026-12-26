"""Run with Hermes's Python so that `hermes_sdk` is importable."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("cortex_plugin", Path(__file__).parents[1] / "__init__.py")
cortex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cortex)

READ = ["cortex_recall", "cortex_read_note"]
ALL = [*READ, "cortex_remember", "cortex_switch_persona"]

FAKE_HELPER = f"""#!{sys.executable}
import json, sys
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    call = request["params"]
    if call.get("name") == "crash":
        sys.exit(1)
    text = "# Memories\\n\\n## 1. Tea\\nid: Tea" if call.get("name") == "recall" else json.dumps([sys.argv[1:], call])
    print(json.dumps({{"id": request["id"], "result": {{"content": [{{"type": "text", "text": text}}]}}}}), flush=True)
"""


@pytest.fixture
def start(tmp_path, monkeypatch):
    helper = tmp_path / "cortex"
    helper.write_text(FAKE_HELPER)
    helper.chmod(0o755)
    monkeypatch.setattr(cortex, "HELPER", helper)
    monkeypatch.setattr(cortex, "APP_PREFERENCES", tmp_path / "missing.plist")
    monkeypatch.setattr(cortex, "DEFAULT_VAULT", tmp_path)
    running = []

    def _start(settings=None, **session):
        (tmp_path / "cortex.json").write_text(json.dumps(settings or {}))
        provider = cortex.CortexMemoryProvider()
        running.append(provider)
        provider.initialize("s1", hermes_home=str(tmp_path), **session)
        return provider

    yield _start
    for provider in running:
        provider.shutdown()


OWNER = {"owners": ["telegram:1"]}


@pytest.mark.parametrize("settings, session, tools", [
    ({}, {"platform": "cli"}, ALL),
    ({}, {"platform": "desktop"}, ALL),
    (OWNER, {"platform": "telegram", "chat_type": "dm", "user_id": "1"}, ALL),
    (OWNER, {"platform": "telegram", "chat_type": "dm", "user_id": "2"}, []),
    (OWNER, {"platform": "discord", "chat_type": "dm", "user_id": "1"}, []),
    (OWNER, {"platform": "telegram", "chat_type": "group", "user_id": "1"}, []),
    (OWNER, {"platform": "telegram", "chat_type": "forum", "user_id": "1"}, []),
    (OWNER, {"platform": "telegram", "user_id": "1"}, []),
    ({}, {"platform": "telegram", "chat_type": "dm"}, []),
    ({}, {"platform": "api_server"}, []),
    ({}, {}, []),
    ({}, {"platform": "cli", "agent_context": "subagent"}, []),
    ({}, {"platform": "cli", "agent_context": "cron"}, []),
    ({"allow_cron_read": True}, {"platform": "cli", "agent_context": "cron"}, READ),
])
def test_access(start, settings, session, tools):
    provider = start(settings, **session)
    assert [tool["name"] for tool in provider.get_tool_schemas()] == tools
    assert bool(provider.system_prompt_block()) == bool(tools)
    assert bool(provider.prefetch("what tea do I like?")) == bool(tools)
    for name in ALL:
        assert ("error" in json.loads(provider.handle_tool_call(name, {}))) == (name not in tools)


def test_announces_every_tool_before_initialize():
    assert [tool["name"] for tool in cortex.CortexMemoryProvider().get_tool_schemas()] == ALL


def test_another_author_in_the_owners_session_gets_nothing(start):
    provider = start(OWNER, platform="telegram", chat_type="dm", user_id="1")
    provider.on_turn_start(1, "hi", author_id="2")
    assert provider.prefetch("what tea do I like?") == ""
    assert "error" in json.loads(provider.handle_tool_call("cortex_recall", {"query": "tea"}))
    provider.on_turn_start(2, "hi", author_id="1")
    assert "Tea" in provider.prefetch("what tea do I like?")
    assert provider.recall_status().count == 1


def test_uses_the_vault_chosen_in_the_app(start, tmp_path):
    import plistlib
    vault = tmp_path / "My Vault"
    vault.mkdir()
    cortex.APP_PREFERENCES.write_bytes(plistlib.dumps({"vaultPath": str(vault)}))
    assert str(vault) in start(platform="cli").system_prompt_block()


def test_helper_restarts_after_a_crash(start):
    provider = start(platform="cli")
    with pytest.raises(RuntimeError):
        provider._helper.call("crash", {})
    assert "Tea" in provider.prefetch("what tea do I like?")


def test_hanging_helper_times_out(start, monkeypatch):
    monkeypatch.setattr(cortex, "TIMEOUT_SECONDS", 0.5)
    cortex.HELPER.write_text("#!/bin/sh\nexec sleep 60\n")
    provider = start(platform="cli")
    assert provider.system_prompt_block() == ""
    assert provider.prefetch("what tea do I like?") == ""


def test_setup_keeps_other_settings(start, tmp_path):
    provider = start({"allow_cron_read": True}, platform="cli")
    provider.save_config({"owners": "telegram:1, signal:+41"}, str(tmp_path))
    assert json.loads((tmp_path / "cortex.json").read_text()) == {
        "allow_cron_read": True, "owners": ["telegram:1", "signal:+41"]}
