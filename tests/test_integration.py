from pathlib import Path

import pytest
from sqlalchemy import BigInteger, select
from sqlalchemy.exc import DataError

from app.codex.runner import FakeRunner
from app.codex.schemas import (
    Category,
    ChangedAnchorKind,
    ChangedFileAnchor,
    ChangeRelation,
    Finding,
    FindingScope,
    ReviewOutput,
    Severity,
)
from app.config import Settings
from app.github.client import GitHubAPIError
from app.jobs.models import (
    CodexModelCatalog,
    FindingRecord,
    GlobalReviewSettings,
    JobStatus,
    RepositorySettings,
    ReviewFindingDiagnostic,
    ReviewJob,
    ReviewRun,
    TriggerType,
)
from app.review.diff import ChangedFile
from app.review.service import JobSnapshotPersistenceError, ReviewService, ReviewSkipped


class Tokens:
    async def get(self, installation_id: int) -> str:
        return "token"


class FakeGitHub:
    def __init__(self) -> None:
        self.settings = Settings(
            environment="test", work_root=Path("work-test"), allowed_github_accounts="acme"
        )
        self.tokens = Tokens()
        self.payload = None
        self.reviews: list[dict[str, object]] = []
        self.current_head = "b" * 40

    async def get_pull_request(self, *args: object) -> dict[str, object]:
        return {
            "state": "open",
            "draft": False,
            "merged": False,
            "head": {"sha": self.current_head},
        }

    async def list_reviews(self, *args: object) -> list[dict[str, object]]:
        return self.reviews

    async def create_review(self, *args: object) -> dict[str, int]:
        self.payload = args[-1]
        return {"id": 5_107_673_581}


class FakeCheckout:
    diff_arguments: tuple[object, ...] = ()
    diff_text = "diff --git a/app.py b/app.py\n@@ -1 +1 @@\n-old\n+new"
    root = Path(".")

    def __init__(self, *_: object) -> None:
        self.path = type(self).root

    async def __aenter__(self) -> Path:
        return self.path

    async def fetch_and_diff(self, *args: object) -> dict[str, ChangedFile]:
        type(self).diff_arguments = args
        return {"app.py": ChangedFile("app.py", frozenset({2}))}

    async def __aexit__(self, *_: object) -> None:
        pass

    async def incremental_diff(self, previous: str, head: str) -> str:
        return self.diff_text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trigger", "action"),
    [
        (TriggerType.AUTO, "opened"),
        (TriggerType.COMMAND, "command"),
        (TriggerType.RETRY, "command"),
    ],
)
async def test_footer_uses_execution_snapshot_after_global_model_changes(
    app_client, monkeypatch, trigger: TriggerType, action: str
) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)

    class ChangingGlobalRunner(FakeRunner):
        async def run(self, *args: object, **kwargs: object) -> ReviewOutput:
            assert args[2] == "gpt-6.2-sol"
            async with factory() as update_session:
                policy = await update_session.get(GlobalReviewSettings, 1)
                assert policy is not None
                policy.model = "gpt-5.6-sol"
                await update_session.commit()
            return await super().run(*args, **kwargs)

    async with factory() as session:
        session.add_all(
            [
                GlobalReviewSettings(id=1, model="gpt-6.2-sol", reasoning_effort="medium"),
                CodexModelCatalog(
                    model_id="gpt-6.2-sol",
                    display_name="GPT-6.2 Sol",
                    description_ko="verified fixture",
                    enabled=True,
                    availability_status="VERIFIED",
                    source="OPERATOR",
                    supported_efforts=["medium"],
                    default_effort="medium",
                    verification_id="mv-verified",
                ),
                RepositorySettings(
                    installation_id=1, repository_owner="acme", repository_name="repo"
                ),
            ]
        )
        job = ReviewJob(
            delivery_id=f"attribution-{trigger.value}",
            installation_id=1,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=70,
            base_sha="a" * 40,
            head_sha="b" * 40,
            trigger_type=trigger,
            trigger_action=action,
            model="gpt-6.2-sol",
            reasoning_effort="medium",
            model_source="GLOBAL_DEFAULT",
            reasoning_source="GLOBAL_DEFAULT",
            model_verification_id="mv-verified",
        )
        session.add(job)
        await session.commit()
        github = FakeGitHub()
        await ReviewService(
            session, github, ChangingGlobalRunner(ReviewOutput(summary="ok", findings=[]))
        ).execute(job)
        assert "*Reviewed with GPT-6.2 Sol · Medium*" in github.payload["body"]
        assert "GPT-5.6 Sol" not in github.payload["body"]
        assert job.model == "gpt-6.2-sol"


