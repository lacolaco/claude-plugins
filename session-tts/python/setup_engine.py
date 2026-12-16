"""Bootstrap the local TTS engine (VOICEVOX Engine).

Idempotent: every step checks state first and skips if already done.
Designed to run on every SessionStart so the engine is always available;
typical re-runs do nothing but a port probe.

The VOICEVOX Engine archive bundles its voice models (`model/*.vvm`), so
there is no separate model install step.
"""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

# --- configuration ---------------------------------------------------------

ENGINE_VERSION = "0.26.2"
ENGINE_ASSET = (
    f"https://github.com/VOICEVOX/voicevox_engine/releases/download/"
    f"{ENGINE_VERSION}/voicevox_engine-macos-arm64-{ENGINE_VERSION}.7z.001"
)
# Top-level directory inside the release archive.
ENGINE_ARCHIVE_ROOT = "macos-arm64"
# Plugin-specific port: the VOICEVOX desktop app uses 50021, so the plugin
# runs its own engine on a different port to avoid colliding with it.
DEFAULT_ENGINE_URL = "http://127.0.0.1:50121"
ENGINE_BASE_URL = os.environ.get("SESSION_TTS_ENGINE_URL", DEFAULT_ENGINE_URL)
_url = urlsplit(ENGINE_BASE_URL)
ENGINE_HOST = _url.hostname or "127.0.0.1"
ENGINE_PORT = _url.port or 50121
ENGINE_CPU_THREADS = 4

DATA_DIR = Path.home() / ".claude" / "session-tts"
ENGINE_DIR = DATA_DIR / "voicevox-engine"
ENGINE_BIN = ENGINE_DIR / "run"
ENGINE_PID = DATA_DIR / "voicevox-engine.pid"
ENGINE_LOG = DATA_DIR / "engine.log"
SETUP_LOCK = DATA_DIR / "setup.lock"

# Install left behind by session-tts <= 0.13 (AivisSpeech Engine). Both
# paths are fixed constants derived from the home directory, never from
# a variable that could be empty.
LEGACY_ENGINE_DIR = DATA_DIR / "engine"
LEGACY_ENGINE_PID = DATA_DIR / "engine.pid"
LEGACY_USER_DICT = (
    Path.home() / "Library" / "Application Support" / "AivisSpeech-Engine" / "user_dict.json"
)
# Match VOICEVOX's conversion of printable ASCII except space.
_DICT_SURFACE_WIDTH = str.maketrans({char: char + 0xFEE0 for char in range(0x21, 0x7F)})

