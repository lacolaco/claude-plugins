# session-tts — Design Notes

Implementation reference for contributors. Companion to the user-facing
overview in [`../README.md`](../README.md). This file documents *why* the
code is shaped the way it is — design decisions, data flow, file layout,
and the invariants that hold across hooks and skills.

## 1. Goals and constraints

- **Read every Claude turn aloud locally.** No external API at playback
  time; once the first session has bootstrapped, the plugin is fully
  offline.
- **One stable voice per session.** Multiple concurrent Claude Code
  sessions must be distinguishable by ear, and the assignment must
  survive `/clear` and `/compact` re-fires of `SessionStart`.
- **One stable stereo position per session.** Each session also plays
  from its own left/right position, picked at random and kept for the
  session, so concurrent sessions can be told apart by direction as
  well as by voice. Both ears stay audible at every position.
- **Concurrent sessions never silence each other.** Single-flight is
  scoped per session, not global — a Stop in session B must not cut
  off session A. Otherwise the per-session voice rotation is
  pointless: you would always hear only the most-recent session.
- **Low time-to-first-audio (TTFA).** A long response should start
  speaking within a second; the user should not wait for the whole
  reply to be synthesized before hearing anything.
- **Single-flight within a session.** A new utterance from a session
  cancels any still-playing utterance from the *same* session, so
  a fresh reply replaces a stale one.
- **ON by default, easy to silence.** A new session speaks
  automatically; silencing is a per-session opt-out.
- **Apple Silicon macOS only** (engine binary is `arm64`-specific; the
  player uses `afplay`).

## 2. Component map

```
session-tts/
├── .claude-plugin/plugin.json     # plugin metadata
├── hooks/hooks.json               # hook subscriptions (SessionStart / SessionEnd / Stop / StopFailure / Notification / PreToolUse / PostToolUse / UserPromptSubmit)
├── scripts/
│   ├── session-on.sh              # SessionStart adapter (voice rotation + engine bootstrap)
│   ├── session-end.sh             # SessionEnd adapter (kills in-flight playback on /clear, /compact, logout)
│   ├── dispatch.sh                # Stop / StopFailure adapter
│   ├── notify-permission.sh       # Notification:permission_prompt adapter
│   ├── remind-say.sh              # Reminder adapter for PostToolUse:TodoWrite, PreToolUse:Monitor, PreToolUse:Agent, UserPromptSubmit (trigger passed as argv[1])
│   ├── say-response.py            # CORE: text → audio
│   ├── lib/voice-context.sh       # voice table + shared ensure_speaker / ensure_pan / resolve_speaker / voice_name / speak_text helpers
│   └── lib/orca-title.sh          # sync_orca_title: voice-name prefix on the Orca chat title
├── python/
│   ├── pyproject.toml             # uv-managed runtime (httpx, py7zr)
│   └── setup_engine.py            # engine install / migration / start
└── skills/
    ├── tts/SKILL.md               # /session-tts:tts on/off/toggle/status
    ├── tts/tts.sh                 # /session-tts:tts skill adapter (silence + kill current playback)
    ├── volume/SKILL.md            # /session-tts:volume <0.0-1.0>|status|reset
    ├── volume/volume.sh           # /session-tts:volume skill adapter (writes ~/.claude/session-tts/volume)
    └── say/say.sh                 # adapter for the say path; not a slash command.
                                   # Called by Claude with the Bash tool synchronously for mid-turn narration.
```

The plugin is structured as a single **core** (`say-response.py`)
plus thin **adapters**, one per input source. Hook payload shapes and skill
argument conventions stay inside the adapters; the core only sees plain
UTF-8 text on stdin and a speaker id on `SESSION_TTS_SPEAKER_ID`; it reads
the session's stereo position from `sessions/<sid>/pan` itself.

## 3. Data flow

### 3.1 Per-utterance pipeline

```
adapter (hook stdin / skill arg)
  → resolve_speaker (lib/voice-context.sh; assigns a missing pan)
  → speak_text (lib/voice-context.sh)
  → say-response.py (stdin = text, env = speaker + session id)
      ├── clean()              # strip Markdown
      ├── kill_previous_playback + register_self
      ├── prepare_chunks()     # split original up to 2,000 characters
      │   └── if a Stop reply overflows either limit
      │       ├── summarize_reply() → Claude Haiku
      │       ├── usable summary → clean and split summary
      │       └── failure → use truncated original
      ├── resolve_pan()        # sessions/<sid>/pan × PAN_RANGE
      ├── synth_worker  ──┐    (/synthesis → apply_pan: mono → stereo WAV)
      │                    ├── play_queue (FIFO)
      └── player_worker ──┘    (afplay --volume each WAV in order)
```

Synth and playback run on separate threads with a `queue.Queue` between
them. The synth thread enqueues a temp WAV path the moment each chunk
finishes; the player thread drains the queue, calls `afplay`, and unlinks
the temp file. This is what gives the plugin its low TTFA: playback
starts as soon as chunk 1 is synthesized, while chunks 2..N synthesize
in the background.

### 3.2 Adapter responsibilities