@pytest.mark.asyncio
async def test_auto_head_change_after_execution_blocks_publication(app_client, monkeypatch) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)

    class ChangingHeadGitHub(FakeGitHub):
        checks = 0

        async def get_pull_request(self, *args: object) -> dict[str, object]:
            self.checks += 1
            sha = "b" * 40 if self.checks == 1 else "c" * 40
            return {"state": "open", "draft": False, "head": {"sha": sha}}

    async with factory() as session:
        session.add(
            RepositorySettings(installation_id=1, repository_owner="acme", repository_name="repo")
        )
        job = ReviewJob(
            delivery_id="head-changed-during-review",
            installation_id=1,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=7,
            base_sha="a" * 40,
            head_sha="b" * 40,
            trigger_type=TriggerType.AUTO,
        )
        session.add(job)
        await session.commit()
        github = ChangingHeadGitHub()
        with pytest.raises(ReviewSkipped) as caught:
            await ReviewService(
                session, github, FakeRunner(ReviewOutput(summary="ok", findings=[]))
            ).execute(job)
        assert caught.value.outcome_code == "STALE_HEAD"
        assert github.checks == 2
        assert github.payload is None


@pytest.mark.asyncio
async def test_new_head_duplicate_only_preserves_still_count_without_review(
    app_client, monkeypatch
):
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)

    class GitHub(FakeGitHub):
        async def get_pull_request(self, *args):
            return {
                "state": "open",
                "draft": False,
                "merged": False,
                "head": {"sha": "c" * 40},
                "base": {"sha": "a" * 40},
            }

    output = ReviewOutput(
        summary="same defect",
        findings=[
            Finding(
                path="app.py",
                line=2,
                category=Category.NULL_SAFETY,
                severity=Severity.HIGH,
                confidence=0.95,
                title="Crash",
                body="This dereferences None.",
            )
        ],
    )
    async with factory() as session:
        session.add_all(
            [
                GlobalReviewSettings(id=1, review_on_synchronize=True),
                RepositorySettings(
                    installation_id=1, repository_owner="acme", repository_name="repo"
                ),
            ]
        )
        values = dict(
            installation_id=1,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=7,
            base_sha="a" * 40,
            trigger_type=TriggerType.AUTO,
        )
        first = ReviewJob(delivery_id="first-head", head_sha="b" * 40, **values)
        session.add(first)
        await session.commit()
        await ReviewService(session, FakeGitHub(), FakeRunner(output)).execute(first)
        first.status = JobStatus.SUCCEEDED
        second = ReviewJob(
            delivery_id="next-head",
            head_sha="c" * 40,
            trigger_action="synchronize",
            **values,
        )
        session.add(second)
        await session.commit()
        github = GitHub()
        with pytest.raises(ReviewSkipped, match="explicit /review"):
            await ReviewService(session, github, FakeRunner(output)).execute(second)
        assert await session.scalar(select(ReviewRun).where(ReviewRun.job_id == second.id)) is None
        assert second.previous_reviewed_head is None
        assert github.payload is None


