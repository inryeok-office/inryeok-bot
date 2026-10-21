from app.admin.auth import AdminAuthAdapter
from app.codex.schemas import Category, Finding, FindingScope, Severity
from app.config import Settings
from app.github.schemas import is_review_command, parse_review_command
from app.logging import redact
from app.review.deduplicator import fingerprint
from app.review.publisher import build_review_payload


def _finding(
    *, title: str = "nullable value check", body: str = "The value may be absent."
) -> Finding:
    return Finding(
        path="src/orders.py",
        line=12,
        category=Category.NULL_SAFETY,
        severity=Severity.HIGH,
        confidence=0.99,
        title=title,
        body=body,
    )


def test_command_parser() -> None:
    assert is_review_command("  /ReViEw  ")
    assert not is_review_command("please /review now")


def test_command_parser_ignores_markdown_code_and_quotes() -> None:
    assert not is_review_command("```\n/review\n```")
    assert not is_review_command("> /review")
    assert not is_review_command("`/review`")
    assert is_review_command("```\n/review\n```\n\n/review")
    assert not is_review_command("/review full")


def test_extended_commands_are_normalized_without_reinterpreting_explain_text() -> None:
    assert parse_review_command(" /REVIEW summary\r\n") == "summary"
    assert parse_review_command("/review help") == "help"
    assert parse_review_command("/review resolve") == "resolve"
    assert parse_review_command("/review explain 이 정책은 의도된 것인가요?") == "explain"


def test_review_payload_renders_korean_markdown_summary() -> None:
    payload = build_review_payload([_finding()], 3, "a" * 40)

    assert payload["body"].startswith("## \ub9ac\ubdf0 \uacb0\uacfc")
    assert "\uc778\ub77c\uc778 \uad00\ucc30 1\uac1c" in payload["body"]
    assert "| \uc2ec\uac01\ub3c4 | \uac1c\uc218 |" in payload["body"]
    assert "| \uce58\uba85\uc801 | 0 |" in payload["body"]
    assert "| \ub192\uc74c | 1 |" in payload["body"]
    assert "| \uc911\uac04 | 0 |" in payload["body"]
    assert "### \uc8fc\uc694 \uad00\ucc30" in payload["body"]
    assert "**\ud544\uc218 \uc218\uc815 \u00b7 HIGH**" in payload["body"]
    assert payload["body"].endswith("<!-- inryeok-review:v1 -->")


def test_inline_review_keeps_valid_markdown_without_forcing_sections() -> None:
    finding = _finding(
        title="findById result check",
        body="`findById()` may return `null`.\n\n**\uc601\ud5a5**\n\nA 500 response can occur.",
    )
    inline = build_review_payload([finding], 1, "b" * 40)["comments"][0]["body"]

    assert inline.startswith(
        "**🔴 \ud544\uc218 \uc218\uc815 \u00b7 HIGH**\n\n### findById result check"
    )
    assert "`findById()`" in inline
    assert "**\uc601\ud5a5**" in inline
    assert "```" not in inline


def test_english_system_text_has_no_korean_labels() -> None:
    payload = build_review_payload([_finding()], 1, "c" * 40, language="en")
    assert "| Severity | Count |" in payload["body"]
    assert "Must fix 1" in payload["body"]
    assert "\uc2ec\uac01\ub3c4" not in payload["body"]
    assert "\ud544\uc218 \uc218\uc815" not in payload["comments"][0]["body"]


def test_file_and_pr_findings_are_summary_only() -> None:
    file_finding = _finding().model_copy(
        update={
            "scope": FindingScope.FILE,
            "line": None,
            "condition": "the guard is removed",
            "impact": "unauthorized access is possible",
            "evidence": "handler is called without authorization",
            "suggested_fix": "restore the authorization check",
        }
    )
    pr_finding = _finding().model_copy(
        update={
            "scope": FindingScope.PR,
            "path": None,
            "line": None,
            "condition": "caller and callee disagree",
            "impact": "the API fails at runtime",
            "evidence": "caller expects a removed response field",
        }
    )
    payload = build_review_payload([file_finding, pr_finding], 2, "a" * 40)
    assert payload["comments"] == []
    assert "파일·PR 단위 검토" in payload["body"]
    assert "unauthorized access is possible" in payload["body"]
    assert "PR 전체" in payload["body"]


def test_no_findings_review_uses_korean_completion_message() -> None:
    payload = build_review_payload([], 3, "a" * 40)

    assert payload["comments"] == []
    expected = "".join(
        (
            "\ubcc0\uacbd\uc0ac\ud56d\uacfc \uad00\ub828 ",
            "\ucf54\ub4dc \uacbd\ub85c\ub97c \ud655\uc778\ud588\uc73c\uba70, ",
            "\ud604\uc7ac \uc218\uc815\uc774 \ud544\uc694\ud55c \ubb38\uc81c\ub294 ",
            "\ubc1c\uacac\ud558\uc9c0 \ubabb\ud588\uc2b5\ub2c8\ub2e4.",
        )
    )
    assert expected in payload["body"]
    assert "\uc778\ub77c\uc778" not in payload["body"]


def test_rerun_comparison_is_language_specific_and_non_resolving() -> None:
    comparison = {"new": 1, "still": 2, "not_detected": 3}
    finding = _finding()
    korean = build_review_payload([finding], 2, "a" * 40, True, "ko", "marker", comparison)["body"]
    english = build_review_payload([finding], 2, "a" * 40, True, "en", "marker", comparison)["body"]
    assert "### \uc7ac\ub9ac\ubdf0 \ube44\uad50" in korean
    assert "\uc0c8\ub85c\uc6b4 Finding | 1" in korean
    assert "\ud574\uacb0\uc744 \ud655\uc815" in korean
    assert "### Rerun comparison" in english
    assert "Not detected in this review | 3" in english
    assert "does not confirm" in english


def test_publisher_escapes_heading_control_characters_and_keeps_marker() -> None:
    payload = build_review_payload([_finding(title="heading #1")], 1, "a" * 40)

    assert "### heading \\#1" in payload["comments"][0]["body"]
    assert payload["body"].endswith("<!-- inryeok-review:v1 -->")


def test_markdown_presentation_does_not_change_fingerprint() -> None:
    finding = _finding(body="Root cause and impact.")
    before = fingerprint(finding)
    build_review_payload([finding], 1, "a" * 40)

    assert fingerprint(finding) == before


def test_secret_redaction() -> None:
    assert "hunter2" not in redact("Authorization: Bearer hunter2")
    assert "abc" not in redact("token=abc")
    assert "pw" not in redact("postgresql://reviewbot:pw@db/reviewbot")
    assert "client-value" not in redact("client_secret=client-value")
    assert "url-value" not in redact("https://example.test/callback?token=url-value")


def test_production_bypass_never_enabled() -> None:
    settings = Settings(
        environment="production",
        public_base_url="https://review.example.test",
        admin_session_secret="x" * 32,
        github_bot_login="test-bot[bot]",
        allowed_github_accounts="inryeok-office",
        admin_local_bypass=True,
    )
    assert settings.admin_bypass_enabled is False
    assert not AdminAuthAdapter(settings).verify_session(None)
