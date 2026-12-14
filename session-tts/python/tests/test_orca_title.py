"""Tests for the Orca chat title prefix set by scripts/dispatch.sh."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

_PLUGIN_ROOT = Path(__file__).resolve().parents[2]
_DISPATCH = _PLUGIN_ROOT / "scripts" / "dispatch.sh"
_SID = "test-session"
_ORCA_SID = "orca-chat-1"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """Isolated HOME, a stub `uv`, and a stub `orca` holding one chat title."""
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text("#!/bin/bash\ncat > /dev/null\n")
    (bin_dir / "orca").write_text(
        "#!/bin/bash\n"
        f'state="{tmp_path}/title"\n'
        'case "$1 $2" in\n'
        '  "agent show") jq -n --arg t "$(cat "$state")" '
        "'{ok:true,result:{places:[{title:$t}]}}' ;;\n"
        '  "chat rename")\n'
        '    while [ $# -gt 0 ]; do [ "$1" = --name ] && printf %s "$2" > "$state"; shift; done\n'
        f'    echo rename >> "{tmp_path}/renames" ;;\n'
        "esac\n"
    )
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    e = dict(os.environ)
    e["HOME"] = str(home)
    e["PATH"] = f"{bin_dir}:{e['PATH']}"
    e["CLAUDE_PLUGIN_ROOT"] = str(_PLUGIN_ROOT)
    e["ORCA_AGENT_SESSION_ID"] = _ORCA_SID
    return e


def _session_dir(env: dict[str, str]) -> Path:
    d = Path(env["HOME"]) / ".claude" / "session-tts" / "sessions" / _SID
    d.mkdir(parents=True, exist_ok=True)
    return d


def _stop(env: dict[str, str], tmp_path: Path, title: str) -> str:
    (tmp_path / "title").write_text(title)
    r = subprocess.run(
        ["bash", str(_DISPATCH)],
        input=json.dumps({"session_id": _SID, "last_assistant_message": "完了です。"}),
        env=env, capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr
    return (tmp_path / "title").read_text()


def _renames(tmp_path: Path) -> int:
    f = tmp_path / "renames"
    return len(f.read_text().splitlines()) if f.exists() else 0


def test_prefixes_voiced_session(env: dict[str, str], tmp_path: Path) -> None:
    (_session_dir(env) / "speaker").write_text("3")
    assert _stop(env, tmp_path, "Fix login") == "[ずんだもん] Fix login"


def test_keeps_matching_title(env: dict[str, str], tmp_path: Path) -> None:
    (_session_dir(env) / "speaker").write_text("108")
    assert _stop(env, tmp_path, "[東北きりたん] Fix login") == "[東北きりたん] Fix login"
    assert _renames(tmp_path) == 0


def test_replaces_another_voice_prefix(env: dict[str, str], tmp_path: Path) -> None:
    (_session_dir(env) / "speaker").write_text("2")
    assert _stop(env, tmp_path, "[ずんだもん] Fix login") == "[四国めたん] Fix login"


def test_removes_prefix_when_silenced(env: dict[str, str], tmp_path: Path) -> None:
    d = _session_dir(env)
    (d / "speaker").write_text("3")
    (d / "silenced").touch()
    assert _stop(env, tmp_path, "[ずんだもん] Fix login") == "Fix login"


def test_outside_orca_leaves_title(env: dict[str, str], tmp_path: Path) -> None:
    (_session_dir(env) / "speaker").write_text("3")
    del env["ORCA_AGENT_SESSION_ID"]
    assert _stop(env, tmp_path, "Fix login") == "Fix login"
    assert _renames(tmp_path) == 0