@pytest.fixture(autouse=True)
def isolated_checkout(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("new\n", encoding="utf-8")
    monkeypatch.setattr(FakeCheckout, "root", tmp_path)


def test_github_published_identifier_columns_are_bigint() -> None:
    assert isinstance(ReviewRun.__table__.c.github_review_id.type, BigInteger)
    assert isinstance(FindingRecord.__table__.c.github_comment_id.type, BigInteger)


@pytest.mark.asyncio
async def test_snapshot_flush_failure_stops_before_runner(app_client, monkeypatch) -> None:
    """A database persistence error must not be mistaken for executor uncertainty."""
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)

    class CountingRunner(FakeRunner):
        calls = 0

        async def run(self, *args: object, **kwargs: object) -> ReviewOutput:
            self.calls += 1
            return await super().run(*args, **kwargs)

    async with factory() as session:
        session.add_all(
            [
                GlobalReviewSettings(id=1),
                RepositorySettings(
                    installation_id=1, repository_owner="acme", repository_name="repo"
                ),
            ]
        )
        job = ReviewJob(
            delivery_id="snapshot-flush-failure",
            installation_id=1,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=7,
            base_sha="a" * 40,
            head_sha="b" * 40,
            trigger_type=TriggerType.AUTO,
            execution_id="e" * 32,
        )
        session.add(job)
        await session.commit()

        async def fail_flush() -> None:
            raise DataError("UPDATE review_jobs", {}, Exception("bounded"))

        monkeypatch.setattr(session, "flush", fail_flush)
        runner = CountingRunner(ReviewOutput(summary="unused", findings=[]))
        with pytest.raises(JobSnapshotPersistenceError):
            await ReviewService(session, FakeGitHub(), runner).execute(job, job.execution_id)
        assert runner.calls == 0


@pytest.mark.asyncio
async def test_fake_end_to_end_worker_pipeline(app_client, monkeypatch) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)
    output = ReviewOutput(
        summary="found a defect",
        findings=[
            Finding(
                path="app.py",
                line=2,
                category=Category.NULL_SAFETY,
                severity=Severity.HIGH,
                confidence=0.95,
                title="Crash",
                body="This dereferences None.",
            )
        ],
    )
    async with factory() as session:
        session.add(
            RepositorySettings(
                installation_id=1,
                repository_owner="acme",
                repository_name="repo",
            )
        )
        job = ReviewJob(
            delivery_id="integration",
            installation_id=1,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=7,
            base_sha="a" * 40,
            head_sha="b" * 40,
            trigger_type=TriggerType.AUTO,
        )
        session.add(job)
        await session.commit()
        github = FakeGitHub()
        github.current_head = job.head_sha
        await ReviewService(session, github, FakeRunner(output)).execute(job)  # type: ignore[arg-type]
        assert job.execution_id is not None
        assert len(job.execution_id) == 32
        run = await session.scalar(select(ReviewRun).where(ReviewRun.job_id == job.id))
        assert run and run.finding_count == 1 and run.github_review_id == 5_107_673_581
        assert run.raw_findings_count == 1
        assert run.changed_file_findings_count == 1
        assert run.changed_line_findings_count == 1
        assert run.published_findings_count == 1
        assert github.payload["comments"][0]["side"] == "RIGHT"
        assert "\uac80\ud1a0\ud588" in github.payload["body"]
        assert FakeCheckout.diff_arguments[:2] == ("a" * 40, "b" * 40)


@pytest.mark.asyncio
async def test_invalid_inline_location_falls_back_to_summary_review(
    app_client, monkeypatch
) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)

    class InlineRejectingGitHub(FakeGitHub):
        attempts = 0

        async def create_review(self, *args: object) -> dict[str, int]:
            self.attempts += 1
            self.payload = args[-1]
            if self.attempts == 1:
                raise GitHubAPIError(422, "GITHUB_API_ERROR")
            return {"id": 5_107_673_582}

    async with factory() as session:
        session.add(
            RepositorySettings(
                installation_id=1,
                repository_owner="acme",
                repository_name="repo",
            )
        )
        job = ReviewJob(
            delivery_id="inline-fallback",
            installation_id=1,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=8,
            base_sha="a" * 40,
            head_sha="b" * 40,
            trigger_type=TriggerType.AUTO,
        )
        session.add(job)
        await session.commit()
        github = InlineRejectingGitHub()
        output = ReviewOutput(
            summary="line issue",
            findings=[
                Finding(
                    path="app.py",
                    line=2,
                    category=Category.NULL_SAFETY,
                    severity=Severity.HIGH,
                    confidence=0.95,
                    title="Crash",
                    body="This dereferences None.",
                )
            ],
        )
        await ReviewService(session, github, FakeRunner(output)).execute(job)  # type: ignore[arg-type]
        run = await session.scalar(select(ReviewRun).where(ReviewRun.job_id == job.id))
        assert run and run.github_review_id == 5_107_673_582
        assert github.attempts == 2
        assert github.payload["comments"] == []
        assert "*Review model: Codex CLI default · Medium*" in github.payload["body"]
        assert github.payload["body"].count("<!-- inryeok-review:") == 1


