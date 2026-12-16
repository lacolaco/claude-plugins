"""Default English readings registered in the VOICEVOX user dictionary."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import httpx
import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "setup_engine.py"
_ENGINE_URL = "http://127.0.0.1:50121"


@pytest.fixture
def setup_engine() -> ModuleType:
    spec = importlib.util.spec_from_file_location("setup_engine", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _moras(client: httpx.Client, text: str) -> str:
    q = client.post("/audio_query", params={"text": text, "speaker": 8})
    q.raise_for_status()
    moras = "".join(m["text"] for ap in q.json()["accent_phrases"] for m in ap["moras"])
    # The engine spells the same sound two ways depending on the input.
    return moras.replace("スィ", "シ").replace("ジェエ", "ジェイ")


def test_readings_are_unique_katakana(setup_engine: ModuleType) -> None:
    surfaces = [surface for surface, _ in setup_engine.all_readings()]
    assert len(surfaces) == len(set(surfaces))
    assert len(surfaces) > len(setup_engine.DEFAULT_READINGS)
    for _, reading in setup_engine.all_readings():
        assert all("ァ" <= ch <= "ヺ" or ch == "ー" for ch in reading), reading
    assert dict(setup_engine.all_readings())["README"] == "リードミー"


def test_sync_skips_foreign_surface_and_is_idempotent(
    setup_engine: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    store: dict[str, dict] = {
        "foreign": {"surface": "ＲＥＡＤＭＥ", "pronunciation": "ヨミ"},
    }
    posted: list[dict] = []

    def fake_get(url: str, **_: object) -> httpx.Response:
        return httpx.Response(200, json=store, request=httpx.Request("GET", url))

    def fake_post(url: str, *, json: dict, **_: object) -> httpx.Response:
        posted.append(json)
        for word_id, word in json.items():
            store[word_id] = {"surface": word["surface"].translate(
                setup_engine._DICT_SURFACE_WIDTH), "pronunciation": word["pronunciation"]}
        return httpx.Response(204, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "post", fake_post)
    setup_engine.sync_default_user_dict()
    setup_engine.sync_default_user_dict()

    assert len(posted) == 1
    assert "README" not in {w["surface"] for w in posted[0].values()}
    assert len(posted[0]) == len(setup_engine.all_readings()) - 1


def test_engine_reads_every_listed_word_correctly(setup_engine: ModuleType) -> None:
    """Run each word through clean() and the real /audio_query path."""
    try:
        httpx.get(f"{_ENGINE_URL}/version", timeout=1.0).raise_for_status()
    except (httpx.HTTPError, OSError):
        pytest.skip("VOICEVOX engine is not reachable")

    say = importlib.util.spec_from_file_location(
        "say_response", _SCRIPT_PATH.parents[1] / "scripts" / "say-response.py"
    )
    assert say is not None and say.loader is not None
    say_response = importlib.util.module_from_spec(say)
    say.loader.exec_module(say_response)

    setup_engine.ENGINE_BASE_URL = _ENGINE_URL
    setup_engine.sync_default_user_dict()

    misread = []
    with httpx.Client(base_url=_ENGINE_URL, timeout=30.0) as client:
        for surface, reading in setup_engine.all_readings():
            actual = _moras(client, say_response.clean(f"{surface}を確認する。"))
            expected = _moras(client, f"{reading}を確認する。")
            if actual != expected:
                misread.append((surface, reading, actual, expected))
    assert not misread


# Inflected forms seen in replies. Each is compared with the
# plain reading of the expected katakana, so none may fall back to the
# letter-by-letter "...エス" that a prefix-only dictionary match produces.
_INFLECTED = {
    "agents": "エージェンツ",
    "subagents": "サブエージェンツ",
    "caches": "キャッシュズ",
    "cached": "キャッシュド",
    "caching": "キャッシング",
    "chores": "チョアズ",
    "feats": "フィーチャーズ",
    "TODOs": "トゥードゥーズ",
    "worktrees": "ワークツリーズ",
    "JSONs": "ジェイソンズ",
    "READMEs": "リードミーズ",
    "applied": "アプライド",
    "applies": "アプライズ",
    "applying": "アプライング",
    "npms": "エヌピーエムズ",
}


def test_inflected_forms_read_as_one_word(setup_engine: ModuleType) -> None:
    try:
        httpx.get(f"{_ENGINE_URL}/version", timeout=1.0).raise_for_status()
    except (httpx.HTTPError, OSError):
        pytest.skip("VOICEVOX engine is not reachable")

    say = importlib.util.spec_from_file_location(
        "say_response", _SCRIPT_PATH.parents[1] / "scripts" / "say-response.py"
    )
    assert say is not None and say.loader is not None
    say_response = importlib.util.module_from_spec(say)
    say.loader.exec_module(say_response)

    setup_engine.ENGINE_BASE_URL = _ENGINE_URL
    setup_engine.sync_default_user_dict()

    misread = []
    with httpx.Client(base_url=_ENGINE_URL, timeout=30.0) as client:
        for text, reading in _INFLECTED.items():
            actual = _moras(client, say_response.clean(f"{text}を確認する。"))
            expected = _moras(client, f"{reading}を確認する。")
            if actual != expected:
                misread.append((text, actual, expected))
    assert not misread


_ALLCAPS_WORDS = {
    "WRITE_TRUNCATE": "write truncate",
    "SELECT": "select",
    "NULL": "null",
    "CREATE_IF_NEEDED": "create if needed",
    "MAX_TEXT_LENGTH": "max text length",
    "PASS": "パス",
    "FAIL": "fail",
}


def test_allcaps_words_read_as_words_and_acronyms_stay_spelled(
    setup_engine: ModuleType,
) -> None:
    try:
        httpx.get(f"{_ENGINE_URL}/version", timeout=1.0).raise_for_status()
    except (httpx.HTTPError, OSError):
        pytest.skip("VOICEVOX engine is not reachable")

    say = importlib.util.spec_from_file_location(
        "say_response", _SCRIPT_PATH.parents[1] / "scripts" / "say-response.py"
    )
    assert say is not None and say.loader is not None
    say_response = importlib.util.module_from_spec(say)
    say.loader.exec_module(say_response)

    setup_engine.ENGINE_BASE_URL = _ENGINE_URL
    setup_engine.sync_default_user_dict()

    with httpx.Client(base_url=_ENGINE_URL, timeout=30.0) as client:
        misread = []
        for text, spoken in _ALLCAPS_WORDS.items():
            actual = _moras(client, say_response.clean(f"{text}を確認する。"))
            expected = _moras(client, f"{spoken}を確認する。")
            if actual != expected:
                misread.append((text, actual, expected))
        assert not misread

        # Acronyms are untouched by clean(), so the engine spells them as on main.
        for acronym in ("API", "AWS", "URL", "SQL", "TTS", "HTTP", "HTTPS", "UUID",
                        "ID", "CI", "PR", "MR", "SSH", "GCP", "DB"):
            assert say_response.clean(f"{acronym}を確認する。") == f"{acronym}を確認する。"


_TRANSCRIPT_ACRONYMS = ("OIDC", "WIF", "WAF", "CNAME", "HMAC", "NEC", "CICD")


def test_transcript_acronyms_keep_the_main_reading(setup_engine: ModuleType) -> None:
    try:
        httpx.get(f"{_ENGINE_URL}/version", timeout=1.0).raise_for_status()
    except (httpx.HTTPError, OSError):
        pytest.skip("VOICEVOX engine is not reachable")
    if not Path("/usr/share/dict/words").exists():
        pytest.skip("system word list not available")

    say = importlib.util.spec_from_file_location(
        "say_response", _SCRIPT_PATH.parents[1] / "scripts" / "say-response.py"
    )
    assert say is not None and say.loader is not None
    say_response = importlib.util.module_from_spec(say)
    say.loader.exec_module(say_response)

    # Unchanged by clean(), so the engine spells them exactly as on main.
    for token in (*_TRANSCRIPT_ACRONYMS, "SYNCED", "DATETIME"):
        assert say_response.clean(f"{token}を確認する。") == f"{token}を確認する。"
