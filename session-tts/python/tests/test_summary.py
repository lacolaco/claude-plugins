"""Exercise reply preparation with a Claude CLI stub and no audio."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


LONG_TEXT = "説明です。" * 500 + "\n\n最後の質問ですか？"
MANY_PARAGRAPHS = "\n\n".join(f"結果{i}です。" for i in range(9))


@pytest.fixture
def claude_stub(tmp_path, monkeypatch):
    executable = tmp_path / "claude"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "pathlib.Path(os.environ['CLAUDE_STUB_LOG']).write_text("
        "json.dumps([sys.argv[1:], sys.stdin.read()]))\n"
        "if os.environ.get('CLAUDE_STUB_FAIL') == '1':\n"
        "    sys.exit(1)\n"
        "if os.environ.get('CLAUDE_STUB_FAIL') == 'timeout':\n"
        "    import time\n"
        "    time.sleep(60)\n"
        "print(os.environ['CLAUDE_STUB_OUTPUT'])\n",
        encoding="utf-8",
    )
    executable.chmod(0o755)
    log = tmp_path / "claude.json"
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_STUB_LOG", str(log))
    monkeypatch.setenv("CLAUDE_STUB_OUTPUT", "**検証完了です。**")
    return log


@pytest.mark.parametrize("text", [LONG_TEXT, MANY_PARAGRAPHS], ids=["length", "chunks"])
def test_summarizes_original_reply_when_either_limit_is_exceeded(
    say_response, claude_stub, text
):
    cleaned = say_response.clean(text)
    assert say_response.prepare_chunks(text, cleaned, summarize=True) == ["検証完了です。"]
    args, stdin = json.loads(claude_stub.read_text())
    assert args[:3] == ["-p", "--model", "haiku"]
    assert "--safe-mode" in args
    assert json.loads(args[args.index("--settings") + 1]) == {"disableAllHooks": True}
    assert "--no-session-persistence" in args
    assert args[args.index("--tools") + 1] == ""
    assert stdin == text


@pytest.mark.parametrize(
    "text",
    [
        "短い返信です。",
        "a" * 2000,
        "短い返信です。\n\n```\n" + "x" * 3000 + "\n```",
        "\n\n".join(["段落です。"] * 8),
    ],
    ids=["short", "length-boundary", "removed-markdown", "chunk-boundary"],
)
def test_skips_claude_when_cleaned_text_fits(say_response, claude_stub, text):
    cleaned = say_response.clean(text)
    assert say_response.prepare_chunks(text, cleaned, summarize=True) == (
        say_response.split_into_chunks(cleaned)
    )
    assert not claude_stub.exists()


@pytest.mark.parametrize("failure", ["1", "timeout", "empty", "too long", "too many chunks"])
@pytest.mark.parametrize("text", [LONG_TEXT, MANY_PARAGRAPHS], ids=["length", "chunks"])
def test_failed_summary_keeps_existing_truncation(
    say_response, claude_stub, monkeypatch, failure, text
):
    monkeypatch.setenv("CLAUDE_STUB_FAIL", failure)
    if failure == "timeout":
        monkeypatch.setattr(say_response, "SUMMARY_TIMEOUT_SECONDS", 0.1)
    elif failure in {"empty", "too long", "too many chunks"}:
        monkeypatch.setenv(
            "CLAUDE_STUB_OUTPUT",
            {"empty": "  ", "too long": LONG_TEXT, "too many chunks": MANY_PARAGRAPHS}[failure],
        )
    cleaned = say_response.clean(text)
    expected = say_response.split_into_chunks(cleaned[:2000])
    if len(expected) > 8:
        expected = expected[:8] + ["以下、省略します。"]
    assert say_response.prepare_chunks(text, cleaned, summarize=True) == expected


def test_other_adapters_keep_existing_truncation(say_response, claude_stub):
    cleaned = say_response.clean(MANY_PARAGRAPHS)
    assert say_response.prepare_chunks(MANY_PARAGRAPHS, cleaned) == [
        *MANY_PARAGRAPHS.split("\n\n")[:8], "以下、省略します。"
    ]
    assert not claude_stub.exists()


def test_stop_adapter_enables_summary_and_forwards_original_reply(tmp_path):
    plugin_root = Path(__file__).resolve().parents[2]
    speaker = tmp_path / ".claude/session-tts/sessions/test-session/speaker"
    speaker.parent.mkdir(parents=True)
    speaker.write_text("3")
    uv = tmp_path / "uv"
    uv.write_text('#!/bin/bash\nprintf "%s\\n" "$SESSION_TTS_SUMMARIZE_REPLY"\ncat\n')
    uv.chmod(0o755)
    env = os.environ | {
        "HOME": str(tmp_path),
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "CLAUDE_PLUGIN_ROOT": str(plugin_root),
    }
    result = subprocess.run(
        ["bash", str(plugin_root / "scripts/dispatch.sh")],
        input=json.dumps({"session_id": "test-session", "last_assistant_message": LONG_TEXT}),
        env=env,
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    assert result.stdout == f"1\n{LONG_TEXT}"
