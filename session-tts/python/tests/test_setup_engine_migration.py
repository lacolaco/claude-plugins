"""Tests for setup_engine.py migration from the AivisSpeech engine install."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import time
from pathlib import Path
from types import ModuleType

import httpx
import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "setup_engine.py"


@pytest.fixture
def setup_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("setup_engine", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    data_dir = tmp_path / "session-tts"
    data_dir.mkdir()
    monkeypatch.setattr(module, "DATA_DIR", data_dir)
    monkeypatch.setattr(module, "LEGACY_ENGINE_DIR", data_dir / "engine")
    monkeypatch.setattr(module, "LEGACY_ENGINE_PID", data_dir / "engine.pid")
    monkeypatch.setattr(module, "LEGACY_USER_DICT", tmp_path / "user_dict.json")
    monkeypatch.setattr(module, "SETUP_LOCK", data_dir / "setup.lock")
    monkeypatch.setattr(module, "ENGINE_BASE_URL", "http://mock-engine.invalid")
    monkeypatch.setattr(module, "ensure_engine_binary", lambda: None)
    monkeypatch.setattr(module, "ensure_engine_running", lambda: None)
    monkeypatch.setattr(module, "sync_default_user_dict", lambda: None)
    return module


def _start_fake_engine(run: Path) -> subprocess.Popen[bytes]:
    run.parent.mkdir(parents=True, exist_ok=True)
    run.write_text("#!/bin/bash\nsleep 60 &\nwait\n")
    run.chmod(0o755)
    proc = subprocess.Popen(["bash", str(run)], start_new_session=True)
    time.sleep(0.3)
    return proc


def test_stops_legacy_engine_and_removes_its_dir(setup_engine: ModuleType) -> None:
    proc = _start_fake_engine(setup_engine.LEGACY_ENGINE_DIR / "run")
    setup_engine.LEGACY_ENGINE_PID.write_text(str(proc.pid))
    setup_engine.migrate_legacy_engine()
    assert proc.wait(timeout=5) is not None
    assert not setup_engine.LEGACY_ENGINE_PID.exists()
    assert not setup_engine.LEGACY_ENGINE_DIR.exists()


def test_leaves_unrelated_process_with_recycled_pid(
    setup_engine: ModuleType, tmp_path: Path
) -> None:
    other = _start_fake_engine(tmp_path / "elsewhere" / "run")
    try:
        setup_engine.LEGACY_ENGINE_PID.write_text(str(other.pid))
        setup_engine.migrate_legacy_engine()
        assert other.poll() is None
        assert not setup_engine.LEGACY_ENGINE_PID.exists()
    finally:
        other.kill()
        other.wait()


def test_no_legacy_install_is_a_noop(setup_engine: ModuleType) -> None:
    setup_engine.migrate_legacy_engine()
    assert list(setup_engine.DATA_DIR.iterdir()) == []


@pytest.mark.parametrize("legacy_arrays", [True, False])
def test_imports_legacy_dictionary_once_after_engine_starts(
    setup_engine: ModuleType, monkeypatch: pytest.MonkeyPatch, legacy_arrays: bool
) -> None:
    word_id = "12345678-1234-5678-1234-567812345678"
    word = {
        "surface": "担々麺",
        "priority": 5,
        "context_id": 1348,
        "part_of_speech": "名詞",
        "part_of_speech_detail_1": "固有名詞",
        "part_of_speech_detail_2": "一般",
        "part_of_speech_detail_3": "*",
        "inflectional_type": "*",
        "inflectional_form": "*",
        "stem": "担々麺",
        "yomi": "タンタンメン",
        "pronunciation": "タンタンメン",
        "accent_type": 3,
        "mora_count": 6,
        "accent_associative_rule": "*",
    }
    legacy_word = word.copy()
    if legacy_arrays:
        legacy_word.update(
            word_type="PROPER_NOUN_PERSON",
            context_id=1353,
            part_of_speech_detail_2="人名",
            stem=["担々", "麺"],
            yomi=["タンタン", "メン"],
            pronunciation=["タンタン", "メン"],
            accent_type=[3, 1],
            mora_count=[4, 2],
        )
    duplicate_id = "12345678-1234-5678-1234-567812345679"
    existing_id = "12345678-1234-5678-1234-567812345680"
    duplicate = dict(legacy_word, surface="TTS2")
    existing = dict(word, surface="ＴＴＳ２", pronunciation="ティーティーエス")
    original = json.dumps({word_id: legacy_word, duplicate_id: duplicate})
    setup_engine.LEGACY_USER_DICT.write_text(original)
    events = []
    monkeypatch.setattr(setup_engine, "ensure_engine_running", lambda: events.append("ready"))

    def import_dictionary(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert events[-1] == "ready"
            assert str(request.url) == "http://mock-engine.invalid/user_dict"
            events.append("read")
            return httpx.Response(200, json={existing_id: existing})
        assert events[-1] == "read"
        events.append("import")
        assert request.method == "POST"
        assert str(request.url) == "http://mock-engine.invalid/import_user_dict?override=false"
        assert json.loads(request.content) == {word_id: word}
        return httpx.Response(503 if events.count("import") == 1 else 204)

    with httpx.Client(transport=httpx.MockTransport(import_dictionary)) as client:
        monkeypatch.setattr(setup_engine.httpx, "get", client.get)
        monkeypatch.setattr(setup_engine.httpx, "post", client.post)
        assert setup_engine.main() == 1
        assert setup_engine.main() == 0
        assert setup_engine.main() == 0

    assert events == ["ready", "read", "import", "ready", "read", "import", "ready"]
    assert setup_engine.LEGACY_USER_DICT.read_text() == original