| Adapter                              | Input contract                                  | Output                                       |
| ------------------------------------ | ----------------------------------------------- | -------------------------------------------- |
| `scripts/dispatch.sh`                | Stop / StopFailure hook stdin (JSON)            | speaks `last_assistant_message` or its summary; in an Orca chat, sets the `[<voice name>] ` title prefix alongside playback |
| `scripts/notify-permission.sh`       | `Notification:permission_prompt` hook stdin     | speaks `${basename(cwd)}で承認待ちです。`    |
| `skills/say/say.sh`                  | Bash tool argv (model-driven, synchronous)      | echoes argv[1] to stdout, then speaks it |
| `scripts/session-on.sh` (special)    | `SessionStart` hook stdin                       | speaks "TTSを開始します。" (1st run only) + injects guidance via stdout |
| `scripts/session-end.sh`             | `SessionEnd` hook stdin                         | SIGTERMs the session's in-flight playback (does not speak) so audio doesn't outlive the session that started it |
| `scripts/remind-say.sh todo`         | `PostToolUse:TodoWrite` hook stdin              | injects `hookSpecificOutput.additionalContext` reminder (does not speak) |
| `scripts/remind-say.sh monitor`      | `PreToolUse:Monitor` hook stdin                 | injects reminder before a long watch starts (does not speak)              |
| `scripts/remind-say.sh agent`        | `PreToolUse:Agent` hook stdin                   | injects reminder before sub-agent dispatch (does not speak)               |
| `scripts/remind-say.sh prompt`       | `UserPromptSubmit` hook stdin                   | writes stdout reminder (auto-appended to context); does not speak         |

Adapters are thin. They:

1. Parse their own input format (hook JSON / argv / env).
2. Either (a) compute the text to speak and call `speak_text`, or
   (b) emit `hookSpecificOutput.additionalContext` JSON to nudge the
   model. A given adapter does one or the other, not both.
3. For speech-producing adapters: resolve the per-session voice via
   `resolve_speaker` first.

If the text or voice is missing, the adapter exits silently. This keeps
hook noise out of Claude Code's UI on edge cases (no session id, never
went through `SessionStart`, silenced, etc.).

### 3.3 Why the reminder hooks do not speak

`remind-say.sh` (and the four hook events that dispatch it) is the
only family of adapters that *injects context* rather than producing
audio. The reason: hook payloads (todo content, tool args, user
prompts) are typically English or terse non-sentence text, and
the VOICEVOX voices are Japanese — feeding the engine raw payload
strings would either fail or sound nonsensical. Editorial framing
(枕詞, summary, lead-in phrase) belongs to the model, which can
compose a proper Japanese sentence. The hooks' only job is to be a
**deterministic forcing function** that the model cannot forget at
todo-state-change moments.

PostToolUse hooks have a different output contract from SessionStart:
plain stdout goes only to the debug log, so the hook must return JSON
of the form `{"hookSpecificOutput": {"hookEventName": "PostToolUse",
"additionalContext": "..."}}` for the text to actually reach the
model's context. The hook is also configured **synchronous** (no
`async: true`) because the injected reminder must be in the context
before the model generates its next text response.

## 3.4 Environment variable configuration

The plugin exposes three user-configurable env vars (set in Claude Code's
`settings.json` `env` field) and two internal env vars (set by the plugin
itself during operation).

### User-configurable

| Variable | Read by | Default | Purpose |
|----------|---------|---------|---------|
| `SESSION_TTS_ENABLED` | `session-on.sh` | `1` | Initial activation default. `0`/`false`/`no` starts a new session silenced. |
| `SESSION_TTS_VOLUME` | `say-response.py` | `0.8` | Default playback volume. Overridden by the volume file when present. |
| `SESSION_TTS_ENGINE_URL` | `say-response.py`, `setup_engine.py` | `http://127.0.0.1:50121` | Engine HTTP endpoint (advanced/debug). The bootstrap probes it and, when nothing answers, starts the plugin's engine on its host and port. |

### Internal (set by the plugin, not for user configuration)

| Variable | Set by | Read by | Purpose |
|----------|--------|---------|---------|
| `SESSION_TTS_SPEAKER_ID` | `speak_text()` | `say-response.py` | Voice id for `/audio_query` and `/synthesis`. |
| `SESSION_TTS_SESSION_ID` | `speak_text()` | `say-response.py` | Session id for per-session pidfile scoping. |

### Priority chain

- **Activation**. `silenced` records OFF. `speaker` without `silenced` records ON. Only a session without either file uses `SESSION_TTS_ENABLED`, which defaults to ON.
- **Volume**: volume file > `SESSION_TTS_VOLUME` > hardcoded `0.8`
- **Engine URL**: `SESSION_TTS_ENGINE_URL` > hardcoded `http://127.0.0.1:50121`

## 4. Disk layout (`~/.claude/session-tts/`)

State is keyed by user, not by repo, so all sessions share the engine
(whose voice models ship inside it).

```
~/.claude/session-tts/
├── voicevox-engine/              # extracted VOICEVOX Engine (macos-arm64)
│   ├── run                       # ENGINE_BIN
│   └── model/*.vvm               # bundled voice models
├── voicevox-engine.pid           # last-launched engine PID (best-effort)
├── engine.log                    # engine stdout+stderr
├── setup.lock                    # flock serializing concurrent bootstraps
├── setup.log                     # SessionStart background bootstrap log
├── index                         # voice rotation cursor (0..len(VOICE_IDS)-1)
├── volume                        # user-wide afplay --volume coefficient (0.0..1.0); absent or invalid → default 0.8
├── chain-orca-<orca_session_id>  # last session ID started in that Orca chat
├── chain-pid-<claude_pid>        # last session ID started by that Claude Code process
└── sessions/
    └── <session_id>/             # per-session directory (all state colocated)
        ├── speaker               # assigned speaker_id (style_id)
        ├── pan                   # stereo position in [-1, 1], scaled by PAN_RANGE at playback
        ├── silenced              # presence file → session is muted
        └── playback              # current playback's process group id
```

Invariants:

- A session has a voice **iff** `sessions/<sid>/speaker` exists. The
  file is created when the session first becomes active — on its first
  `SessionStart` with TTS enabled, or on `/session-tts:tts on` for a
  session that started disabled — and is read by every subsequent hook
  and skill adapter. It is rewritten only when it holds an id outside
  the current voice table (see §5).
