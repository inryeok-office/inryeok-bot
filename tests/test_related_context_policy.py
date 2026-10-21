from pathlib import Path

import pytest

from app.codex.prompt import build_prompt
from app.codex.schemas import (
    Category,
    ChangedAnchorKind,
    ChangedFileAnchor,
    ChangeRelation,
    Finding,
    FindingScope,
    RelatedContextRelation,
    ReviewOutput,
    Severity,
)
from app.review.context import ContextBudget, select_context
from app.review.diff import ChangedFile
from app.review.publisher import build_review_payload
from app.review.validator import validate_findings_with_diagnostics


def _write(root: Path, values: dict[str, str]) -> None:
    for name, text in values.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _cross_file() -> Finding:
    return Finding(
        scope=FindingScope.PR,
        path=None,
        line=None,
        side=None,
        category=Category.API_CONTRACT,
        severity=Severity.HIGH,
        confidence=0.95,
        title="Caller contract breaks",
        body="The changed service contract no longer returns the value used by its caller.",
        condition="The existing caller invokes the changed service.",
        impact="The request fails at runtime.",
        evidence="The caller reads the return value from the changed service.",
        relation_to_change=ChangeRelation.CROSS_FILE_IMPACT,
        introduced_by_pr=True,
        changed_symbol="OrderService.load",
        causal_evidence=(
            "src/service.py changes OrderService.load contract; "
            "src/caller.py expects its return value."
        ),
        changed_file_anchor=ChangedFileAnchor(
            kind=ChangedAnchorKind.ADDED_LINE, path="src/service.py", line=4
        ),
        related_context_path="src/caller.py",
        related_context_relation=RelatedContextRelation.CALLER_CALLEE,
    )


def test_context_selects_direct_caller_and_dto_contract_but_not_neighbor(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "src/service.py": "class OrderService:\n    def load(self): return None\n",
            "src/caller.py": "from service import OrderService\nvalue = OrderService().load()\n",
            "src/OrderMapper.java": "class OrderMapper { OrderService service; }\n",
            "src/nearby.py": "def unrelated(): return 1\n",
        },
    )
    pack = select_context(
        tmp_path,
        ["src/service.py"],
        (
            "diff --git a/src/service.py b/src/service.py\n"
            "+class OrderService:\n+    def load(self): return None\n"
        ),
        (),
        [],
    )
    selected = {item.path: item.role for item in pack.files}
    assert selected["src/caller.py"] == "CALLER_CALLEE"
    assert selected["src/OrderMapper.java"] == "DTO_CONTRACT"
    assert "src/nearby.py" not in selected


def test_context_manifest_is_deterministic_bounded_and_excludes_secrets_and_symlinks(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        {
            "src/service.py": "class Service: pass\n",
            "src/caller.py": "Service()\n",
            "secrets/token.txt": "Service()\n",
            "package-lock.json": "Service()\n",
        },
    )
    try:
        (tmp_path / "escape.py").symlink_to(tmp_path / "src/caller.py")
    except OSError:
        pytest.skip("symlink creation is unavailable on this test host")
    budget = ContextBudget(max_files=1, total_bytes=100, per_file_bytes=100)
    first = select_context(tmp_path, ["src/service.py"], "+class Service: pass", (), [], budget)
    second = select_context(tmp_path, ["src/service.py"], "+class Service: pass", (), [], budget)
    assert first.manifest() == second.manifest()
    assert first.manifest()["related_context"][0]["path"] == "src/caller.py"
    reasons = {item.reason for item in first.exclusions}
    assert {"SECRET_CANDIDATE", "LOCKFILE", "SYMLINK"} <= reasons


def test_cross_file_requires_selected_context_and_changed_anchor() -> None:
    changed = {"src/service.py": ChangedFile("src/service.py", frozenset({4}))}
    rejected = validate_findings_with_diagnostics([_cross_file()], changed, 0.8, True, 10)
    assert rejected.rejection_counts == {"RELATED_CONTEXT_UNVERIFIED": 1}
    accepted = validate_findings_with_diagnostics(
        [_cross_file()],
        changed,
        0.8,
        True,
        10,
        related_context_relations={"src/caller.py": {"CALLER_CALLEE"}},
    )
    assert accepted.summary_count == 1
    assert accepted.inline_count == 0


def test_positive_payload_is_always_no_finding_body_and_legacy_wire_still_parses() -> None:
    legacy = ReviewOutput.model_validate(
        {
            "summary": "legacy",
            "findings": [
                {
                    "path": "src/service.py",
                    "line": 4,
                    "category": "BUG",
                    "severity": "LOW",
                    "confidence": 0.9,
                    "title": "legacy positive",
                    "body": "legacy response",
                    "review_type": "POSITIVE",
                }
            ],
        }
    )
    payload = build_review_payload(legacy.findings, 1, "a" * 40, language="en")
    assert payload["comments"] == []
    assert payload["body"].startswith("Reviewed the changes and related code paths")
    assert "POSITIVE" not in payload["body"]


def test_context_manifest_digest_is_in_prompt_and_english_no_finding_is_english_only() -> None:
    prompt = build_prompt(
        "a" * 40,
        "b" * 40,
        ["src/service.py"],
        {
            "language": "en",
            "related_context_version": "related-context-v2",
            "related_context_fingerprint": "0" * 64,
        },
        "+class Service: pass",
    )
    payload = build_review_payload([], 1, "a" * 40, language="en")
    assert "related_context_fingerprint" in prompt
    assert "0" * 64 in prompt
    assert "변경사항" not in payload["body"]