@pytest.mark.asyncio
async def test_file_and_pr_findings_publish_in_review_summary(app_client, monkeypatch) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)
    output = ReviewOutput(
        summary="cross-file contract issue",
        findings=[
            Finding(
                scope=FindingScope.FILE,
                path="app.py",
                category=Category.SECURITY,
                severity=Severity.HIGH,
                confidence=0.95,
                title="Guard removed",
                body="The file no longer enforces the access check.",
                condition="a request reaches the handler without the guard",
                impact="unauthorized access can be processed",
                evidence="the handler is called without authorization",
            ),
            Finding(
                scope=FindingScope.PR,
                path=None,
                category=Category.API_CONTRACT,
                severity=Severity.MEDIUM,
                confidence=0.95,
                title="Caller contract mismatch",
                body="The changed caller and callee disagree.",
                condition="the changed API is called through the old contract",
                impact="the request fails at runtime",
                evidence="caller expects a field the callee no longer returns",
                relation_to_change=ChangeRelation.CROSS_FILE_IMPACT,
                introduced_by_pr=True,
                causal_evidence="api.py changes the contract; caller expects a missing field",
                changed_file_anchor=ChangedFileAnchor(
                    kind=ChangedAnchorKind.ADDED_LINE, path="app.py", line=2
                ),
            ),
        ],
    )
    async with factory() as session:
        session.add(
            RepositorySettings(installation_id=3, repository_owner="acme", repository_name="repo")
        )
        job = ReviewJob(
            delivery_id="summary-findings",
            installation_id=3,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=9,
            base_sha="c" * 40,
            head_sha="d" * 40,
            trigger_type=TriggerType.AUTO,
        )
        session.add(job)
        await session.commit()
        github = FakeGitHub()
        github.current_head = job.head_sha
        await ReviewService(session, github, FakeRunner(output)).execute(job)  # type: ignore[arg-type]
        assert github.payload["comments"] == []
        assert "파일·PR 단위 검토" in github.payload["body"]
        run = await session.scalar(select(ReviewRun).where(ReviewRun.job_id == job.id))
    assert run and run.finding_count == 1 and run.published_findings_count == 1


@pytest.mark.asyncio
async def test_rerun_comparison_uses_publishable_findings_not_raw_output(
    app_client, monkeypatch
) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)
    output = ReviewOutput(
        summary="one valid issue and one rejected suggestion",
        findings=[
            Finding(
                path="app.py",
                line=2,
                category=Category.NULL_SAFETY,
                severity=Severity.HIGH,
                confidence=0.95,
                title="Crash",
                body="This dereferences None.",
            ),
            Finding(
                path="app.py",
                line=2,
                category=Category.SIMPLIFICATION,
                severity=Severity.MEDIUM,
                confidence=0.95,
                title="Rename this variable",
                body="The variable name could be improved.",
            ),
        ],
    )
    async with factory() as session:
        session.add(
            RepositorySettings(
                installation_id=4,
                repository_owner="acme",
                repository_name="repo",
                override_language="en",
            )
        )
        job = ReviewJob(
            delivery_id="comparison-counts",
            installation_id=4,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=10,
            base_sha="a" * 40,
            head_sha="b" * 40,
            trigger_type=TriggerType.COMMAND,
        )
        session.add(job)
        await session.commit()
        github = FakeGitHub()
        await ReviewService(session, github, FakeRunner(output)).execute(job)  # type: ignore[arg-type]
        run = await session.scalar(select(ReviewRun).where(ReviewRun.job_id == job.id))
        assert run
        assert run.raw_findings_count == 2
        assert run.rejected_findings_count == 1
        assert run.published_findings_count == 1
        assert run.comparison_new_count == 1
        assert run.comparison_still_count == 0
        assert run.comparison_not_detected_count == 0
        assert "| New findings | 1 |" in github.payload["body"]


