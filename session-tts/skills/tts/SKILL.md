---
description: Toggle Claude Code TTS playback for the current session (session-tts plugin). SESSION_TTS_ENABLED sets the initial state (ON by default). This skill controls the current session across resume, compact, and clear. Argument is one of `on`, `off`, `toggle`, or `status` (default `status`).
disable-model-invocation: true
---

# TTS toggle ($ARGUMENTS)

The session-tts plugin reads Claude responses aloud via `Stop`, `StopFailure`, and `Notification` hooks. For a new session, `SessionStart` uses `SESSION_TTS_ENABLED` to set the initial state and assigns a voice if TTS starts ON. The session retains its ON or OFF state across resume, compact, and clear. Use this skill to silence the current session, re-enable it, or check its status.

The voice assigned to this session is decided once — at SessionStart, or on the first `tts on` for a session that started with `SESSION_TTS_ENABLED=0` — and stays the same after later `tts off`/`tts on`; only playback is gated.

The silence flag lives at `$HOME/.claude/session-tts/sessions/$CLAUDE_CODE_SESSION_ID/silenced`: when present, the dispatcher skips playback for this session. Other concurrent sessions stay as they are. Switching to `off` (directly or via `toggle`) additionally terminates any utterance that is still playing for this session, so the silence takes effect immediately rather than draining the current chunk queue. When `tts on` is called on a session that was silenced at start (via `SESSION_TTS_ENABLED=0`), it performs late activation: assigns the session a voice from the rotation, removes the silenced flag, ensures the engine is running, and injects the narration context.

Run the action below with the Bash tool. Default to `status` when `$ARGUMENTS` is empty.

```
bash "${CLAUDE_PLUGIN_ROOT}/skills/tts/tts.sh" "$ARGUMENTS"
```

Execute the requested action and report the resulting line. No additional explanation is needed.
