"""Deterministic, bounded PR-related repository context selection.

The resolver intentionally uses conservative static evidence instead of trying
to build a language-complete call graph. A file is included only when a
changed symbol, import, configuration key, or explicit repository instruction
establishes a direct relation; directory adjacency and filename similarity are
never selection signals.
"""

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from app.codex.schemas import RelatedContextRelation
from app.review.diff import ignored, normalize_path

SOURCE_SUFFIXES = {
    ".py",
    ".java",
    ".kt",
    ".ts",
    ".tsx",
    ".go",
    ".xml",
    ".yml",
    ".yaml",
    ".json",
    ".toml",
    ".properties",
    ".sql",
    ".gradle",
    ".kts",
}
INSTRUCTION_FILES = {"AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", "README.md"}
EXCLUDED_PARTS = {".git", ".venv", "node_modules", "vendor", "generated", "build", "dist"}
LOCKFILE_NAMES = {"package-lock.json", "poetry.lock", "uv.lock", "cargo.lock"}
SECRET_NAME = re.compile(
    r"(?:^|[._-])(secret|credential|private|auth|token|password|key)(?:[._-]|$)", re.I
)
SYMBOL = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
DECLARATION = re.compile(
    r"\b(?:class|interface|enum|record|object|trait|struct|type|def|fun|function)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
CALLABLE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(")
IMPORT = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+)|use\s+([\w:]+))", re.M)
CONFIG_KEY = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\b|[\"']([A-Za-z][A-Za-z0-9_.-]{3,})[\"']")


@dataclass(frozen=True)
class ContextBudget:
    max_files: int = 12
    per_file_bytes: int = 16_384
    total_bytes: int = 98_304
    scan_bytes: int = 2_000_000
    scan_files: int = 2_000
    depth: int = 1
    config_reserve: int = 2
    test_reserve: int = 2

    def __post_init__(self) -> None:
        if (
            min(
                self.max_files,
                self.per_file_bytes,
                self.total_bytes,
                self.scan_bytes,
                self.scan_files,
            )
            < 1
            or self.depth != 1
        ):
            raise ValueError("invalid context budget")
        if self.config_reserve + self.test_reserve > self.max_files:
            raise ValueError("context reserves exceed budget")


@dataclass(frozen=True)
class ContextFile:
    path: str
    role: str
    text: str
    symbols: tuple[str, ...]


@dataclass(frozen=True)
class ContextExclusion:
    reason: str
    count: int