- `sessions/<sid>/pan` is written by `ensure_pan` whenever
  `ensure_speaker` runs (first active `SessionStart`, `/session-tts:tts
  on`, and every speech via `resolve_speaker`) and holds no valid
  position yet. A session that already had a voice before 0.15.0 gets
  its position on its next speech. Once valid, it is never rewritten,
  so the position survives clear/compact re-fires and `tts off`/`on`.
- A session is silenced **iff** `sessions/<sid>/silenced` exists. The
  speaker and silenced files are independent, so toggling silence does
  not change voice.
- When a new session uses `SESSION_TTS_ENABLED=0`, it starts with `silenced`
  present and no `speaker`. `/session-tts:tts on` assigns the voice and
  removes `silenced` to perform late activation.
- `sessions/<sid>/playback` reflects the most-recently-launched
  `say-response.py` process group **for that session**. Different
  sessions have separate pidfiles. All utterance types within a
  session share this one pidfile and preempt uniformly: a new
  utterance SIGTERMs the recorded group, then registers itself.
  Stale entries are harmless because `kill_previous_playback`
  swallows both `ProcessLookupError` and `PermissionError` from
  `os.killpg`.
- `volume` holds the `afplay --volume` coefficient and is read by
  `say-response.py::resolve_playback_volume()` **per chunk** (not
  once per process), so an adjustment via `/session-tts:volume`
  applies to the next chunk of any in-flight utterance. The file is
  user-wide (one entry, no `<session_id>` subdirectory) — concurrent
  sessions share one volume. Absent / unreadable / out-of-range
  contents fall back to the built-in default (0.8).

## 5. Voice assignment

Five VOICEVOX voices are baked in as `SESSION_TTS_VOICE_IDS` in
`scripts/lib/voice-context.sh`. Each entry is the style id of the
character's ノーマル style in VOICEVOX Engine 0.26.2, as listed by
the engine's `/speakers`, and is passed as `speaker` to `/audio_query`
and `/synthesis`.

| Rotation | Character | Style | Style id |
|----------|-----------|-------|----------|
| 0 | ずんだもん | ノーマル | 3 |
| 1 | 四国めたん | ノーマル | 2 |
| 2 | 春日部つむぎ | ノーマル | 8 |
| 3 | 冥鳴ひまり | ノーマル | 14 |
| 4 | 東北きりたん | ノーマル | 108 |

Each VOICEVOX character has its own terms of use, and published audio
needs a credit such as `VOICEVOX:ずんだもん`.

Rotation algorithm (`ensure_speaker` in `voice-context.sh`):

```
if sessions/<sid>/speaker holds an id in VOICE_IDS: keep it
prev = read(index_file) or -1
next = (prev + 1) mod len(VOICE_IDS)
sessions/<sid>/speaker = VOICE_IDS[next]
index_file = next
```

Why a separate `index` cursor instead of, say, hashing the session id?
Predictability: if you open five sessions back-to-back, you get all
five different voices in order. With a hash you might collide.

Only sessions that become active take a slot. After checking for a
carried-over state, if the session has neither `speaker` nor `silenced`, `session-on.sh` applies
`SESSION_TTS_ENABLED` before calling `ensure_speaker`. A session that
starts silenced creates `silenced` and exits without a voice. It gets a
voice from `ensure_speaker` when activated via `/session-tts:tts on`.

On `resume`, `compact`, or `clear`, a silenced session exits before
voice assignment. For an active session, `ensure_speaker` keeps the
valid id and `newly_assigned` skips the "TTSを開始します。" announcement.
The hook injects the narration context again.

`/clear` can start a conversation with a new session ID. Every
`SessionStart` records its ID in `chain-<key>` and reads the ID the file
held before. The key is `orca-$ORCA_AGENT_SESSION_ID` inside an Orca chat,
whose `/clear` (run from the Orca UI) starts a new Claude Code process that
reports source `startup` while the Orca session ID stays the same. Elsewhere
the key is `pid-$PPID`: `/clear` stays in one process and the hook command
uses `exec`, so the parent PID is shared by the old and new session. An
Orca chat carries state for every source; a PID key carries it only for
source `clear`, because a PID can be reused by an unrelated process. When
the new session has neither `speaker` nor `silenced`, `silenced`, `pan`, and
`speaker` are copied from the previous session before the initial default
applies. The old session retains its state if resumed later. Only a top-level Claude
process reads or writes the chain. A Claude process started inside another one
(for example `claude -p` run from the Bash tool) inherits
`ORCA_AGENT_SESSION_ID`, so the hook checks the initial environment of its
parent, the Claude process, with `ps eww`. Claude Code sets `CLAUDECODE` for its
children, so a nested process has it and a top-level one does not. A nested
process skips the chain entirely: it copies no state and does not become the
entry that a later `/clear` reads.

```mermaid
flowchart LR
    Old["SessionStart (old ID)"] --> Record["chain-key = old ID"]
    Record --> Start["SessionStart (new ID, same key)"]
    Start --> Restore["Read old ID, copy TTS state, chain-key = new ID"]
```

`resolve_speaker` also calls `ensure_speaker` for an active session, so
a speaker file holding an id outside the table (an AivisSpeech style id
written by 0.13 or earlier) is replaced by the next voice in the
rotation the next time the session speaks, instead of the engine
rejecting every synthesis request. Silenced sessions are left as they
are until they are turned on.

### 5.1 Stereo position

