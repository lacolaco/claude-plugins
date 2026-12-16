"""Tests for `clean()`: paragraph/list-aware Markdown-to-prose conversion."""
from __future__ import annotations

import os

import pytest

# A fixed stand-in for the system word list, so the cases below do not depend
# on the machine (CI runners have no /usr/share/dict/words).
_FAKE_WORDS = frozenset(
    "write truncate select null create need max text length pass fail skip error "
    "warning running build ready success pending done warn sync key count region bucket bypass".split()
)


@pytest.fixture(autouse=True)
def _fixed_word_list(say_response, monkeypatch):
    monkeypatch.setattr(say_response, "_english_words", lambda: _FAKE_WORDS)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("`setup.sh` と `scripts/regen-home`。", "setup sh と scripts/regen-home。"),
        ("v0.15.1 / 127.0.0.1", "v0てん15てん1 / 127てん0てん0てん1"),
        ("build-42 4/5 abc.2", "build-42 4/5 abc 2"),
        ("PASS FAIL FAILED PASSED SKIP SKIPPED ERROR", "pass fail failed passed skip skipped error"),
        ("WARNING RUNNING BUILD READY SUCCESS PENDING", "warning running build ready success pending"),
        ("TODO DONE WARN", "TODO done warn"),
        ("SQL DNS CSS CI PR MR API LGTM HTML AWS JSON HTTP SSH URL",
         "SQL DNS CSS CI PR MR API LGTM HTML AWS JSON HTTP SSH URL"),
        ("API AWS URL SQL TTS HTTP HTTPS UUID ID CI PR MR SSH GCP DB",
         "API AWS URL SQL TTS HTTP HTTPS UUID ID CI PR MR SSH GCP DB"),
        ("WRITE_TRUNCATE SELECT NULL CREATE_IF_NEEDED MAX_TEXT_LENGTH",
         "write truncate select null create IF needed MAX text length"),
        ("API_KEY AWS_REGION UUID_V4 S3_BUCKET", "API KEY AWS region UUID V4 S3 bucket"),
        ("README PASS FAIL ULID SAML", "README pass fail ULID SAML"),
        ("Claude's agents cached SELECTed", "Claude's agents cached SELECTed"),
        ("PASSです。BYPASS PASS_COUNT Pass", "passです。bypass pass count Pass"),
        ("１.２.３ 1.２.3", "１てん２てん３ 1てん２てん3"),
        ("版.1.2", "版 1てん2"),
        ("設定完了.PASSです。", "設定完了 passです。"),
        ("file.txt v1.2 file_1.txt", "file txt v1てん2 file_1 txt"),
        ("Done.次へ. 次へ.! 完了.", "Done 次へ. 次へ ! 完了."),
    ],
)
def test_normalizes_tokens_for_voicevox(say_response, text, expected):
    assert say_response.clean(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("設定完了.next step.", "設定完了 next step."),
        ("設定完了.Next step.", "設定完了 Next step."),
        ("確認完了.OKです。", "確認完了 OKです。"),
        ("和文.txt", "和文 txt"),
        ("和文.txtと", "和文 txtと"),
        ("設定.mdと", "設定 mdと"),
        ("WARN.log", "warn log"),
    ],
)
def test_non_decimal_periods_match_original_cleanup(say_response, text, expected):
    assert say_response.clean(text) == expected


@pytest.mark.parametrize("text", ["上/下から選べます。", "yes/no", "re-enterしてください。"])
def test_hyphens_and_slashes_match_original_cleanup(say_response, text):
    assert say_response.clean(text) == text


class TestParagraphHandling:
    def test_single_paragraph_passes_through(self, say_response):
        assert say_response.clean("今日は良い天気") == "今日は良い天気"

    def test_multi_line_paragraph_joined_with_space(self, say_response):
        # Two adjacent non-list lines stay as one prose paragraph; no 。
        # is inserted between them.
        result = say_response.clean("今日は良い天気\n散歩に行こう")
        assert result == "今日は良い天気 散歩に行こう"

    def test_blank_line_separates_paragraphs(self, say_response):
        result = say_response.clean("段落1\n\n段落2")
        assert result == "段落1\n\n段落2"


