# Shows the session's voice as a prefix on its Orca chat title, e.g.
# "[ずんだもん] Fix the login bug", so the listener can match a voice to a
# chat tab. Source after lib/voice-context.sh.
#
# sync_orca_title <speaker_id>
#   Inside an Orca chat (ORCA_AGENT_SESSION_ID set and `orca` on PATH),
#   renames the chat so its title starts with "[<voice name>] " for the
#   given speaker id, or without any voice prefix when the id is empty
#   (silenced or no voice).
#   Leaves the title alone when it already matches. Does nothing outside
#   Orca chats.

sync_orca_title() {
  local speaker_id="$1"
  [ -n "${ORCA_AGENT_SESSION_ID:-}" ] || return 0
  command -v orca >/dev/null 2>&1 || return 0

  local title
  title=$(orca agent show "orca_session_id:$ORCA_AGENT_SESSION_ID" --json |
    jq -r '.result.places[0].title // empty')
  [ -n "$title" ] || return 0

  local base="$title" name
  for name in "${SESSION_TTS_VOICE_NAMES[@]}"; do
    base="${base#"[$name] "}"
  done

  local prefix=""
  [ -n "$speaker_id" ] && prefix="[$(voice_name "$speaker_id")] "

  local wanted="$prefix$base"
  [ "$wanted" = "$title" ] && return 0
  orca chat rename --session "$ORCA_AGENT_SESSION_ID" --name "$wanted" >/dev/null
}