`ensure_pan` (called at the start of `ensure_speaker`) keeps a valid
`sessions/<sid>/pan` and otherwise writes a uniformly random position
in `-1.000..1.000` (bash `$RANDOM`). Positions are independent per
session, so two sessions can land close together; unlike the voice
there is no rotation cursor. A file that is unreadable or outside
`[-1, 1]` is replaced the next time `ensure_speaker` runs, and
`say-response.py::resolve_pan()` plays such a file centred in the
meantime.

The file stores the position, not the pan: `resolve_pan()` multiplies
it by `PAN_RANGE` (0.8). Changing that one constant moves every
session, including existing ones, and keeps both ears audible as long
as it is below 1.

## 6. Engine bootstrap

`python/setup_engine.py` runs in the background on each `SessionStart`
for an active session and on late activation. The whole run holds an exclusive
`flock` on `setup.lock`, so concurrent sessions do not download or
spawn twice; the later ones find the engine ready. The setup runs four
idempotent steps:

1. **`migrate_legacy_engine`** — upgrade path from the AivisSpeech
   Engine used by 0.13 and earlier. If `engine.pid` exists and that
   pid is still running from `~/.claude/session-tts/engine/`, send
   SIGTERM to its process group (SIGKILL after 10 s), then delete the
   pid file and the `engine/` directory. Both paths are fixed
   constants under the home directory; a recycled pid that now belongs
   to another program is not signalled.
2. **`ensure_engine_binary`** — if `voicevox-engine/run` is missing,
   download `voicevox_engine-macos-arm64-0.26.2.7z.001` (single part,
   about 1.8 GB) from GitHub Releases into a temp directory under the
   data directory, extract it via `py7zr`, and move `macos-arm64/` into
   place. The archive bundles the voice models (`model/*.vvm`), so
   there is no model install step.
3. **`ensure_engine_running`** — if `GET /version` does not respond,
   spawn `run --host <host> --port <port> --cpu_num_threads 4` with
   `start_new_session=True` so it outlives the hook process, and wait
   up to 60 s for `/version` (startup takes about 10 s). The default
   endpoint is `127.0.0.1:50121`, distinct from the VOICEVOX desktop
   app's default 50021, so the two never collide. On macOS,
   `taskpolicy -t 0 -l 0` is prepended to give the engine the highest
   throughput / latency tiers.
4. **`import_legacy_user_dict`** — after VOICEVOX is ready, read
   `AivisSpeech-Engine/user_dict.json` from the macOS user Application
   Support directory if it exists. Read the VOICEVOX dictionary via
   `GET /user_dict` and skip entries whose UUID or width-normalized
   surface already exists. Import the remaining entries via
   `POST /import_user_dict?override=false`. Join multiple pronunciation
   phrases, retain the first phrase's accent, and map AivisSpeech-specific proper nouns to
   VOICEVOX's general proper noun. Record completion in
   `aivisspeech-user-dict-imported` under the plugin data directory.
   A failed import retries at the next setup. The source file stays intact.

5. **`sync_default_user_dict`** — register `DEFAULT_READINGS` (English
   developer words the engine reads letter by letter or with wrong
   sounds, such as README, JSON, and npm) in the VOICEVOX user
   dictionary. Entries get UUIDs derived from the surface (uuid5), so a
   later version that changes a reading updates the entry in place via
   `POST /import_user_dict?override=true`. A surface already present
   under another UUID is left untouched. Because the engine matches a
   surface at the start of a longer token and spells the rest letter by
   letter, the plural of each alphabetic entry and a few verb forms are
   registered too. A possessive `'s` cannot be
   registered (the engine never matches an apostrophe inside a surface),
   so it reads as the entry plus a spelled-out S, the same as before. This runs on every setup; when
   nothing differs it costs one `GET /user_dict`.

Typical re-runs hit only the first half of step 3 (a sub-100 ms
`/version` probe) plus the dictionary read of step 5, then exit. The whole bootstrap is wrapped in a single
`try/except` and logs failures into `setup.log`; nothing is propagated
back to the foreground hook so a transient network blip does not break
session start.

## 7. Text processing (`say-response.py`)

### 7.1 Cleanup (`clean`)

The Stop hook hands us `last_assistant_message`, which is Markdown.
Reading Markdown verbatim sounds awful (asterisks, backticks, table
pipes, fenced code blocks), so we strip aggressively *before* chunking.

Stripped:

- Fenced code blocks and 4-space indented code (entirely)
- Table rows (any line containing `|`) and table separators (`---`,
  `:--`)