class TestListItems:
    def test_list_items_get_terminal_punctuation(self, say_response):
        result = say_response.clean("- A\n- B")
        assert result == "A。 B。"

    def test_list_item_with_existing_terminator_left_alone(self, say_response):
        result = say_response.clean("- Done.\n- 終了")
        # First item keeps its `.`, second gets `。`.
        assert "Done." in result
        assert result.endswith("終了。")

    def test_numbered_list(self, say_response):
        result = say_response.clean("1. first\n2. second")
        assert result == "first。 second。"


class TestIntroListBoundary:
    def test_non_list_intro_gets_clause_break_before_list(self, say_response):
        result = say_response.clean("変更内容\n  - A\n  - B")
        assert result == "変更内容。 A。 B。"

    def test_intro_already_terminated_no_double_punct(self, say_response):
        result = say_response.clean("変更内容。\n  - A")
        # No double 。
        assert "。。" not in result
        assert result.startswith("変更内容。")

    def test_intro_with_url_keeps_clause_break(self, say_response):
        # After URL stripping, the clause break inserted before the list
        # must still be present and adjacent to the preceding token.
        result = say_response.clean(
            "MR 108 (draft) https://example.com/foo\n  - first item"
        )
        assert "(draft)。" in result
        assert "(draft) 。" not in result  # no stray space


class TestHeadingFolding:
    def test_heading_folded_into_next_paragraph(self, say_response):
        result = say_response.clean("## 検証\n\n本文")
        # Heading + 。 prepended to next paragraph.
        assert result == "検証。本文"

    def test_lone_heading_emitted_as_fallback(self, say_response):
        result = say_response.clean("## 検証")
        assert result == "検証。"


class TestStrippedContent:
    def test_fenced_code_block_stripped(self, say_response):
        result = say_response.clean("text\n```\ncode\n```\nafter")
        assert "code" not in result

    def test_table_lines_stripped(self, say_response):
        result = say_response.clean(
            "本文1\n| col1 | col2 |\n|------|------|\n| a | b |\n本文2"
        )
        assert "col1" not in result and "col2" not in result
        assert "本文1" in result and "本文2" in result

    def test_blockquote_stripped(self, say_response):
        result = say_response.clean("> quoted line\nactual text")
        assert "quoted" not in result
        assert "actual text" in result

    def test_shell_prompt_stripped(self, say_response):
        result = say_response.clean("$ command output\nresult")
        assert "command output" not in result
        assert "result" in result


# Tokens from real transcripts. They run against the real word list, which
# CI runners lack, so they are skipped there.
_REAL_LIST = os.path.exists("/usr/share/dict/words")


@pytest.mark.skipif(not _REAL_LIST, reason="system word list not available")
@pytest.mark.parametrize(
    "acronym",
    ["OIDC", "WIF", "WAF", "CNAME", "HMAC", "NEC", "CICD", "SYNCED", "DATETIME",
     "API", "AWS", "URL", "SQL", "TTS", "HTTP", "HTTPS", "UUID", "ID", "CI", "PR",
     "MR", "SSH", "GCP", "DB", "JSON", "README", "GIF", "IDE", "DAG", "CORS",
     "ALB", "URI", "GNU", "RAB", "LED", "AES", "SOW", "GAR", "PST", "ADD", "ETA",
     "DIRS", "APIS", "ACLS", "SLAS", "SPAS", "ARNS", "ALBS", "VARS"],
)
def test_acronyms_stay_spelled_with_real_word_list(say_response, monkeypatch, acronym):
    monkeypatch.undo()
    say_response._english_words.cache_clear()
    assert say_response.clean(f"{acronym} を確認") == f"{acronym} を確認"


@pytest.mark.skipif(not _REAL_LIST, reason="system word list not available")
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("WRITE_TRUNCATE SELECT NULL", "write truncate select null"),
        ("CREATE_IF_NEEDED MAX_TEXT_LENGTH", "create IF needed MAX text length"),
        ("PASS FAIL FAILED SKIPPED RUNNING", "pass fail failed skipped running"),
        ("TRUNCATING SYNC", "truncating sync"),
    ],
)
def test_words_are_lowercased_with_real_word_list(say_response, monkeypatch, text, expected):
    monkeypatch.undo()
    say_response._english_words.cache_clear()
    assert say_response.clean(text) == expected
