#!/bin/bash
# SessionEnd hook adapter. Fires when this session terminates
# (/clear, /compact, logout, etc.) and kills any in-flight TTS
# playback for this session so audio doesn't outlive the session
# that started it.
#
# On /clear, record the old session ID for the next SessionStart.

set -e

input=$(cat)
session_id=$(printf '%s' "$input" | jq -r '.session_id // empty')

[ -z "$session_id" ] && exit 0

data_dir="$HOME/.claude/session-tts"
session_dir="$data_dir/sessions/$session_id"
reason=$(printf '%s' "$input" | jq -r '.reason // empty')
if [ "$reason" = "clear" ] && { [ -e "$session_dir/speaker" ] || [ -e "$session_dir/silenced" ]; }; then
  # The hook command uses exec, so PPID identifies the Claude Code process.
  printf '%s\n' "$session_id" > "$data_dir/clear-$PPID"
fi

pidfile="$session_dir/playback"
[ -f "$pidfile" ] || exit 0

pgid=$(cat "$pidfile" 2>/dev/null || echo "")
if [ -n "$pgid" ]; then
  # SIGTERM the recorded process group, bringing down the python
  # adapter and its afplay child together.
  kill -TERM -- "-$pgid" 2>/dev/null || true
fi
rm -f "$pidfile"

exit 0