- Blockquotes and shell-prompt lines (`> `, `$ `)
- Headings (`#`) and inline emphasis (`**`, `*`, `` ` ``)
- Bare URLs (`https?://\S+`)
- Markdown images (entirely; alt text rarely speaks well)
- Markdown links (kept the label, dropped the URL)
- Decorative dash runs of 2+ from `―—–─━` (e.g. ` Insight ―――`,
  `━━━ section ━━━`) — collapsed to a single space. A lone `—` / `–`
  is left alone so it can still function as prose punctuation.
- A period between ASCII or full-width digits becomes `てん`, as in
  `0.15.1` and `１.２.３`. Any other period followed by a non-whitespace
  character becomes a space. Periods followed by whitespace or at the
  end of the text are preserved.
- All-caps tokens (including `UPPER_SNAKE` identifiers) are split at `_`
  into parts joined by a space. The engine spells a capitalised word
  letter by letter but reads the lower-case form as a word, so a part is
  lower-cased when it is an English word: 4+ letters, listed in
  `/usr/share/dict/words` directly or after removing a simple `-s`, `-es`,
  `-ed`, `-d`, or `-ing` suffix (`SELECT`, `NEEDED`, `MAX`, `PASS`).
  Other parts keep their case and are spelled as acronyms (`API`, `OIDC`,
  `HMAC`). Parts of 3 letters or fewer are never lower-cased, because
  nearly every 3-letter acronym (`ALB`, `URI`, `LED`) is also a list
  entry. Likewise a part whose suffix stripping (`-s`, `-es`, `-ed`, `-ing`) leaves a stem under 4 letters (`DIRS`, `APIS`, `ACLS`) is not lower-cased, even when the whole part is a list entry; `PASS`, `LOAD` and the status words are exempt. A short exception set covers `CORS` and `SYNCED`, which the
  engine reads badly. If the word list is missing, only the status words
  (`PASS`, `FAIL`, ...) are lower-cased. Lower-case variants of the
  dictionary entries whose upper-case form is lower-cased (`claude`, and
  so on) are registered so those words keep their reading.
- Token-leading `!` (e.g. GitLab `MR !107`, `!42`, `!Important`) —
  stripped. The `!` there is a reference sigil, not an exclamation;
  without this the engine treats it as a sentence boundary and
  cleaves the number off from its prefix. Mid- and end-of-word `!`
  (`Done!`, `Wow! Great`) keeps its exclamation prosody.

Special-cased: list items keep their source paragraph (no extra `\n\n`)
so playback flows naturally; instead each item gets a trailing `。` if
it lacks one. That gives the synthesizer a clause-level pause between
items without the longer paragraph-level gap. The same `。` insertion
also runs **on the line that immediately precedes a list** when that
line is not itself a list item — without it, a Markdown structure like

```
MR !108 (draft) <URL>
  - first item
  - second item
```

would join into `MR !108 (draft) first item second item` after URL
stripping and the listener would hear the intro and the first item as
one breathless phrase. The break gives the intro a proper clause end.

Heading folding: a markdown heading paragraph (single line matching
`#{1,6}\s+\S`) is *not* emitted on its own. Its cleaned text is held
over and prepended to the next non-heading paragraph with a `。`
separator, so a `## 検証` followed by its section body produces one
paragraph, not two. Without this, the heading would render as its own
≤ a few-character chunk bracketed by `prePhonemeLength` lead-in +
`afplay` device-open overhead, audibly isolating a single word. If a
heading is the last paragraph (no content follows), it is emitted
on its own as a fallback. Regular paragraph breaks are preserved.

Cleanup keeps the full result so playback can detect replies beyond
`MAX_TEXT_LENGTH = 2000` characters.

### 7.2 Chunking (`split_into_chunks`)

Two-level split:

1. Paragraphs (split on `\n\n`+).
2. In each paragraph, pack sentences separated by `。．！？!?`
   or ASCII `.` within the chunk budget. Keep commas inside
   sentences that fit to limit the number of playback pauses.

Bounds:

- `FIRST_CHUNK_MAX = 60` chars is the target for early playback.
  If the first sentence exceeds it, end the first chunk at the last
  `、` or `，` within the target. If neither occurs there, extend
  to the next clause, sentence, or paragraph boundary.
- `LATER_CHUNK_MAX = 250` chars — later chunks are closer to the
  engine's "sweet spot" (the docs warn that `> 1000` chars per
  `/synthesis` call collapses prosody into monotone and may leak
  memory).
- When a later sentence exceeds the budget, split at the last
  `、` or `，` within it, then at the last space if there is no comma.
  Use a fixed-width slice only if neither boundary is available.
- `MAX_CHUNKS = 8` is the playback limit for content chunks. When
  playback truncates the chunk list, it appends `「以下、省略します。」`.

Speed adaptation: if `len(chunks) >= FAST_SPEED_CHUNK_THRESHOLD (4)`,
all chunks are synthesized with `speedScale = FAST_SPEED_SCALE (1.2)`.
Multi-paragraph answers get sped up so they don't drag.

### 7.3 Reply summaries

The Stop and StopFailure adapter enables summarization. If the cleaned
reply exceeds 2,000 characters or produces more than eight chunks, the
core passes the original reply on stdin to `claude -p --model haiku`. The
fixed system prompt asks for one short paragraph in plain spoken Japanese
that preserves decisions, results, and questions for the listener.

`--safe-mode` disables installed plugins, `disableAllHooks` disables
configured hooks, `--tools ""` disables tools, and
`--no-session-persistence` skips recording the summary session. The CLI
inherits the user's authentication. The summary process belongs to the
same playback process group, so a new utterance or session exit can
cancel it while the CLI is running.

A successful summary goes through the same cleanup and chunking. After
a CLI failure, a 30-second timeout, or a summary that is empty after
cleanup or exceeds either playback limit, the original is truncated at
2,000 characters and then at eight chunks as before. Other adapters use
the same truncation limits without calling Haiku.

### 7.4 Synthesis tweaks

- `prePhonemeLength = 0.5` — pads each chunk's leading silence so
  `afplay`'s device-open transient (especially on Bluetooth) lands
  inside the silence rather than over the first phoneme.
- `httpx.Client` is shared across all chunks for a single utterance so
  TCP+TLS keep-alive cuts the per-chunk latency.
- Failed `/synthesis` calls are skipped (not aborted): better to lose
  one sentence than to leave the user wondering why nothing is being
  read.

### 7.5 Playback volume

Every chunk is played via `afplay --volume <coefficient>`. The
coefficient is resolved per chunk in `player_worker` via
`resolve_playback_volume()`:

1. Read `~/.claude/session-tts/volume`.
2. Parse as float; reject anything outside `[0.0, 1.0]`.
3. Fall back to `DEFAULT_PLAYBACK_VOLUME = 0.8` on any failure
   (missing file, parse error, out-of-range).

