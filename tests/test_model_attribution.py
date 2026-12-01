"""Public footer uses completed execution snapshots, never live policy."""

from datetime import UTC, datetime

from app.codex.schemas import Category, Finding, Severity
from app.jobs.models import ReviewJob, ReviewPass
from app.review.attribution import UNKNOWN_ATTRIBUTION, attribution_for
from app.review.publisher import build_review_payload


def _pass(model: str | None, effort: str, *, state: str = "SUCCEEDED") -> ReviewPass:
    return ReviewPass(
        job_id=1,
        pass_type="GENERAL",
        execution_id="test-execution",
        fingerprint="a" * 64,
        model=model,
        effort=effort,
        state=state,
        started_at=datetime.now(UTC),
        timeout_seconds=30,
    )


def test_verified_execution_footer_precedes_unchanged_marker_for_both_languages() -> None:
    job = ReviewJob(
        model="gpt-6.2-sol",
        reasoning_effort="medium",
        model_source="GLOBAL_DEFAULT",
        model_verification_id="mv-verified",
    )
    footer = attribution_for(job, [_pass("gpt-6.2-sol", "medium")])
    assert footer == "*Reviewed with GPT-6.2 Sol · Medium*"
    for language in ("ko", "en"):
        body = build_review_payload(
            [], 1, "a" * 40, language=language, marker="stable", attribution_line=footer
        )["body"]
        assert body.endswith(
            "\n\n---\n\n*Reviewed with GPT-6.2 Sol · Medium*\n\n<!-- inryeok-review:stable -->"
        )


def test_inline_comment_is_unchanged_by_summary_attribution() -> None:
    finding = Finding(
        path="app.py",
        line=3,
        category=Category.NULL_SAFETY,
        severity=Severity.HIGH,
        confidence=0.95,
        title="Missing guard",
        body="The value can be None.",
    )
    old_inline = build_review_payload([finding], 1, "b" * 40)["comments"]
    new = build_review_payload(
        [finding], 1, "b" * 40, attribution_line="*Reviewed with GPT-6.2 Astra · High*"
    )
    assert new["comments"] == old_inline
    assert "*Reviewed with GPT-6.2 Astra · High*" in new["body"]


def test_cli_default_unknown_and_unverified_selection_are_honest() -> None:
    job = ReviewJob(model=None, model_source="CLI_DEFAULT")
    assert attribution_for(job, [_pass(None, "medium")]) == (
        "*Review model: Codex CLI default · Medium*"
    )
    assert attribution_for(job, []) == UNKNOWN_ATTRIBUTION
    assert attribution_for(job, [_pass("gpt-6.2-sol", "medium", state="FAILED")]) == (
        UNKNOWN_ATTRIBUTION
    )
    unverified = ReviewJob(model="gpt-6.2-sol", model_source="GLOBAL_DEFAULT")
    assert attribution_for(unverified, [_pass("gpt-6.2-sol", "medium")]) == (
        "*Review configuration: GPT-6.2 Sol · Medium*"
    )
    inconsistent = ReviewJob(
        model="gpt-6.2-sol",
        reasoning_effort="medium",
        model_source="GLOBAL_DEFAULT",
        model_verification_id="mv-medium",
    )
    assert attribution_for(inconsistent, [_pass("gpt-6.2-sol", "high")]) == (
        "*Review configuration: GPT-6.2 Sol · High*"
    )
    assert attribution_for(unverified, [_pass("bad\nmodel", "medium")]) == UNKNOWN_ATTRIBUTION


def test_multiple_successful_passes_show_each_configuration_once() -> None:
    job = ReviewJob(
        model="gpt-6.2-sol",
        model_source="GLOBAL_DEFAULT",
        model_verification_id="mv-verified",
    )
    passes = [
        _pass("gpt-6.2-sol", "medium"),
        _pass("gpt-6-luna", "low"),
        _pass("gpt-6.2-sol", "medium"),
        _pass("gpt-6.2-astra", "high", state="FAILED"),
    ]
    assert attribution_for(job, passes) == (
        "*Review configurations: GPT-6.2 Sol · Medium; GPT-6 Luna · Low*"
    )
