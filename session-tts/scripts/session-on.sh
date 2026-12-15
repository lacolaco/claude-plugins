#!/bin/bash
# SessionStart hook handler.
#
# Three responsibilities:
#   1. Set the initial state from SESSION_TTS_ENABLED. A session that
#      starts silenced (0/false/no) gets no voice until /session-tts:tts on.
#      Later SessionStart events use the recorded state, including
#      state carried to the new session ID after /clear.
#   2. Assign a voice to this session (rotating through the configured
#      voices, see ensure_speaker). The assignment lives at
#      sessions/$session_id/speaker; once written it is kept across re-fires
#      (resume/compact/clear) so the voice stays stable for the session.
#   3. Make sure the local TTS engine is installed and running. Idempotent —
#      typical re-runs do nothing.

set -e

# shellcheck source=lib/voice-context.sh
. "${CLAUDE_PLUGIN_ROOT}/scripts/lib/voice-context.sh"

input=$(cat)
session_id=$(printf '%s' "$input" | jq -r '.session_id // empty')
if [ -z "$session_id" ]; then
  exit 0
fi

data_dir="$HOME/.claude/session-tts"
session_dir="$data_dir/sessions/$session_id"
source=$(printf '%s' "$input" | jq -r '.source // empty')

# Carry the state of the previous session of the same conversation. Each
# SessionStart records its ID under a conversation key and reads the ID the
# key held before. An Orca chat runs /clear as a new Claude process that
# reports source=startup, but keeps ORCA_AGENT_SESSION_ID, so every source
# carries state there. Elsewhere /clear stays in one process, so the parent
# PID (shared because the hook command uses exec) is the key and only
# source=clear carries state.
#
# Only a top-level Claude process takes part. A Claude process started inside
# another one (for example `claude -p` from the Bash tool) inherits the
# parent's environment, including ORCA_AGENT_SESSION_ID, and CLAUDECODE, which
# Claude Code sets for its children. A top-level process has no CLAUDECODE in
# the environment it started with, so the initial environment of the hook's
# parent (the Claude process) tells the two apart. A nested process neither
# reads nor writes the chain.
if ps eww -o command= -p "$PPID" 2>/dev/null | tr ' ' '\n' | grep -q '^CLAUDECODE='; then
  nested=1
else
  nested=0
fi
if [ "$nested" = "1" ]; then
  :
else
  if [ -n "${ORCA_AGENT_SESSION_ID:-}" ]; then
    chain_file="$data_dir/chain-orca-$ORCA_AGENT_SESSION_ID"
    carry=1
  else
    chain_file="$data_dir/chain-pid-$PPID"
    carry=0
    [ "$source" = "clear" ] && carry=1
  fi
  previous_session_id=$(cat "$chain_file" 2>/dev/null || true)
  mkdir -p "$data_dir"
  printf '%s\n' "$session_id" > "$chain_file"
  if [ "$carry" = "1" ] && [ -n "$previous_session_id" ] && [ "$previous_session_id" != "$session_id" ] &&
     [ ! -e "$session_dir/speaker" ] && [ ! -e "$session_dir/silenced" ]; then
    previous_session_dir="$data_dir/sessions/$previous_session_id"
    mkdir -p "$session_dir"
    for state in silenced pan speaker; do
      if [ -f "$previous_session_dir/$state" ]; then
        cp "$previous_session_dir/$state" "$session_dir/$state"
      fi
    done
  fi
fi

# Silenced sessions skip initialization and narration context.
if [ -e "$session_dir/silenced" ]; then
  exit 0
fi

# Apply the default only while the session has no recorded state.
if [ ! -e "$session_dir/speaker" ]; then
  case "${SESSION_TTS_ENABLED:-1}" in
    0|false|no)
      mkdir -p "$session_dir"
      touch "$session_dir/silenced"
      exit 0
      ;;
  esac
fi

# --- pick a voice for this session (only if it has no current voice) ---
newly_assigned=0
if ensure_speaker "$session_id"; then
  newly_assigned=1
fi

# --- inject mid-turn narration guidance into Claude's context ---
# SessionStart hook stdout is captured by Claude Code as additional context
# (https://code.claude.com/docs/en/hooks: "Any text your hook script prints
# to stdout is added as context for Claude"). This is the only point at
# which the plugin can teach the model how to narrate mid-turn progress.
plugin_root_for_instr="${CLAUDE_PLUGIN_ROOT}"
cat <<EOF
[session-tts] TTS is enabled for this session.

You can deliver **verbal task-progress reports during autonomous, multi-step
work** so the user can follow your progress by ear without reading every
message.

**Invoke via the Bash tool** (synchronous — do NOT pass \`run_in_background\`):

\`\`\`
Bash(
  command: bash "${plugin_root_for_instr}/skills/say/say.sh" "<lead-in + body, one short Japanese phrase>",
  description: "TTS report"
)
\`\`\`

The call blocks until synthesis and playback finish. Keep each phrase short
(under ~100 Japanese characters) so the turn doesn't stall, and only narrate
at real milestones — see the list below.

Call this at these moments:
EOF
cat <<'EOF'
- **Task transitions**: when you finish a task and move on to the next
- **Problems**: when a task hits an unexpected obstacle, error, or blocker
- **Important findings**: when investigation surfaces a notable result
- **Direction changes**: when you revise the plan or pivot the approach

Length: keep each prompt under ~100 Japanese characters.

**Format**: every phrase must begin with a brief lead-in (枕詞) before
the body, so the listener has a beat to register that an update is
coming instead of being dropped into content cold. Match the lead-in
to the moment:

- transitions: 「報告です。」「完了です。」「進捗です。」
- problems: 「問題発生です。」「エラーです。」
- findings: 「発見です。」「気づきです。」
- direction changes: 「方針転換です。」「アプローチを変えます。」

Examples (lead-in + body, adapt to the actual work):
- (transition) 「報告です。ログイン機能のテストが全て通りました。次はAPI部分の実装に入ります」
- (problem) 「問題発生です。ビルドが3つのmoduleで失敗しています。原因を調べます」
- (finding) 「発見です。キャッシュ設定が原因でレスポンスが遅くなっていました」
- (pivot) 「方針転換です。最初のREST実装は要件に合わないのでGraphQLに切り替えます」

Avoid:
- Mechanical tool announcements (e.g.「ファイルを読みます」「Bash実行します」)
- Per-tool narration; report at the milestone, not at each step
- The final response of a turn (Stop hook narrates the final assistant
  message automatically)

say.sh prints the phrase to stdout, so the Bash result already shows it
to the user: report through the say.sh call alone and do not repeat the
same sentence in your chat text.

say.sh itself skips speaking if TTS has been silenced via /session-tts:tts off,
so it's safe to call it without checking silence status.
EOF

# --- engine bootstrap + (optional) ready announcement ---------------------
# Both run in the background so SessionStart returns instantly. The
# announcement only fires when this is the first SessionStart for the session
# (newly_assigned=1) so /clear and /compact don't repeat it on every refire.
plugin_root="${CLAUDE_PLUGIN_ROOT}"
{
  uv run --directory "$plugin_root/python" \
    python "$plugin_root/python/setup_engine.py"
  setup_status=$?
  if [ "$newly_assigned" = "1" ] && [ "$setup_status" = "0" ]; then
    sid=$(resolve_speaker "$session_id") && speak_text "$sid" "TTSを開始します。" "$session_id"
  fi
} >> "$data_dir/setup.log" 2>&1 < /dev/null &
disown