The default is below 1.0 because macOS has no native way to make
`afplay` follow the system "alert volume" — without the cap, TTS
would dominate over notifications and music when system volume is
up. Per-user override is provided by the `/session-tts:volume`
skill (`skills/volume/volume.sh`), which validates the value and
writes it to the same file. The file is read per chunk rather than
once per `say-response.py` process so an in-flight utterance picks
up a volume change starting with its next chunk.

### 7.6 Stereo panning

VOICEVOX's `outputStereo` only duplicates the mono channel and `afplay`
has no pan option, so `apply_pan()` places the voice in the plugin:
after `/synthesis` it reads the mono 16-bit WAV with `wave`, writes an
interleaved stereo WAV with `array`, and scales each channel by the
constant-power gains `L = cos θ`, `R = sin θ`, `θ = (pan + 1) · π/4`.
`L² + R²` is 1 at every position and neither gain exceeds 1, so samples
never clip. At centre each channel gets `cos(π/4) ≈ 0.707` of the mono
signal, about 3 dB below the mono playback of 0.14.x. Input that is not
mono 16-bit PCM is passed through unchanged. Only the standard library
is used (`audioop` was removed in Python 3.13). The volume coefficient
in §7.5 is still applied by `afplay` on top.

## 8. Single-flight playback (per session)

A new utterance must coordinate with any **in-progress utterance from
the same session**. The rule is uniform: **the newest utterance
preempts the previous one**. Every entry point — Stop / StopFailure
hook, Notification:permission_prompt hook, and mid-turn say.sh —
shares one per-session pidfile, and a new utterance SIGTERMs the
recorded process group before claiming the file.

Why preempt rather than queue: the mid-turn use case is "what is
Claude doing right now". If a new report is ready while the previous
one is still playing, the previous one is by definition stale and
forcing the user to listen through it before hearing the current
state hurts the very signal the plugin exists to deliver. Queueing
also let stale audio outlast its turn — the Stop hook for turn N+1
would still be talking about turn N. Preempt keeps audio aligned
with what the user actually wants to hear.

Different sessions never preempt each other — that would defeat the
per-session voice rotation by making only the most-recent session
audible. The pidfile is per-session.

Implementation uses POSIX process groups and a per-session pidfile:

1. The core reads `SESSION_TTS_SESSION_ID` from env and constructs
   `PIDFILE = ~/.claude/session-tts/sessions/<session_id>/playback`.
2. `kill_previous_playback()` reads `PIDFILE` and sends `SIGTERM` to
   the recorded process group (`os.killpg(pgid, signal.SIGTERM)`),
   stopping the previous Python adapter and its Claude CLI or `afplay` child.
   Missing or inaccessible process groups are ignored.
3. `register_self()` calls `os.setpgrp()` (becoming a new
   process-group leader) and writes its PID to `PIDFILE`. The PID
   doubles as the new process-group leader id, so the next utterance
   can `killpg` against it.
4. On clean exit, `clear_self()` removes its own pidfile entry — but
   only if the recorded PID still matches its own, so a later
   utterance that has already overwritten the file is not affected
   by the previous adapter's cleanup.

`os.killpg` (rather than `os.kill` against the bare pid) is required
because each utterance becomes a process-group leader via `setpgrp()`;
SIGTERMing the group is what brings down the child `afplay` along
with the python parent.

If `SESSION_TTS_SESSION_ID` is missing (defensive — should not happen
in practice because every adapter passes it), preemption degrades to
"no coordination at all" rather than failing. Better to risk a brief
overlap than to block on a missing key.

## 9. Hook subscriptions

`hooks/hooks.json` subscribes eight events. Audio-producing hooks are
`async: true` so they never block the turn flow; context-injecting
hooks are synchronous so their stdout (or `hookSpecificOutput`) reaches
the model before the next response.

| Event                                      | Adapter                       | async | Notes                                                                                  |
| ------------------------------------------ | ----------------------------- | ----- | -------------------------------------------------------------------------------------- |
| `SessionStart`                             | `session-on.sh`               | no    | voice rotation, instruction injection via stdout, self-backgrounded engine bootstrap   |
| `Stop`                                     | `dispatch.sh`                 | yes   | normal turn end; speaks the reply or summary; syncs the Orca chat title prefix         |
| `StopFailure`                              | `dispatch.sh`                 | yes   | API error; speaks the reply or summary; syncs the Orca chat title prefix              |
| `Notification` matcher `permission_prompt` | `notify-permission.sh`        | yes   | tool needs approval; speaks workspace-aware Japanese phrase                            |
| `PostToolUse` matcher `TodoWrite`          | `remind-say.sh todo`          | no    | does not speak; reminds the model to narrate the task transition                       |
| `PreToolUse` matcher `Monitor`             | `remind-say.sh monitor`       | no    | does not speak; reminds the model to narrate what is being monitored and why           |
| `PreToolUse` matcher `Agent`               | `remind-say.sh agent`         | no    | does not speak; reminds the model to narrate the delegated subtask + follow-up         |
| `UserPromptSubmit` (no matcher)            | `remind-say.sh prompt`        | no    | does not speak; reminds the model that this turn may be multi-step and to narrate it   |

Other `Notification` subtypes (`idle_prompt` etc.) are intentionally
**not** subscribed — narrating idle prompts is annoying and adds no
value over the existing visual prompt. Likewise the reminder hooks
target only matchers that mark a real milestone (Monitor = long
watch, Agent = sub-agent dispatch, TodoWrite = task transition,
UserPromptSubmit = new turn boundary). High-frequency tools like
Write / Edit / Bash are deliberately **not** matched, because firing
a reminder on every one of them would bloat the context and dilute
the signal.