@dataclass(frozen=True)
class ContextPack:
    files: tuple[ContextFile, ...]
    truncated: bool
    reasons: tuple[str, ...]
    excluded_size: int
    exclusions: tuple[ContextExclusion, ...]
    manifest_version: str = "related-context-v2"

    def render(self) -> str:
        return "\n".join(
            "<related-file "
            f"path={item.path!r} relation={item.role!r} "
            f"symbols={','.join(item.symbols)!r}>\n{item.text}\n</related-file>"
            for item in self.files
        )

    def manifest(self) -> dict[str, object]:
        selections = [
            {"path": item.path, "relation": item.role, "symbols": list(item.symbols)}
            for item in self.files
        ]
        stable = json.dumps(
            {"version": self.manifest_version, "selections": selections},
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        return {
            "related_context_version": self.manifest_version,
            "related_context": selections,
            "related_context_exclusions": [
                {"reason": item.reason, "count": item.count} for item in self.exclusions
            ],
            "related_context_fingerprint": hashlib.sha256(stable.encode()).hexdigest(),
        }

    def relation_index(self) -> dict[str, set[str]]:
        return {item.path: {item.role} for item in self.files}


def _safe_changed_text(root: Path, changed: set[str]) -> str:
    texts: list[str] = []
    for path in sorted(changed):
        candidate = root / path
        try:
            resolved = candidate.resolve()
            if (
                candidate.is_symlink()
                or not resolved.is_relative_to(root)
                or not resolved.is_file()
            ):
                continue
            texts.append(resolved.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
    return "\n".join(texts)


def _changed_evidence(changed_text: str, diff: str) -> tuple[set[str], set[str], set[str]]:
    source = f"{changed_text}\n{diff}"
    symbols = {
        value
        for value in set(DECLARATION.findall(source)) | set(CALLABLE.findall(source))
        if len(value) >= 3
    }
    imports = {
        value.replace(":", ".") for groups in IMPORT.findall(source) for value in groups if value
    }
    config_keys = {match.group(0) for match in CONFIG_KEY.finditer(source) if match.group(0)}
    return symbols, imports, config_keys


def _is_secret_candidate(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (
        name in {".env", "auth.json"}
        or name.endswith((".pem", ".key", ".p12", ".pfx"))
        or bool(SECRET_NAME.search(name))
    )


def _is_instruction(path: str) -> bool:
    return path.count("/") == 0 and path in INSTRUCTION_FILES


def _candidate_relation(
    path: str, text: str, symbols: set[str], imports: set[str], config_keys: set[str]
) -> tuple[RelatedContextRelation, tuple[str, ...]] | None:
    if _is_instruction(path):
        return RelatedContextRelation.INSTRUCTION, ()
    words = set(SYMBOL.findall(text))
    referenced = tuple(sorted(symbols & words))
    path_dotted = path.rsplit(".", 1)[0].replace("/", ".")
    imported_path = any(
        path_dotted.endswith(value) or value.endswith(path_dotted) for value in imports
    )
    key_matches = tuple(sorted(key for key in config_keys if key in text))
    lowered = text.casefold()
    is_test = bool(
        re.search(r"(?:^|[./_-])test(?:[./_-]|$)|test\.(?:java|kt|py|ts|tsx)$", path, re.I)
    )
    if is_test and referenced:
        return RelatedContextRelation.TEST, referenced
    if Path(path).suffix.lower() in {".xml", ".yml", ".yaml", ".properties", ".toml", ".json"} and (
        key_matches or referenced
    ):
        return RelatedContextRelation.CONFIGURATION, (key_matches or referenced)[:8]
    if imported_path:
        return RelatedContextRelation.IMPORT, tuple(sorted(imports))[:8]
    if not referenced:
        return None
    declared = tuple(sorted(symbols & set(DECLARATION.findall(text))))
    if re.search(r"\b(?:implements|extends)\b", lowered):
        return RelatedContextRelation.INTERFACE_IMPLEMENTATION, referenced
    if re.search(
        r"\b(?:dto|entity|mapper|validator|serializer|deserializer)\b", lowered
    ) or re.search(r"\b\w+(?:Dto|Entity|Mapper|Validator)\b", text):
        return RelatedContextRelation.DTO_CONTRACT, referenced
    if declared:
        return RelatedContextRelation.DEFINITION, declared
    return RelatedContextRelation.CALLER_CALLEE, referenced


_RELATION_PRIORITY = {relation: index for index, relation in enumerate(RelatedContextRelation)}


class RelatedContextResolver:
    """Resolve direct, auditable context without repository-wide auditing."""

    def __init__(self, budget: ContextBudget = ContextBudget()) -> None:
        self.budget = budget

    def resolve(
        self, root: Path, changed: list[str], diff: str, patterns: list[str]
    ) -> ContextPack:
        root = root.resolve()
        changed_set = {normalize_path(path) for path in changed}
        symbols, imports, config_keys = _changed_evidence(
            _safe_changed_text(root, changed_set), diff
        )
        candidates: list[ContextFile] = []
        exclusions: Counter[str] = Counter()
        reasons: set[str] = set()
        scanned = 0
        scanned_files = 0
        for candidate in sorted(root.rglob("*")):
            try:
                relative = candidate.relative_to(root)
            except ValueError:
                exclusions["PATH_ESCAPE"] += 1
                continue
            if any(part in EXCLUDED_PARTS for part in relative.parts):
                exclusions["EXCLUDED_DIRECTORY"] += 1
                continue
            if candidate.is_symlink():
                exclusions["SYMLINK"] += 1
                continue
            if not candidate.is_file():
                continue
            path = normalize_path(relative.as_posix())
            if path in changed_set or ignored(path, patterns):
                exclusions["CHANGED_OR_IGNORED"] += 1
                continue
            if _is_secret_candidate(path):
                exclusions["SECRET_CANDIDATE"] += 1
                continue
            if path.rsplit("/", 1)[-1].casefold() in LOCKFILE_NAMES:
                exclusions["LOCKFILE"] += 1
                continue
            if not _is_instruction(path) and candidate.suffix.lower() not in SOURCE_SUFFIXES:
                exclusions["UNSUPPORTED_TYPE"] += 1
                continue
            try:
                resolved = candidate.resolve()
                size = resolved.stat().st_size
            except OSError:
                exclusions["UNREADABLE"] += 1
                continue
            if not resolved.is_relative_to(root):
                exclusions["PATH_ESCAPE"] += 1
                continue
            scanned_files += 1
            if scanned_files > self.budget.scan_files or scanned + size > self.budget.scan_bytes:
                reasons.add("BYTE_BUDGET")
                exclusions["SCAN_BUDGET"] += 1
                break
            scanned += size
            if size > self.budget.per_file_bytes:
                exclusions["FILE_SIZE"] += 1
                reasons.add("FILE_SIZE")
                continue
            try:
                text = resolved.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                exclusions["UNREADABLE"] += 1
                continue
            if "\x00" in text:
                exclusions["BINARY"] += 1
                continue
            relation = _candidate_relation(path, text, symbols, imports, config_keys)
            if relation is None:
                exclusions["NO_DIRECT_RELATION"] += 1
                continue
            kind, related_symbols = relation
            candidates.append(ContextFile(path, kind.value, text, related_symbols))
        candidates.sort(
            key=lambda item: (_RELATION_PRIORITY[RelatedContextRelation(item.role)], item.path)
        )
        selected: list[ContextFile] = []
        used = 0
        for item in candidates:
            if len(selected) >= self.budget.max_files:
                reasons.add("FILE_BUDGET")
                exclusions["FILE_BUDGET"] += 1
                continue
            length = len(item.text.encode("utf-8"))
            if used + length > self.budget.total_bytes:
                reasons.add("BYTE_BUDGET")
                exclusions["BYTE_BUDGET"] += 1
                continue
            selected.append(item)
            used += length
        return ContextPack(
            tuple(selected),
            bool(reasons),
            tuple(sorted(reasons)),
            exclusions["FILE_SIZE"],
            tuple(ContextExclusion(key, exclusions[key]) for key in sorted(exclusions)),
        )


def select_context(
    root: Path,
    changed: list[str],
    diff: str,
    signals: tuple[str, ...],
    patterns: list[str],
    budget: ContextBudget = ContextBudget(),
) -> ContextPack:
    """Compatibility wrapper for the historical resolver entry point."""

    del signals  # Risk lenses are prompt policy, not a context relation.
    return RelatedContextResolver(budget).resolve(root, changed, diff, patterns)