# English words VOICEVOX misreads in developer replies (spelled out letter
# by letter, or read with the wrong sounds). Each entry is
# (surface, katakana reading); the accent is flat. Matching is
# case-sensitive per entry, so a word that appears both ways is listed in
# both cases. Words VOICEVOX already reads correctly are deliberately
# absent.
DEFAULT_READINGS: tuple[tuple[str, str], ...] = (
    ("README", "リードミー"),
    ("readme", "リードミー"),
    ("CHANGELOG", "チェンジログ"),
    ("changelog", "チェンジログ"),
    ("TODO", "トゥードゥー"),
    ("todo", "トゥードゥー"),
    ("JSON", "ジェイソン"),
    ("json", "ジェイソン"),
    ("JSONL", "ジェイソンエル"),
    ("jsonl", "ジェイソンエル"),
    ("TOML", "トムル"),
    ("toml", "トムル"),
    ("yml", "ヤムル"),
    ("csv", "シーエスブイ"),
    ("src", "エスアールシー"),
    ("npm", "エヌピーエム"),
    ("pnpm", "ピーエヌピーエム"),
    ("npx", "エヌピーエックス"),
    ("nginx", "エンジンエックス"),
    ("md", "エムディー"),
    ("CLAUDE", "クロード"),
    ("claude", "クロード"),
    ("agent", "エージェント"),
    ("AGENTS", "エージェンツ"),
    ("subagent", "サブエージェント"),
    ("cli", "シーエルアイ"),
    ("Codex", "コーデックス"),
    ("codex", "コーデックス"),
    ("worktree", "ワークツリー"),
    ("cache", "キャッシュ"),
    ("apply", "アプライ"),
    ("rspec", "アールスペック"),
    ("feat", "フィーチャー"),
    ("chore", "チョア"),
    ("openapi", "オープンエーピーアイ"),
    ("PoC", "ピーオーシー"),
    ("dbt", "ディービーティー"),
    ("glab", "ジーラブ"),
    ("Datadog", "データドッグ"),
    ("Shopify", "ショッピファイ"),
    ("HTTP", "エイチティーティーピー"),
    ("S3", "エススリー"),
    ("ssh", "エスエスエイチ"),
    ("SSH", "エスエスエイチ"),
    ("e2e", "イーツーイー"),
    ("E2E", "イーツーイー"),
    ("OAuth", "オーオース"),
    ("zsh", "ゼットエスエイチ"),
    ("tmux", "ティーマックス"),
    ("sudo", "スードゥ"),
    ("wget", "ダブリューゲット"),
    ("ngrok", "エヌグロック"),
    ("Hono", "ホノ"),
    ("LGTM", "エルジーティーエム"),
    ("ASAP", "エイサップ"),
    ("asap", "エイサップ"),
)
# VOICEVOX matches a dictionary surface at the start of a longer English
# token and spells the unmatched rest letter by letter ("agents" would be
# エージェント + エス). Inflected forms that appear in replies are therefore
# registered explicitly: the plural of every alphabetic entry plus the
# verb forms below. Possessives are not registered: the engine never
# matches an apostrophe inside a surface, so "agent's" reads as the entry
# plus a spelled-out S, the same as on main. A reading here overrides the generated one.
INFLECTION_OVERRIDES: dict[str, str] = {
    "agents": "エージェンツ",
    "subagents": "サブエージェンツ",
    "cached": "キャッシュド",
    "caching": "キャッシング",
    "applied": "アプライド",
    "applies": "アプライズ",
    "applying": "アプライング",
    "HTTPS": "エイチティーティーピーエス",
}


def all_readings() -> tuple[tuple[str, str], ...]:
    """DEFAULT_READINGS plus their registered inflected forms."""
    readings = dict(DEFAULT_READINGS)
    for surface, reading in DEFAULT_READINGS:
        if not surface.isalpha():
            continue
        suffix = "イズ" if reading.endswith("ス") else "ズ"
        readings.setdefault(surface + "s", reading + suffix)
    readings.update(INFLECTION_OVERRIDES)
    return tuple(readings.items())


_DEFAULT_READINGS_NAMESPACE = uuid.UUID("4f0c1c52-6f0b-4a3e-9b1d-5e2f7c9a1d10")


def log(msg: str) -> None:
    print(f"[session-tts/setup] {msg}", flush=True)


# --- migration from AivisSpeech Engine -------------------------------------