`SessionStart` and all `remind-say.sh ...` hooks are synchronous
because they rely on stdout-as-context or `hookSpecificOutput` —
Claude Code only captures that output when the hook runs synchronously.
Async hooks are fire-and-forget and their stdout is discarded. To
keep `SessionStart` non-blocking despite being synchronous,
`session-on.sh` self-backgrounds the slow engine
bootstrap with `{ … } & disown`; the synchronous part (voice rotation
+ instruction heredoc) is essentially instantaneous.

## 10. How mid-turn narration gets invoked

The model is invited to narrate progress via the Claude Code **Bash
tool**, called synchronously on `${CLAUDE_PLUGIN_ROOT}/skills/say/say.sh`.
The call blocks for the duration of synthesis + playback, so the
SessionStart guidance constrains narration to short phrases at real
milestones (transition / problem / finding / pivot) — frequency
discipline is what keeps the cumulative blocking time tolerable.

Why a direct Bash call and not a skill / sub-agent: a `session-tts:say`
skill injects the full SKILL.md body into context on every invocation;
a sub-agent variant was prototyped to keep the SKILL.md / Bash output
out of the main context, but `claude --plugin-dir` testing showed that
sub-agent Bash sandboxes deny access to plugin cache paths — the agent
could `Skill`-launch `session-tts:say` but had no working way to run
the resulting Bash command. Both were ruled out by experiment.

Earlier versions of the plugin instructed the model to pass
`run_in_background=true` to detach synthesis + playback from the
turn. That requirement was retired in v0.10.0 at the user's
direction; the synchronous shape is the current contract.

The required call shape:

```
Bash(
  command: bash "${CLAUDE_PLUGIN_ROOT}/skills/say/say.sh" "<phrase>",
  description: "TTS report"
)
```

### 10.1 SessionStart instruction injection (broad guidance)

`session-on.sh` prints an instruction block to stdout on every
`SessionStart` for an active session, including after compaction. Per
`https://code.claude.com/docs/en/hooks`, stdout from `SessionStart`,
`UserPromptSubmit`, and `UserPromptExpansion` "is added as context
that Claude can see and act on" — `SessionStart` is the natural place
to teach the model when and how to narrate.

The injected text:

- declares that TTS is enabled,
- spells out the exact Bash call shape (with `${CLAUDE_PLUGIN_ROOT}`
  pre-expanded to the cached install path) and notes that the call
  is synchronous — `run_in_background` MUST NOT be passed,
- lists the four moments to invoke (transition / problem / finding /
  pivot),
- requires every utterance to begin with a brief lead-in phrase (枕詞)
  so the listener has a beat to register that an update is coming, and
- explicitly forbids per-tool narration and use for the final turn
  message (Stop already covers that).

### 10.2 Reminder hooks (deterministic forcing functions)

The `SessionStart` injection is broad guidance and decays in attention
as the conversation grows. Four hook events re-surface the narration
rule at **point-in-time moments** that map to one of the four
milestones (transition / problem / finding / pivot). All of them
dispatch through `scripts/remind-say.sh` with a trigger argument,
which produces the appropriate `hookSpecificOutput.additionalContext`
(or stdout, for UserPromptSubmit) — that is, no audio is produced;
just a short reminder Claude reads before the next response.

A subagent shares the lead's `session_id`, and its tool-event payloads
carry a non-empty `agent_id`. `remind-say.sh` exits without output for
such payloads, so reminders reach only the lead conversation.

| Trigger          | Hook event / matcher                | Milestone it forces                                                   |
| ---------------- | ----------------------------------- | --------------------------------------------------------------------- |
| `todo`           | `PostToolUse` / `TodoWrite`         | task transition (todo state changed)                                  |
| `monitor`        | `PreToolUse` / `Monitor`            | long watch starting; model should describe what is being monitored    |
| `agent`          | `PreToolUse` / `Agent`              | sub-agent dispatch; model should describe the delegated subtask       |
| `prompt`         | `UserPromptSubmit` (no matcher)     | new turn boundary; model should narrate progress if this is multi-step |

Why these matchers specifically:

- `TodoWrite` is the canonical signal of a task transition — its very
  semantics (marking items `in_progress`/`completed`) *are* the transition.
- `Monitor` and `Agent` mark entry into long-running or delegated work
  — both are natural moments for "what's happening next" narration.
- `UserPromptSubmit` is the only event that fires at the start of every
  turn, before any tool call. It catches multi-step turns that don't
  go through TodoWrite.
- High-frequency tools (`Write` / `Edit` / `Bash`) are deliberately
  not matched — firing on every one of those would bloat the context
  and dilute the signal. A subset selection is the whole point.

Each reminder ends with the same boilerplate (`Skip if you just
narrated in the immediately preceding step.`) so the model
self-throttles when several triggers fire close together (e.g. user
prompt → todo update on the same turn).

## 11. Skills

### 11.1 `/session-tts:tts <on|off|toggle|status>`

Pure shell adapter at `skills/tts/tts.sh`. Toggles the presence of
`~/.claude/session-tts/sessions/$CLAUDE_CODE_SESSION_ID/silenced`. The
skill is declared `disable-model-invocation: true` so the model never
calls it on its own — it is purely user-driven.

When `tts on` is called on a session that starts silenced (via
`SESSION_TTS_ENABLED=0`), the adapter performs **late activation**:
removes the silenced flag, outputs the narration context (same heredoc
as `session-on.sh`), ensures the engine is running, and announces
"TTSを開始します。" — enabling full TTS mid-session.

