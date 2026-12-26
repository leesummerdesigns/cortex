# Cortex for Hermes Agent

Gives [Hermes Agent](https://hermes-agent.nousresearch.com) the memory you keep in [Cortex](https://github.com/leesummerdesigns/cortex), the Mac app that turns a folder of Markdown notes into a second brain for your AI.

- Your **core notes** and active persona are loaded at the start of every session.
- Before each reply, Hermes gets the **memories that match** your message.
- Hermes can **propose new memories**. They land in your Cortex inbox, and you accept or discard them there.

## Install

You need macOS 15 or later, Hermes 1.1.0 or later, and [Cortex](https://github.com/leesummerdesigns/cortex#install), opened at least once.

```bash
hermes plugins install leesummerdesigns/cortex/integrations/hermes --enable
```

Start a new session and Cortex is active. The plugin uses the vault you chose in the Cortex app, so there is no path to enter. Hermes uses one external memory provider at a time, so Cortex replaces another one you had; Hermes's built-in memory keeps working next to it.

To use Cortex from Telegram or another messenger as well, run `hermes memory setup cortex` and enter your account.

## Tools

| Tool | What it does |
|---|---|
| `cortex_recall` | Searches your memory by meaning and keywords. |
| `cortex_read_note` | Reads one note in full. |
| `cortex_remember` | Proposes a new memory or decision for you to review. |
| `cortex_switch_persona` | Switches the Cortex persona, e.g. "be my editor". |

## Who can reach your memory

| Session | Access |
|---|---|
| On your Mac: CLI, TUI, desktop app, editor | Full |
| Direct message from an account listed in `owners` | Full |
| Cron jobs | None. Read-only if you set `allow_cron_read` |
| Group chats, subagents, anyone else | None |

Settings live in `cortex.json` in your Hermes home folder (`~/.hermes` by default):

```json
{
  "owners": ["telegram:123456"],
  "allow_cron_read": false
}
```

## What the plugin does on your Mac

- It runs the helper that Cortex installs at `~/Library/Application Support/Cortex/bin/cortex` for as long as a session is open.
- It reads Cortex's preferences file to find your vault. The helper reads the notes, writes proposals to your inbox and logs each lookup so Cortex can show it.
- It makes no network calls and sends no telemetry. Your core notes and recalled memories become part of the conversation, so **the model provider you use in Hermes receives them**. Notes marked `privacy: private` are never shared.
- Switching the persona changes it for every app connected to Cortex.

## License

[MIT](https://github.com/leesummerdesigns/cortex/blob/main/LICENSE)
