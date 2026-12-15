# claude-plugins

Claude Code plugins by lacolaco.

## Plugins

| Plugin | Description |
|--------|-------------|
| [protect-main-branch](./protect-main-branch) | Prevent git operations that would modify the main branch (configurable) |
| [session-tts](./session-tts) | Read Claude Code responses aloud locally with a different Japanese voice and stereo position per session. Summarizes over-limit replies with Claude Haiku. Instructs Claude to deliver mid-turn progress narration via a synchronous Bash call into the say adapter. Permission prompts include the workspace name. TTS starts ON by default. Set the initial state via `SESSION_TTS_ENABLED`; playback volume is adjustable via `/session-tts:volume`. Engine and voices (VOICEVOX) are managed automatically (Apple Silicon) |

## protect-main-branch

Blocks git subcommands that would modify the protected branch (defaults to `main`) when checked out in Claude Code.

### How it works

- On any branch other than the protected branch: no-op (all operations allowed)
- On the protected branch: Bash commands invoking the following git subcommands are denied — `commit`, `push`, `merge`, `rebase`, `reset`, `cherry-pick`, `revert`, `am`. All other operations (Write, Edit, `git pull`, `git status`, `git switch`, etc.) pass through unchanged.
- Individual subcommands can be exempted from the block via `PROTECT_MAIN_BRANCH_ALLOWED_SUBCOMMANDS` (see Configuration).
- The whole hook can be turned off for the current scope via `PROTECT_MAIN_BRANCH_DISABLE=1` (see Configuration). Useful for solo-author repos with linear-history-on-main policies where the protection is the wrong default.

`git pull` is intentionally allowed so the protected branch can be synced with its upstream. To introduce changes to the protected branch, do the work on a feature branch and merge it via a PR.

When blocked, the hook returns:

```
Cannot run `git <subcommand>` on <branch> branch. Create a feature branch first.
```

### Configuration

Three environment variables can be set in your Claude Code `settings.json` (at user scope `~/.claude/settings.json`, project scope `.claude/settings.json`, or local `.claude/settings.local.json`). Settings are loaded at session start, so a new session must be opened for changes to take effect.

#### `PROTECT_MAIN_BRANCH_DISABLE` — turn the hook off entirely

When set to `"1"`, the hook exits 0 unconditionally and allows every git operation on every branch, including the protected one. The other two variables are not consulted. Defaults to unset (hook active).

```json
{
  "env": {
    "PROTECT_MAIN_BRANCH_DISABLE": "1"
  }
}
```

Place this in `.claude/settings.local.json` of a specific repository to opt that repository out of protection while keeping the hook active everywhere else. Any value other than `"1"` (including `"0"`, `"true"`, empty string) keeps the hook active — the check is strictly `= "1"` so the kill switch can only be tripped intentionally.

#### `PROTECT_MAIN_BRANCH_NAME` — protected branch names

Space-separated list of branch names to protect. Defaults to `main`.

```json
{
  "env": {
    "PROTECT_MAIN_BRANCH_NAME": "main master develop"
  }
}
```

#### `PROTECT_MAIN_BRANCH_ALLOWED_SUBCOMMANDS` — per-user allowlist

Space-separated list of git subcommands that should be exempted from the block even when run on a protected branch. Subcommands not in the default blocklist (e.g. `pull`, `fetch`) are unaffected by this setting since they are never blocked.

```json
{
  "env": {
    "PROTECT_MAIN_BRANCH_ALLOWED_SUBCOMMANDS": "merge revert"
  }
}
```

The allowlist accepts any subcommand, including `commit` and `push` — the plugin trusts your configuration. Use this when your workflow legitimately requires running a normally-blocked subcommand on the protected branch (for example, merging a feature branch back into `main` locally).

### Installation

```
/plugin marketplace add lacolaco/claude-plugins
/plugin install protect-main-branch@lacolaco-plugins
```

### Prerequisites

- `jq` must be installed

## session-tts

