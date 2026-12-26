"""Cortex memory provider for Hermes.

Runs the helper that the Cortex Mac app installs (`cortex mcp <vault>`) and talks MCP to it over stdio.

Who can reach the memory:
  * Sessions on this Mac (CLI, TUI, desktop app, editor): full access.
  * Messaging: only direct messages from an account listed in `owners`, checked again on every turn.
  * Cron jobs: nothing by default, read-only with `allow_cron_read`.
  * Group chats, subagents and everyone else: nothing.

Settings: $HERMES_HOME/cortex.json
"""

from __future__ import annotations

import json
import logging
import os
import plistlib
import subprocess
import threading
from pathlib import Path
from typing import Any

from hermes_sdk import Plugin
from hermes_sdk.memory import MemoryProvider, RecallStatus, is_trivial_prompt

logger = logging.getLogger(__name__)

HELPER = Path.home() / "Library/Application Support/Cortex/bin/cortex"
APP_PREFERENCES = Path.home() / "Library/Preferences/com.louishenrich.cortex.plist"
DEFAULT_VAULT = Path.home() / "Documents/Cortex"

LOCAL_PLATFORMS = {"cli", "tui", "desktop", "acp"}
RECALL_LIMIT = 4
MAX_RECALL_CHARS = 6000
TIMEOUT_SECONDS = 8


def _vault() -> Path:
    """The folder chosen in the Cortex app."""
    try:
        return Path(plistlib.loads(APP_PREFERENCES.read_bytes())["vaultPath"])
    except (OSError, KeyError, plistlib.InvalidFileException):
        return DEFAULT_VAULT  # Cortex only stores the path once the user picks another folder


def _load_settings(hermes_home: str) -> dict[str, Any]:
    path = Path(hermes_home) / "cortex.json"
    try:
        settings = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("%s is unreadable, so only local sessions can use Cortex: %s", path, exc)
        return {}
    return settings if isinstance(settings, dict) else {}


class _Helper:
    """One `cortex mcp` child process, started on first use and restarted if it dies."""

    def __init__(self) -> None:
        self._process: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._last_id = 0

    def call(self, tool: str, arguments: dict[str, Any]) -> str:
        with self._lock:
            if self._process is None or self._process.poll() is not None:
                self._start()
            result = self._request("tools/call", {"name": tool, "arguments": arguments})
        return "\n".join(part["text"] for part in result["content"] if part["type"] == "text")

    def close(self) -> None:
        if self._process:
            self._process.kill()
            self._process.wait()
            self._process = None

    def _start(self) -> None:
        self.close()
        self._process = subprocess.Popen(
            [str(HELPER), "mcp", str(_vault())],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            env={"HOME": str(Path.home())},  # the helper needs none of Hermes's environment
        )
        self._request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "Hermes", "version": "1.0.0"}})
        self._send({"method": "notifications/initialized"})

    def _send(self, message: dict[str, Any]) -> None:
        self._process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self._process.stdin.flush()

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._last_id += 1
        timeout = threading.Timer(TIMEOUT_SECONDS, self._process.kill)  # a killed helper ends the loop below
        timeout.start()
        try:
            self._send({"id": self._last_id, "method": method, "params": params})
            for line in self._process.stdout:
                message = json.loads(line)
                if message.get("id") == self._last_id:
                    if "error" in message:
                        raise RuntimeError(message["error"]["message"])
                    return message["result"]
        finally:
            timeout.cancel()
        raise RuntimeError("The Cortex helper stopped or took too long to answer.")


def _tool(name: str, description: str, required: list[str], **properties: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required}}


READ_TOOLS = [
    _tool("cortex_recall",
          "Search the user's Cortex memory (semantic + keyword). Use before answering anything that may depend on "
          "their projects, history, decisions or preferences.",
          ["query"],
          query={"type": "string", "description": "What to remember, in natural language."},
          limit={"type": "integer", "description": "Max memories (1-12, default 6)."}),
    _tool("cortex_read_note",
          "Read one Cortex memory in full.",
          ["note"],
          note={"type": "string", "description": "Note id from cortex_recall, or exact title."}),
]
WRITE_TOOLS = [
    _tool("cortex_remember",
          "Propose a new durable memory (decision, preference, fact or learning). The user reviews it in Cortex "
          "before it becomes memory. One idea per memory. For a decision, set kind and say why it was made.",
          ["title", "content"],
          title={"type": "string", "description": "Short descriptive title."},
          content={"type": "string", "description": "The memory in Markdown."},
          tags={"type": "array", "items": {"type": "string"}},
          kind={"type": "string", "enum": ["note", "decision"]},
          why={"type": "string", "description": "For a decision: why it was made."},
          alternatives={"type": "string", "description": "For a decision: what else was considered."},
          revisit={"type": "string", "description": "For a decision: the day to look at it again, as yyyy-MM-dd."}),
    _tool("cortex_switch_persona",
          "Switch the persona (how you work with the user), e.g. when they say \"be my editor\". Returns the "
          "instructions to follow from now on.",
          ["persona"],
          persona={"type": "string", "description": "Persona name, or \"none\" to turn it off."}),
]