@pytest.mark.asyncio
async def test_no_findings_posts_korean_completion_review(app_client, monkeypatch) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)
    async with factory() as session:
        session.add(
            RepositorySettings(installation_id=2, repository_owner="acme", repository_name="repo")
        )
        job = ReviewJob(
            delivery_id="no-findings",
            installation_id=2,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=8,
            base_sha="c" * 40,
            head_sha="d" * 40,
            trigger_type=TriggerType.AUTO,
        )
        session.add(job)
        await session.commit()
        github = FakeGitHub()
        github.current_head = job.head_sha
        await ReviewService(
            session, github, FakeRunner(ReviewOutput(summary="ok", findings=[]))
        ).execute(job)  # type: ignore[arg-type]
        assert github.payload["comments"] == []
        assert (
            "\ubcc0\uacbd\uc0ac\ud56d\uacfc \uad00\ub828 \ucf54\ub4dc \uacbd\ub85c\ub97c "
            "\ud655\uc778\ud588\uc73c\uba70, \ud604\uc7ac \uc218\uc815\uc774 \ud544\uc694\ud55c "
            "\ubb38\uc81c\ub294 \ubc1c\uacac\ud558\uc9c0 \ubabb\ud588\uc2b5\ub2c8\ub2e4."
            in github.payload["body"]
        )


@pytest.mark.asyncio
async def test_internal_failure_does_not_create_check_run(app_client, monkeypatch) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)

    class BrokenRunner:
        async def run(self, *_: object, **__: object) -> ReviewOutput:
            raise RuntimeError("sensitive internal detail")

    async with factory() as session:
        session.add(
            RepositorySettings(installation_id=3, repository_owner="acme", repository_name="repo")
        )
        job = ReviewJob(
            delivery_id="failure",
            installation_id=3,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=9,
            base_sha="e" * 40,
            head_sha="f" * 40,
            trigger_type=TriggerType.AUTO,
        )
        session.add(job)
        await session.commit()
        github = FakeGitHub()
        github.current_head = job.head_sha
        with pytest.raises(RuntimeError, match="sensitive internal detail"):
            await ReviewService(session, github, BrokenRunner()).execute(job)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_completed_auto_review_summary_is_not_repeated(app_client, monkeypatch) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)
    async with factory() as session:
        session.add(
            RepositorySettings(installation_id=4, repository_owner="acme", repository_name="repo")
        )
        previous = ReviewJob(
            delivery_id="previous-auto",
            installation_id=4,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=10,
            base_sha="1" * 40,
            head_sha="2" * 40,
            trigger_type=TriggerType.AUTO,
        )
        session.add(previous)
        await session.flush()
        session.add(
            ReviewRun(
                job_id=previous.id,
                base_sha=previous.base_sha,
                head_sha=previous.head_sha,
                summary="complete",
                github_review_id=88,
                reviewed_file_count=1,
                finding_count=0,
            )
        )
        retry = ReviewJob(
            delivery_id="retry-same-head",
            installation_id=4,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=10,
            base_sha="1" * 40,
            head_sha="2" * 40,
            trigger_type=TriggerType.RETRY,
        )
        session.add(retry)
        await session.commit()
        github = FakeGitHub()
        github.current_head = retry.head_sha
        await ReviewService(
            session, github, FakeRunner(ReviewOutput(summary="ok", findings=[]))
        ).execute(retry)  # type: ignore[arg-type]
        assert github.payload is None