Reads Claude Code's responses aloud on your local machine. Each Claude Code session is automatically assigned one of five Japanese [VOICEVOX](https://voicevox.hiroshiba.jp/) voices in a fixed rotation (ずんだもん, 四国めたん, 春日部つむぎ, 冥鳴ひまり, 東北きりたん), and plays from its own left/right stereo position picked at random, so when several sessions are running you can tell them apart by voice and by direction. A plugin-managed VOICEVOX Engine synthesizes audio locally. When a reply exceeds the playback limits, the plugin sends the original reply to Claude Haiku for a short spoken Japanese summary.

### How it works

The plugin uses these hook events:

- **`SessionStart`** — assigns this session the next voice in the rotation (the assignment is stored at `~/.claude/session-tts/sessions/$session_id/speaker` and stays stable across resume, compact, and clear) and a random stereo position (stored next to it as `pan`, also kept for the whole session). When a new session starts with `SESSION_TTS_ENABLED=0`, it starts silenced without a voice (no context injection, no engine bootstrap, no announcement) and does not consume a rotation slot, so disabled sessions such as workers or `claude -p` runs do not make active sessions share a voice. Later events preserve the session state, and `/clear` carries the state, voice, and stereo position to the new session ID. Only a top-level Claude Code process takes part: `SessionStart` records its ID under a conversation key (`ORCA_AGENT_SESSION_ID` in an Orca chat, where `/clear` restarts Claude Code with source `startup`; otherwise the Claude Code PID, for source `clear`) and copies the state from the ID the key held before. A Claude Code process started inside another one, such as `claude -p` run from the Bash tool, is detected by the `CLAUDECODE` variable in its initial environment and neither copies state nor records itself. For an active session, the hook injects the narration context and starts the idempotent engine bootstrap in the background.
- **`SessionEnd`** stops in-flight playback via the per-session pidfile (`sessions/$session_id/playback`).
- **`Stop`** — fires when Claude finishes a normal response; speaks `last_assistant_message`, summarizing it first if it would be truncated. Inside an Orca chat (`ORCA_AGENT_SESSION_ID` set and `orca` on `PATH`), it also renames the chat so its title starts with the voice's character name, such as `[ずんだもん] `, and removes that prefix while the session is silenced. The rename runs alongside playback.
- **`StopFailure`** — fires when the turn ends due to an API error; uses the same reply playback path as `Stop`.
- **`Notification`** with the `permission_prompt` matcher only — a tool needs approval → speaks 「<workspace>で承認待ちです」, where `<workspace>` is the basename of `cwd` from the hook input (e.g. 「claude-pluginsで承認待ちです」). Falls back to 「承認待ちです。」 if `cwd` is missing. (Other Notification subtypes including `idle_prompt` are intentionally not subscribed.)
- **Reminder hooks** (do not speak, only inject context):
  - **`PostToolUse:TodoWrite`** — task transition: nudge to narrate completion → next task
  - **`PreToolUse:Monitor`** — about to watch a long-running background task: nudge to narrate what/why
  - **`PreToolUse:Agent`** — about to dispatch a sub-agent: nudge to narrate the delegated work + plan
  - **`UserPromptSubmit`** — new turn boundary: nudge to narrate at milestones if this becomes multi-step
  All four dispatch through `scripts/remind-say.sh <trigger>` and return `hookSpecificOutput.additionalContext` (or, for UserPromptSubmit, stdout) reminding Claude to call `say.sh` via Bash synchronously (no `run_in_background`). The model still owns wording and 枕詞. No-op when the session has no voice, has been silenced, or the hook fires inside a subagent (payload carries `agent_id`). High-frequency tools (Write/Edit/Bash) are deliberately not matched to avoid context spam.

On the first session ever, the SessionStart hook downloads VOICEVOX Engine 0.26.2 (macOS arm64, about 1.8 GB; the voice models are bundled) into `~/.claude/session-tts/voicevox-engine/` and starts it on `127.0.0.1:50121`, a port distinct from the VOICEVOX desktop app's default (50021). The bootstrap also registers corrected readings for English developer words VOICEVOX misreads (README, JSON, npm, and others, plus their plural forms) in the engine's user dictionary, leaving any entry you registered yourself untouched. From then on it just probes the engine's health endpoint (sub-100 ms), syncs those readings, and exits; after a reboot it restarts the engine (about 10 s).