When silencing the session (`off`, or `toggle` flipping to off), the
adapter reads the session's pidfile and sends `SIGTERM` to that
process group, then removes the pidfile. Without this step, calling
`tts off` mid-utterance would leave the current chunk queue draining
even though new utterances are blocked — surprising and frustrating.
Targeting only the session's own pidfile means a concurrent session's
audio is never affected.

### 11.2 (retired) `/session-tts:say`

Removed in v0.7.0. The previous slash-command skill made the say path
model-invocable, but every call (a) blocked the main turn until
synthesis and playback finished and (b) dumped the SKILL.md body and
Bash output into the main context. Both costs were unacceptable for a
mid-turn "report" use case.

A sub-agent variant (`agents/tts-speaker.md`) was also prototyped to
move the SKILL.md / Bash output out of the main context, but `claude
--plugin-dir` testing showed that sub-agent Bash sandboxes deny access
to plugin cache paths — the agent could `Skill`-launch `session-tts:say`
but had no working way to actually run the resulting Bash command. The
agent was discarded for the same v0.7.0.

The current entry point is a direct synchronous **Bash tool** call on
`${CLAUDE_PLUGIN_ROOT}/skills/say/say.sh`, made by the main Claude after
seeing the SessionStart guidance. See §10.

The underlying script `skills/say/say.sh` is unchanged and still used by
the hook adapters.

## 12. Concurrency model and invariants

- **Multiple sessions, one engine.** All Claude Code sessions on the
  same machine share `~/.claude/session-tts/voicevox-engine/`. The engine is a
  single OS process bound to `127.0.0.1:50121`; concurrent sessions
  send concurrent HTTP requests and the engine handles them.
- **Multiple sessions, independent playback.** Single-flight is
  **per session**, not global. Sessions A and B can speak
  simultaneously; macOS audio mixes them and the per-session voice
  rotation is what makes the result intelligible. Only same-session
  preemption is allowed (a fresh reply in session A replaces an
  in-progress reply in session A).
- **Crash safety.** A killed Python process leaves a stale entry in
  its `playback/<session_id>` pidfile and possibly a stale temp WAV.
  Both are self-correcting on the next utterance from that session
  (`killpg` no-ops, temp files are unlinked after `afplay` per
  chunk). Other sessions are unaffected.
- **Hook re-entrancy.** `SessionStart` may fire many times with the same
  ID on resume and compact. The conversation chain preserves state when the
  ID changes. `ensure_speaker` keeps a valid voice and `ensure_pan` keeps
  a valid position. The engine bootstrap is idempotent and serialized
  by `setup.lock`.

## 13. External dependencies

- **`uv`** — Python runtime; adapters call
  `uv run --directory ${CLAUDE_PLUGIN_ROOT}/python python ...`.
- **`jq`** — JSON parsing in shell adapters.
- **`afplay`** — built into macOS; plays the synthesized WAVs.
- **`taskpolicy`** — built into macOS; used to boost engine scheduling
  priority. Optional — falls back to default scheduling if absent.
- **VOICEVOX Engine** — local TTS engine with bundled voice models,
  downloaded from GitHub Releases (`VOICEVOX/voicevox_engine`) on first
  use.

## 14. Adding a new input source

To add another adapter (e.g. a new hook event, or a new skill):

1. Write an adapter script that produces a plain UTF-8 text string and
   resolves the session id from whatever its input contract supplies.
2. Source `lib/voice-context.sh`.
3. Call `resolve_speaker "$session_id"` to get the speaker id (exit
   silently if it returns failure).
4. Call `speak_text "$speaker_id" "$text"`.

The core does not need to change. Hook payload shapes never leak past
the adapter.

## 15. Unit tests

`python/tests/` holds pytest tests for the pure text-processing layer
of `say-response.py` (`clean`, `_strip_inline_markdown`, `_force_split`,
`split_into_chunks`) and for the stereo panning (`resolve_pan`,
`apply_pan`). Each text-normalization rule is covered by a
parametrized block so a regression points at the specific behavior
that broke. Shell-level tests run `say.sh`, `remind-say.sh`,
`session-on.sh`, and `tts.sh` against an isolated `HOME` with a stub
`uv` (voice rotation, the enable gate, late activation, legacy speaker
ids, pan assignment and stability). `test_setup_engine_migration.py`
covers stopping and removing the legacy AivisSpeech install, plus
dictionary conversion, import, and retry against a mocked engine.
`test_default_readings.py` checks the default reading sync against a
mocked engine and, when the local engine is reachable, runs every listed
word through `clean()` and `/audio_query`.

Run locally:

```sh
cd session-tts/python
uv sync --extra dev
uv run pytest
```

CI: `.github/workflows/session-tts-python-tests.yml` runs the same on
every push/PR that touches the Python runtime or the core script.

Out of scope for these tests (intentionally — they need shell-level
or live-engine harnesses):

- HTTP synthesis (`synth_chunk`, `synth_worker`)
- Threading and `afplay` orchestration
- Pidfile / process-group preemption
- `setup_engine.py` download, extract, and engine start (network + 7z)

The pytest layer is the lower of two test tiers. Plugin behavior at
the hook / live-audio level is still verified by `claude --plugin-dir
<source>` per the repo's plugin testing convention.

## 16. Versioning

Per the repo's plugin checklist, behavior changes touch all of:

- `session-tts/scripts/*` and/or `python/*`
- `session-tts/.claude-plugin/plugin.json` (version + description)
- `.claude-plugin/marketplace.json`
- `README.md` (plugin table row, overview, "How it works",
  "Configuration")

A change to the set of hook events that speak, or to the set of voices
in the rotation, is a breaking change and bumps the major version
(the minor version while the plugin is below 1.0; 0.14.0 replaced the
voice set and the engine; 0.15.0 added the per-session stereo
position).