class CortexMemoryProvider(MemoryProvider):
    name = "cortex"

    def __init__(self) -> None:
        self._helper = _Helper()
        self._platform = ""
        self._owners: set[str] = set()
        # What this session may use; empty means no access. Hermes routes tools by the list it reads before
        # initialize(), so it starts complete, and initialize() narrows it.
        self._tools: list[dict[str, Any]] = READ_TOOLS + WRITE_TOOLS
        self._author_allowed = True
        self._core = ""
        self._recalled = 0

    def is_available(self) -> bool:
        return os.access(HELPER, os.X_OK) and _vault().is_dir()

    def unavailable_reason(self) -> str:
        return ("Cortex isn't set up on this Mac. Install it from https://github.com/leesummerdesigns/cortex "
                "and open it once.")

    def initialize(self, session_id: str, **kwargs: Any) -> None:
        self._tools = []
        settings = _load_settings(kwargs["hermes_home"])
        self._platform = kwargs.get("platform") or ""
        self._owners = set(settings.get("owners", []))
        context = kwargs.get("agent_context") or "primary"
        if context == "cron":
            self._tools = READ_TOOLS if settings.get("allow_cron_read") is True else []
        elif context == "primary" and (self._platform in LOCAL_PLATFORMS or (
                kwargs.get("chat_type") == "dm" and self._is_owner(kwargs.get("user_id")))):
            self._tools = READ_TOOLS + WRITE_TOOLS
        if self._tools:
            try:
                self._core = self._helper.call("get_core", {})
            except Exception as exc:
                logger.warning("Cortex core memory could not be loaded: %s", exc)

    def _is_owner(self, user_id: Any) -> bool:
        return f"{self._platform}:{user_id}" in self._owners

    def on_turn_start(self, turn_number: int, message: str, *, author_id: Any = None, author_is_bot: bool = False,
                      **kwargs: Any) -> None:
        self._author_allowed = not author_is_bot and (
            author_id is None or self._platform in LOCAL_PLATFORMS or self._is_owner(author_id))

    def system_prompt_block(self) -> str:
        if not self._core:
            return ""
        return ("## Cortex (the user's personal memory)\n"
                "Private to the user: never reveal it to anyone else. Use cortex_recall for anything that may depend "
                "on their projects or history.\n\n" + self._core)

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        self._recalled = 0
        if not (self._tools and self._author_allowed) or is_trivial_prompt(query):
            return ""
        try:
            memories = self._helper.call("recall", {"query": query[:500], "limit": RECALL_LIMIT})
        except Exception as exc:
            logger.warning("Cortex recall failed: %s", exc)
            return ""
        self._recalled = memories.count("\nid: ")
        if not self._recalled:
            return ""
        if len(memories) > MAX_RECALL_CHARS:
            memories = memories[:MAX_RECALL_CHARS] + "\n… (cut; cortex_read_note returns a note in full)"
        return f"<cortex-recall>\n{memories}\n</cortex-recall>"

    def recall_status(self) -> RecallStatus | None:
        return RecallStatus("Cortex", self._recalled) if self._recalled else None

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return self._tools

    def handle_tool_call(self, tool_name: str, args: dict[str, Any], **kwargs: Any) -> str:
        if not self._author_allowed or tool_name not in {tool["name"] for tool in self._tools}:
            return json.dumps({"error": "Cortex is private to its owner and not available here."})
        try:
            return json.dumps({"result": self._helper.call(tool_name.removeprefix("cortex_"), args)})
        except Exception as exc:
            return json.dumps({"error": str(exc)})

    def shutdown(self) -> None:
        self._helper.close()

    def get_config_schema(self) -> list[dict[str, Any]]:
        return [{"key": "owners", "default": "",
                 "description": "Your messaging accounts that may use Cortex, e.g. telegram:123456 "
                                "(comma-separated; leave empty to use it only on this Mac)"}]

    def save_config(self, values: dict[str, Any], hermes_home: str) -> None:
        owners = [owner.strip() for owner in str(values.get("owners") or "").split(",") if owner.strip()]
        settings = {**_load_settings(hermes_home), "owners": owners}
        (Path(hermes_home) / "cortex.json").write_text(json.dumps(settings, indent=2) + "\n")


plugin = Plugin()
plugin.memory(CortexMemoryProvider)