@pytest.mark.asyncio
async def test_existing_review_marker_recovers_without_reposting(app_client, monkeypatch) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)
    async with factory() as session:
        session.add(
            RepositorySettings(installation_id=6, repository_owner="acme", repository_name="repo")
        )
        job = ReviewJob(
            delivery_id="marker-recovery",
            installation_id=6,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=12,
            base_sha="a" * 40,
            head_sha="b" * 40,
            trigger_type=TriggerType.COMMAND,
        )
        session.add(job)
        await session.commit()
        github = FakeGitHub()
        from app.review.domains import PROMPT_VERSION
        from app.review.publisher import review_marker

        marker = review_marker("acme", "repo", 12, "b" * 40, PROMPT_VERSION)
        github.reviews = [{"id": 9_000_000_001, "body": f"<!-- inryeok-review:{marker} -->"}]
        await ReviewService(
            session, github, FakeRunner(ReviewOutput(summary="ok", findings=[]))
        ).execute(job)  # type: ignore[arg-type]
        run = await session.scalar(select(ReviewRun).where(ReviewRun.job_id == job.id))
        assert run and run.github_review_id == 9_000_000_001
        assert github.payload is None


@pytest.mark.asyncio
async def test_same_head_completed_review_skips_before_runner(app_client, monkeypatch) -> None:
    """A duplicate command must not consume another Codex execution."""
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)
    from app.review.domains import PROMPT_VERSION

    class CountingRunner(FakeRunner):
        calls = 0

        async def run(self, *args: object, **kwargs: object) -> ReviewOutput:
            self.calls += 1
            return await super().run(*args, **kwargs)

    async with factory() as session:
        session.add(
            RepositorySettings(installation_id=16, repository_owner="acme", repository_name="repo")
        )
        previous = ReviewJob(
            delivery_id="completed-before-duplicate",
            installation_id=16,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=16,
            base_sha="a" * 40,
            head_sha="b" * 40,
            trigger_type=TriggerType.COMMAND,
            prompt_version=PROMPT_VERSION,
            reasoning_effort="medium",
        )
        session.add(previous)
        await session.flush()
        session.add(
            ReviewRun(
                job_id=previous.id,
                base_sha=previous.base_sha,
                head_sha=previous.head_sha,
                summary="complete",
                github_review_id=123,
                reviewed_file_count=1,
                finding_count=0,
            )
        )
        duplicate = ReviewJob(
            delivery_id="duplicate-command",
            installation_id=16,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=16,
            base_sha="a" * 40,
            head_sha="b" * 40,
            trigger_type=TriggerType.COMMAND,
        )
        session.add(duplicate)
        await session.commit()
        runner = CountingRunner(ReviewOutput(summary="unused", findings=[]))
        with pytest.raises(ReviewSkipped, match="same review input"):
            await ReviewService(session, FakeGitHub(), runner).execute(duplicate)  # type: ignore[arg-type]
        assert runner.calls == 0