Upgrading from session-tts 0.13 or earlier: the first SessionStart stops the AivisSpeech engine the plugin started (recorded in `~/.claude/session-tts/engine.pid`), deletes `~/.claude/session-tts/engine/`, and installs VOICEVOX Engine. Sessions that still hold an AivisSpeech voice id get the next VOICEVOX voice the next time they speak. Sessions started under 0.14 get their stereo position the next time they speak.

### Architecture

The plugin is structured around a single **core**, `scripts/say-response.py`, that takes plain UTF-8 text on stdin and a per-session voice via `SESSION_TTS_SPEAKER_ID` env. It:

- **Preempts** any in-progress playback from the same session — every entry point (Stop hook, Notification hook, mid-turn say.sh) shares one per-session pidfile, and a new utterance SIGTERMs the recorded process group before claiming the file. The latest report always wins, so users never wait through stale audio to hear what's current. Concurrent sessions still have independent pidfiles and never silence each other.
- Strips Markdown (code blocks, tables, URLs, parentheses, etc.)
- Normalizes inline `.` (e.g. `say.sh`, `src/foo.tsx`, `0.7.3`, `127.0.0.1`) to a space so the engine doesn't treat the period as a sentence boundary and insert a long pause inside a filename, path, or version number. Sentence-ending `.` (followed by whitespace or end of text) is left alone.
- Trims token-leading `!` (e.g. GitLab `MR !107`, `!42`) before synthesis. The `!` there is a reference sigil, not an exclamation, and the engine would otherwise pause between it and the number. Mid- or end-of-word `!` (`Done!`, `Wow! Great`) keeps its exclamation prosody.
- Collapses runs of decorative dashes from `―—–─━` (2+ in a row, e.g. ` Insight ―――`, `━━━ section ━━━`) to a single space so the engine doesn't read the separators aloud or pause on them. A lone `—` / `–` is left alone so it can still function as prose punctuation.
- Splits text on **paragraph boundaries first**, then sentence boundaries (`。．！？!?` and ASCII `.`) inside each paragraph. Commas (`、，,`) are deliberately **not** split points — every chunk adds `prePhonemeLength` lead-in silence plus an `afplay` device-open transient, so splitting at commas would turn the engine's natural micro-pause into a much longer unnatural gap. The first chunk is intentionally small (≤ 60 chars) so the first audible word arrives quickly even on long responses; later chunks are larger (≤ 250 chars) for natural cadence. Markdown headings (`## title`) are *not* emitted as their own paragraph — the heading text is folded into the next paragraph with a `。` separator, so a single-word heading does not become a 2-character chunk bracketed by audible silence.
- After cleanup, replies over 2,000 characters or eight chunks go through the Claude Code CLI in print mode with Haiku. A usable summary goes through the same cleanup and chunking. If the CLI fails, takes over 30 seconds, or returns an unusable summary, the plugin reads the truncated original. The summary invocation disables user and project hooks and session history.
- Synthesizes chunks via the local engine's HTTP API over a keep-alive `httpx.Client`, converts each mono WAV to stereo at the session's position (constant-power panning, limited to ±0.8 so both ears stay audible), and pushes each WAV onto a playback queue so audio starts as soon as the first chunk is ready (synthesis and playback run in parallel)
- A player thread drains the queue, plays each WAV with macOS `afplay` in order, and deletes the temp files

Around the core are thin **adapters**, one per input source. Each adapter is responsible for whatever its own input contract dictates (hook payload schemas, notification fields, skill arguments) and ends with a plain-text call into the core via `scripts/lib/voice-context.sh`:

| Adapter | Input source | Text / Output |
|---------|--------------|------|
| `scripts/dispatch.sh` | Stop / StopFailure hook payload (stdin JSON) | Speaks the reply or its summary |
| `scripts/notify-permission.sh` | Notification:permission_prompt payload | `<workspace>で承認待ちです。` (spoken) |
| `skills/say/say.sh` | Bash tool argv (called by Claude synchronously for mid-turn narration) | the argument verbatim (spoken) |
| `scripts/remind-say.sh <trigger>` | hook stdin (one of: TodoWrite, Monitor, Agent, UserPromptSubmit) | JSON `additionalContext` reminder (todo/monitor/agent) or plain stdout (prompt). Not spoken. |

