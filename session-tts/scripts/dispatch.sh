#!/bin/bash
# Stop / StopFailure hook adapter.
#
# Reads the hook payload from stdin, extracts `last_assistant_message`, and
# forwards it to the core (say-response.py) via the shared voice context
# helpers. The hook payload schema lives entirely inside this file — the
# core itself receives only plain text.

set -e

# shellcheck source=lib/voice-context.sh
. "${CLAUDE_PLUGIN_ROOT}/scripts/lib/voice-context.sh"
# shellcheck source=lib/orca-title.sh
. "${CLAUDE_PLUGIN_ROOT}/scripts/lib/orca-title.sh"

input=$(cat)
session_id=$(printf '%s' "$input" | jq -r '.session_id // empty')
text=$(printf '%s' "$input" | jq -r '.last_assistant_message // empty')

speaker_id=$(resolve_speaker "$session_id") || speaker_id=""

# Renaming the Orca chat takes about half a second, so it runs alongside
# playback instead of delaying it.
sync_orca_title "$speaker_id" &
title_sync=$!

if [ -n "$text" ] && [ -n "$speaker_id" ]; then
  SESSION_TTS_SUMMARIZE_REPLY=1 speak_text "$speaker_id" "$text" "$session_id"
fi

wait "$title_sync" || true