@pytest.mark.asyncio
async def test_review_timeout_rechecks_marker_before_failure(app_client, monkeypatch) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)

    class TimeoutGitHub(FakeGitHub):
        list_calls = 0

        async def list_reviews(self, *args: object) -> list[dict[str, object]]:
            self.list_calls += 1
            return []

        async def create_review(self, *args: object) -> dict[str, int]:
            raise GitHubAPIError(599, "GITHUB_NETWORK_ERROR")

    async with factory() as session:
        session.add(
            RepositorySettings(installation_id=7, repository_owner="acme", repository_name="repo")
        )
        job = ReviewJob(
            delivery_id="marker-timeout",
            installation_id=7,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=13,
            base_sha="a" * 40,
            head_sha="b" * 40,
            trigger_type=TriggerType.COMMAND,
        )
        session.add(job)
        await session.commit()
        with pytest.raises(GitHubAPIError):
            await ReviewService(
                session, TimeoutGitHub(), FakeRunner(ReviewOutput(summary="ok", findings=[]))
            ).execute(job)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_disabled_repository_is_skipped_without_check_run(app_client) -> None:
    _, factory = app_client
    async with factory() as session:
        session.add(
            RepositorySettings(
                installation_id=5,
                repository_owner="acme",
                repository_name="repo",
                enabled=False,
            )
        )
        job = ReviewJob(
            delivery_id="disabled",
            installation_id=5,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=11,
            base_sha="3" * 40,
            head_sha="4" * 40,
            trigger_type=TriggerType.AUTO,
        )
        session.add(job)
        await session.commit()
        github = FakeGitHub()
        with pytest.raises(ReviewSkipped):
            await ReviewService(
                session, github, FakeRunner(ReviewOutput(summary="unused", findings=[]))
            ).execute(job)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_rejected_findings_are_persisted_as_safe_diagnostics_before_publish(
    app_client, monkeypatch
) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)
    output = ReviewOutput(
        summary="one rejected finding",
        findings=[
            Finding(
                scope=FindingScope.PR,
                path=None,
                category=Category.API_CONTRACT,
                severity=Severity.HIGH,
                confidence=0.97,
                title="Raw title must not become diagnostic content",
                body="Raw body is deliberately not stored in the diagnostic row.",
                condition="an unchanged caller uses the changed API",
                impact="the caller can fail",
                evidence="the contract is incompatible",
                relation_to_change=ChangeRelation.CROSS_FILE_IMPACT,
                introduced_by_pr=True,
                causal_evidence="app.py changed contract causes caller failure",
            )
        ],
    )
    async with factory() as session:
        session.add(
            RepositorySettings(installation_id=21, repository_owner="acme", repository_name="repo")
        )
        job = ReviewJob(
            delivery_id="diagnostic-safe-row",
            installation_id=21,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=31,
            base_sha="a" * 40,
            head_sha="b" * 40,
            trigger_type=TriggerType.AUTO,
        )
        session.add(job)
        await session.commit()
        github = FakeGitHub()
        await ReviewService(session, github, FakeRunner(output)).execute(job)  # type: ignore[arg-type]
        run = await session.scalar(select(ReviewRun).where(ReviewRun.job_id == job.id))
        diagnostic = await session.scalar(
            select(ReviewFindingDiagnostic).where(
                ReviewFindingDiagnostic.review_run_id == run.id  # type: ignore[union-attr]
            )
        )
        assert run and run.raw_findings_count == 1 and run.published_findings_count == 0
        assert github.payload is not None and github.payload["comments"] == []
        assert diagnostic and diagnostic.rejection_reason == "CAUSAL_ANCHOR_MISSING"
        assert diagnostic.scope == "PR"
        assert diagnostic.path_is_changed is False
        assert diagnostic.causal_evidence_present is True
        assert not hasattr(diagnostic, "title")


@pytest.mark.asyncio
async def test_diagnostic_persistence_failure_aborts_before_github_publish(
    app_client, monkeypatch
) -> None:
    _, factory = app_client
    monkeypatch.setattr("app.review.service.RepositoryCheckout", FakeCheckout)
    output = ReviewOutput(
        summary="diagnostic failure",
        findings=[
            Finding(
                scope=FindingScope.PR,
                path=None,
                category=Category.API_CONTRACT,
                severity=Severity.HIGH,
                confidence=0.97,
                title="Rejected",
                body="Rejected",
                condition="condition",
                impact="impact",
                evidence="evidence",
                relation_to_change=ChangeRelation.CROSS_FILE_IMPACT,
                introduced_by_pr=True,
                causal_evidence="app.py changed contract causes caller failure",
            )
        ],
    )

    async def fail_diagnostics(*args: object, **kwargs: object) -> None:
        raise RuntimeError("diagnostic store unavailable")

    monkeypatch.setattr(ReviewService, "_persist_rejection_diagnostics", fail_diagnostics)
    async with factory() as session:
        session.add(
            RepositorySettings(installation_id=22, repository_owner="acme", repository_name="repo")
        )
        job = ReviewJob(
            delivery_id="diagnostic-write-failure",
            installation_id=22,
            repository_owner="acme",
            repository_name="repo",
            pull_request_number=32,
            base_sha="a" * 40,
            head_sha="b" * 40,
            trigger_type=TriggerType.AUTO,
        )
        session.add(job)
        await session.commit()
        github = FakeGitHub()
        with pytest.raises(RuntimeError, match="diagnostic store"):
            await ReviewService(session, github, FakeRunner(output)).execute(job)  # type: ignore[arg-type]
        assert github.payload is None