The shared helper `scripts/lib/voice-context.sh` resolves the per-session speaker (or returns failure if the session has no voice or has been silenced) and forwards text to the core. Hook payload schemas never leak into the core.

The Python runtime is isolated under `python/` and managed by `uv`; adapters call `uv run --directory ${CLAUDE_PLUGIN_ROOT}/python`.

### Mid-turn narration

In addition to the hook-triggered narration of full responses, Claude is instructed to deliver **verbal task-progress reports during autonomous, multi-step work** so the user can follow progress by ear without reading every message.

The model invokes `skills/say/say.sh` through the **Bash tool, synchronously** — `run_in_background` is intentionally not passed:

```
Bash(
  command: bash "${CLAUDE_PLUGIN_ROOT}/skills/say/say.sh" "<lead-in + body, ≤100 Japanese chars>",
  description: "TTS report"
)
```

`say.sh` echoes the phrase to stdout before speaking it (also when nothing is spoken because the session is silenced or has no voice), so the Bash result already shows the report on screen. The injected instructions tell the model to report through the `say.sh` call alone and not repeat the same sentence in chat text.

The call blocks for the duration of synthesis + playback. The 100-character cap and milestone-only discipline keep that block short enough not to disrupt the turn.

`skills/say/say.sh` is the same implementation used by the Stop / Notification hook adapters; it goes through `voice-context.sh::resolve_speaker` → `speak_text` and automatically skips speaking if the session has been silenced via `/session-tts:tts off`.

Suggested calling moments:

- **Task transitions** — finishing one task and moving on to the next
- **Problems** — an unexpected obstacle, error, or blocker
- **Important findings** — investigation surfaces a notable result
- **Direction changes** — revising the plan or pivoting the approach

Constraints: under ~100 Japanese characters per call, one phrase per invocation, reported at milestones rather than at each tool call, and always opened with a brief lead-in phrase (枕詞) like 「報告です。」「問題発生です。」「発見です。」「方針転換です。」 so the listener can orient before the body. Not used for the final turn message (Stop already handles that).

The plugin nudges Claude toward making this call via two mechanisms:

1. A `SessionStart` instruction injected through the hook's stdout (declares the calling moments, lead-in rule, and the exact synchronous Bash call shape).
2. Four reminder hooks, all dispatched through `scripts/remind-say.sh <trigger>`, that re-surface the narration rule at point-in-time milestones — `PostToolUse:TodoWrite` (task transition), `PreToolUse:Monitor` (long watch starting), `PreToolUse:Agent` (sub-agent dispatch), `UserPromptSubmit` (new turn boundary). Each injects a short reminder via `hookSpecificOutput.additionalContext` (or stdout for UserPromptSubmit) and does not produce audio — the model owns wording and 枕詞 because hook payloads are typically English/terse and the engine is Japanese. Each reminder ends with `Skip if you just narrated in the immediately preceding step.` so the model self-throttles when several triggers fire close together.

Actual frequency is still up to model judgment. `say.sh` itself skips speaking if TTS has been silenced via `/session-tts:tts off`, so accidental calls during silenced sessions don't produce audio.

### Toggle voice playback: `/session-tts:tts`

Voice is ON by default in every new session. Use the `/session-tts:tts` skill to override:

```
/session-tts:tts off     # silence THIS session
/session-tts:tts on      # re-enable
/session-tts:tts toggle  # flip
/session-tts:tts status  # show current state (default)
```

The skill toggles `~/.claude/session-tts/sessions/$CLAUDE_CODE_SESSION_ID/silenced` and is independent of the voice assignment, so silencing then re-enabling preserves the same voice. Switching to `off` additionally kills any utterance still playing for this session (via the per-session playback pidfile), so the silence takes effect immediately rather than draining the remaining chunk queue. Other concurrent sessions are unaffected. The same flag is honored by `say.sh` (used by both the mid-turn narration call described above and the Stop / Notification hook adapters), so silenced sessions stay silent across every entry point.

When `tts on` is called on a session that was silenced at start (via `SESSION_TTS_ENABLED=0`), the skill performs **late activation**: assigns the session the next voice in the rotation, removes the silenced flag, ensures the engine is running, outputs the narration context, and announces "TTSを開始します。" — enabling full TTS mid-session without requiring a restart.