def _is_legacy_engine(pid: int) -> bool:
    r = subprocess.run(
        ["ps", "-ww", "-o", "command=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    )
    return str(LEGACY_ENGINE_DIR) in r.stdout


def _wait_exit(pid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _is_legacy_engine(pid):
            return True
        time.sleep(0.2)
    return not _is_legacy_engine(pid)


def stop_legacy_engine() -> None:
    """Stop the AivisSpeech engine a previous plugin version started.

    Only the pid recorded in the legacy pid file is signalled, and only if
    that process is still running from the legacy engine directory, so a
    recycled pid never hits an unrelated process.
    """
    if not LEGACY_ENGINE_PID.exists():
        return
    raw = LEGACY_ENGINE_PID.read_text().strip()
    if raw.isdigit():
        pid = int(raw)
        if _is_legacy_engine(pid):
            log(f"stopping legacy AivisSpeech engine (pid={pid})...")
            # The engine was started with start_new_session=True, so it
            # leads its own process group.
            os.killpg(pid, signal.SIGTERM)
            if not _wait_exit(pid, 10.0):
                os.killpg(pid, signal.SIGKILL)
                _wait_exit(pid, 5.0)
    LEGACY_ENGINE_PID.unlink()


def remove_legacy_engine_dir() -> None:
    if LEGACY_ENGINE_DIR.is_dir():
        log(f"removing legacy AivisSpeech engine at {LEGACY_ENGINE_DIR}")
        shutil.rmtree(LEGACY_ENGINE_DIR)


def migrate_legacy_engine() -> None:
    stop_legacy_engine()
    remove_legacy_engine_dir()


def import_legacy_user_dict() -> None:
    imported = DATA_DIR / "aivisspeech-user-dict-imported"
    if imported.exists() or not LEGACY_USER_DICT.is_file():
        return

    words = json.loads(LEGACY_USER_DICT.read_text(encoding="utf-8"))
    if words:
        current = httpx.get(f"{ENGINE_BASE_URL}/user_dict")
        current.raise_for_status()
        existing = current.json()
        surfaces = {word["surface"].translate(_DICT_SURFACE_WIDTH) for word in existing.values()}
        words = {
            word_id: word
            for word_id, word in words.items()
            if word_id not in existing and word["surface"].translate(_DICT_SURFACE_WIDTH) not in surfaces
        }

    for word in words.values():
        word.pop("word_type", None)
        # VOICEVOX accepts a single pronunciation and accent per entry.
        for field in ("stem", "yomi", "pronunciation"):
            if isinstance(word[field], list):
                word[field] = "".join(word[field])
        if isinstance(word["accent_type"], list):
            word["accent_type"] = word["accent_type"][0]
        if isinstance(word.get("mora_count"), list):
            word["mora_count"] = sum(word["mora_count"]) or None
        # AivisSpeech has additional proper-noun subtypes that VOICEVOX
        # rejects. Use VOICEVOX's general proper noun for those entries.
        if word.get("context_id", 1348) not in {1348, 1345, 642, 20, 1358}:
            word.update(
                context_id=1348,
                part_of_speech="名詞",
                part_of_speech_detail_1="固有名詞",
                part_of_speech_detail_2="一般",
                part_of_speech_detail_3="*",
                accent_associative_rule="*",
            )

    if words:
        response = httpx.post(
            f"{ENGINE_BASE_URL}/import_user_dict",
            params={"override": "false"},
            json=words,
            timeout=30.0,
        )
        response.raise_for_status()
        log(f"imported {len(words)} legacy AivisSpeech dictionary entries")
    imported.touch()


def sync_default_user_dict() -> None:
    """Register DEFAULT_READINGS in the engine's user dictionary.

    Entries get deterministic UUIDs, so a later plugin version that
    changes a reading updates the entry in place. A surface the user
    already registered under another UUID is left untouched.
    """
    current = httpx.get(f"{ENGINE_BASE_URL}/user_dict")
    current.raise_for_status()
    existing = current.json()
    foreign = {
        word["surface"]
        for word_id, word in existing.items()
        if word_id not in _default_reading_ids()
    }
    words = {}
    for surface, reading in all_readings():
        word_id = _default_reading_id(surface)
        if surface.translate(_DICT_SURFACE_WIDTH) in foreign:
            continue
        old = existing.get(word_id)
        if old and old["pronunciation"] == reading:
            continue
        words[word_id] = {
            "surface": surface,
            "priority": 9,
            "context_id": 1348,
            "part_of_speech": "名詞",
            "part_of_speech_detail_1": "固有名詞",
            "part_of_speech_detail_2": "一般",
            "part_of_speech_detail_3": "*",
            "inflectional_type": "*",
            "inflectional_form": "*",
            "stem": surface,
            "yomi": reading,
            "pronunciation": reading,
            "accent_type": 0,
            "mora_count": None,
            "accent_associative_rule": "*",
        }
    if not words:
        return
    response = httpx.post(
        f"{ENGINE_BASE_URL}/import_user_dict",
        params={"override": "true"},
        json=words,
        timeout=30.0,
    )
    response.raise_for_status()
    log(f"registered {len(words)} default readings")


def _default_reading_id(surface: str) -> str:
    return str(uuid.uuid5(_DEFAULT_READINGS_NAMESPACE, surface))


def _default_reading_ids() -> set[str]:
    return {_default_reading_id(surface) for surface, _ in all_readings()}


# --- engine binary ---------------------------------------------------------


def ensure_engine_binary() -> None:
    if ENGINE_BIN.exists() and os.access(ENGINE_BIN, os.X_OK):
        return
    log(f"downloading VOICEVOX Engine v{ENGINE_VERSION} (~1.8 GB)...")
    # Extract next to the final location so the move is a same-volume rename.
    with tempfile.TemporaryDirectory(dir=DATA_DIR) as tmp:
        archive = Path(tmp) / "engine.7z"
        with httpx.stream("GET", ENGINE_ASSET, follow_redirects=True, timeout=300.0) as r:
            r.raise_for_status()
            with archive.open("wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
        log("extracting engine archive...")
        # Lazy import — py7zr pulls a few transitive deps we'd rather not
        # load when the binary is already in place.
        import py7zr  # type: ignore

        extract_dir = Path(tmp) / "extract"
        with py7zr.SevenZipFile(archive, "r") as z:
            z.extractall(path=extract_dir)
        extracted_root = extract_dir / ENGINE_ARCHIVE_ROOT
        if not (extracted_root / "run").exists():
            raise RuntimeError(f"engine archive layout unexpected: no {ENGINE_ARCHIVE_ROOT}/run")
        if ENGINE_DIR.exists():
            shutil.rmtree(ENGINE_DIR)
        shutil.move(str(extracted_root), str(ENGINE_DIR))
    ENGINE_BIN.chmod(0o755)
    log(f"engine installed at {ENGINE_BIN}")


# --- engine process --------------------------------------------------------


def is_engine_alive(timeout: float = 1.0) -> bool:
    try:
        r = httpx.get(f"{ENGINE_BASE_URL}/version", timeout=timeout)
        return r.status_code == 200
    except (httpx.HTTPError, OSError):
        return False


def ensure_engine_running(boot_timeout: float = 60.0) -> None:
    if is_engine_alive():
        return
    log("starting TTS engine...")
    log_fh = ENGINE_LOG.open("ab")
    cmd = [
        str(ENGINE_BIN),
        "--host",
        ENGINE_HOST,
        "--port",
        str(ENGINE_PORT),
        "--cpu_num_threads",
        str(ENGINE_CPU_THREADS),
    ]
    # Boost the engine's scheduling priority on macOS so CPU pressure from
    # other busy processes doesn't perturb its inference threads. taskpolicy
    # ships with macOS and doesn't need sudo. -t 0 / -l 0 set the highest
    # throughput / latency tiers for the process.
    taskpolicy = shutil.which("taskpolicy")
    if taskpolicy:
        cmd = [taskpolicy, "-t", "0", "-l", "0", *cmd]
    # Detach from this process so the engine outlives the SessionStart hook.
    # `cwd` is the engine dir so the engine resolves its bundled files.
    proc = subprocess.Popen(
        cmd,
        cwd=ENGINE_DIR,
        stdout=log_fh,
        stderr=log_fh,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    ENGINE_PID.write_text(str(proc.pid))
    deadline = time.monotonic() + boot_timeout
    while time.monotonic() < deadline:
        if is_engine_alive(timeout=0.5):
            log(f"engine ready (pid={proc.pid})")
            return
        if proc.poll() is not None:
            raise RuntimeError(
                f"engine exited early (code={proc.returncode}); see {ENGINE_LOG}"
            )
        time.sleep(0.5)
    # Boot timed out — leave the process running, the next SessionStart will
    # probe /version again. Bail loudly so the hook log shows the issue.
    raise TimeoutError(
        f"engine did not respond within {boot_timeout}s; check {ENGINE_LOG}"
    )


# --- entrypoint ------------------------------------------------------------


def main() -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        # Concurrent SessionStarts each run this script; serialize them so
        # only one downloads / migrates / spawns, and the rest find the
        # engine ready once they get the lock.
        with SETUP_LOCK.open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            migrate_legacy_engine()
            ensure_engine_binary()
            ensure_engine_running()
            import_legacy_user_dict()
            sync_default_user_dict()
    except Exception as e:
        log(f"setup failed: {e!r}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