### Adjust playback volume: `/session-tts:volume`

Every chunk is played through `afplay --volume <coefficient>`. The default coefficient is `0.8`, which keeps TTS quieter than other audio (notifications, music) when system volume is up — macOS has no native way to make `afplay` follow the system "alert volume", so this is the simplest substitute. Use the `/session-tts:volume` skill to override:

```
/session-tts:volume 0.5      # set the coefficient to 0.5
/session-tts:volume status   # show the current value (default)
/session-tts:volume reset    # restore the built-in default (0.8)
```

The chosen value is persisted to `~/.claude/session-tts/volume` and read by `say-response.py` for every chunk it plays. The setting is **per-user**, not per-session — adjusting it affects every active and future session, including ones already running (the next chunk picks up the new value). Values outside `[0.0, 1.0]` are rejected and the previous setting (or the built-in default) stays in effect.

### Configuration

All configuration is done via environment variables in Claude Code's `settings.json` (`env` field). Project-level settings override global, so you can set a global default and selectively override per-project. Settings take effect at session start.

```jsonc
// ~/.claude/settings.json (global default)
{
  "env": {
    "SESSION_TTS_ENABLED": "1",
    "SESSION_TTS_VOLUME": "0.8"
  }
}

// <project>/.claude/settings.json (per-project override)
{
  "env": {
    "SESSION_TTS_ENABLED": "0"
  }
}
```

#### Environment variables

| Variable | Values | Default | Description |
|----------|--------|---------|-------------|
| `SESSION_TTS_ENABLED` | `1`/`true`/`yes` or `0`/`false`/`no` | `1` | Sets the initial TTS state for a new session. When disabled, the session starts silenced without a voice. `/session-tts:tts on` performs late activation and assigns the voice then. |
| `SESSION_TTS_VOLUME` | Decimal in `[0.0, 1.0]` | `0.8` | Default `afplay --volume` coefficient. Used when the volume file does not exist. `/session-tts:volume` writes to the file and takes priority. |
| `SESSION_TTS_ENGINE_URL` | URL | `http://127.0.0.1:50121` | TTS engine HTTP endpoint. For advanced use only (custom engine port or remote engine). The bootstrap probes this URL and starts the plugin's engine on its host and port when nothing answers. |

#### Priority chain

Each configurable aspect has a clear override hierarchy (highest priority first):

- **Activation**: The session state persists across resume, compact, and clear. A new session uses `SESSION_TTS_ENABLED`, which defaults to ON.
- **Volume**: volume file (`/session-tts:volume`) > `SESSION_TTS_VOLUME` env var > hardcoded `0.8`
- **Engine URL**: `SESSION_TTS_ENGINE_URL` env var > hardcoded `http://127.0.0.1:50121`

### Installation

```
/plugin marketplace add lacolaco/claude-plugins
/plugin install session-tts@lacolaco-plugins
```

After installing, every new session speaks by default with a rotating voice. Use `/session-tts:tts off` to silence a particular session, or set `SESSION_TTS_ENABLED=0` to start silenced by default.

### Prerequisites

- macOS on Apple Silicon (M1+)
- [`uv`](https://docs.astral.sh/uv/) on `PATH`
- `jq` on `PATH`
- Internet access on the **first** SessionStart only — to fetch the VOICEVOX Engine archive (~1.8 GB download, ~2 GB on disk; voice models included). Subsequent sessions run fully offline.

### Voices and licensing

| Rotation | Character | Style | Style id |
|----------|-----------|-------|----------|
| 1 | ずんだもん | ノーマル | 3 |
| 2 | 四国めたん | ノーマル | 2 |
| 3 | 春日部つむぎ | ノーマル | 8 |
| 4 | 冥鳴ひまり | ノーマル | 14 |
| 5 | 東北きりたん | ノーマル | 108 |

The engine is [VOICEVOX Engine](https://github.com/VOICEVOX/voicevox_engine), downloaded from its GitHub Releases on first use. Each VOICEVOX character has its own terms of use; check them on the [VOICEVOX site](https://voicevox.hiroshiba.jp/) before using the audio beyond personal listening. Audio you publish needs a credit such as `VOICEVOX:ずんだもん`.

## License

MIT
