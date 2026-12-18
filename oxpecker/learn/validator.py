"""Learn output validation — deterministic gate on the LLM's returned MEMORY.md.

Closes the hallucination-fixation loop at its narrowest point: the model's
full-memory rewrite is checked against the evidence it was actually shown
before anything is persisted. On failure nothing is written and the run is
audited — the honest-failure contract the rest of the project follows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..core.memory_service import _claim_key, split_sections
from ..core.numeric_evidence import (
    extract_numbers,
    matches,
    evidence_values_from_snapshot,
)

_MIN_MEMORY_CHARS = 40
_BASELINE_CHARS = 4000
_L1_TITLE_RE = re.compile(r"^#\s")          # "# 泵1 运行记忆" — doc header
_L2_HEADING_RE = re.compile(r"(?:^|\n)## ")


def _claim_sections(memory_md: str) -> list:
    """Sections that are actual claims, excluding the level-1 doc header.

    ``split_sections`` treats the text before the first ``## `` as a section;
    for claim bookkeeping (deletion ratio, duplicates) that pseudo-section is
    noise — a rewritten document title is not knowledge loss.
    """
    return [s for s in split_sections(memory_md) if not _L1_TITLE_RE.match(s.title)]


@dataclass(frozen=True)
class EvidencePack:
    """The deterministic material the model was shown for one learn pass.

    ``allowed`` is the closed set of numbers the model may legitimately write;
    ``text`` is the markdown block rendered into the prompt (the same numbers,
    so validation and prompting cannot drift apart).
    """
    allowed: frozenset[float]
    text: str
    sources: tuple[str, ...] = ()


def _numbers_in_text(text: str) -> list[float]:
    return extract_numbers(text) if text else []


def build_evidence_pack(
    snapshots: list[dict[str, Any]],
    old_memory: str,
    feedback: list[dict[str, Any]],
    prev_conclusion: str,
    *,
    max_snapshots: int = 6,
    max_chars: int = 0,
) -> EvidencePack:
    """Assemble the allowed-number set + prompt block for one learn pass.

    Numbers from old memory, feedback notes, and the previous conclusion are
    part of the allowed set: carrying them forward is continuity, not
    fabrication — only numbers invented from nowhere are hallucinations.

    ``max_chars`` > 0 budgets the snapshot block: whole windows are dropped
    oldest-first until the rendered evidence fits (feedback/conclusion stay
    — operator corrections must never be silently dropped). The allowed set
    is built from the SAME shown windows, so prompt and validator can never
    drift apart even after trimming.
    """
    sources: list[str] = []
    allowed: set[float] = set()

    fb_lines: list[str] = []
    for f in feedback:
        note = str(f.get("note", "") or "")
        allowed.update(_numbers_in_text(note))
        fb_lines.append(f"- [{f.get('timestamp', '?')}] {note}")
    if fb_lines:
        sources.append("feedback")

    if prev_conclusion.strip():
        allowed.update(_numbers_in_text(prev_conclusion))
        sources.append("conclusion")

    if old_memory.strip():
        allowed.update(_numbers_in_text(old_memory))
        sources.append("memory")

    tail: list[str] = []
    if fb_lines:
        tail += ["", "### 反馈（操作员记录）", *fb_lines]
    if prev_conclusion.strip():
        tail += ["", "### 上次报告结论", prev_conclusion]
    tail_text = "\n".join(tail)

    shown = list(snapshots[-max_snapshots:])
    dropped_windows = 0
    if max_chars > 0:
        header_budget = len("## Evidence (machine generated)\n\n") + len(tail_text)
        while shown:
            body = "\n".join(_evidence_block(shown))
            if header_budget + len(body) <= max_chars:
                break
            # drop the OLDEST window (evidence renders newest-first); keep at
            # least one window even if it alone exceeds the budget — the
            # caller's prompt pre-flight is the final honest guard.
            if len(shown) == 1:
                break
            shown.pop(0)
            dropped_windows += 1

    for snap in shown:
        allowed.update(evidence_values_from_snapshot(snap))
    if shown:
        sources.append("snapshot")

    lines = ["## Evidence (machine generated)", ""]
    if dropped_windows:
        lines.append(f"(预算裁剪：仅展示最近 {len(shown)} 个窗口，"
                     f"较早 {dropped_windows} 个窗口未注入)")
        lines.append("")
    lines.extend(_evidence_block(shown))
    lines.extend(tail)
    return EvidencePack(allowed=frozenset(allowed), text="\n".join(lines),
                        sources=tuple(sources))


def _evidence_block(snapshots: list[dict[str, Any]]) -> list[str]:
    from ..core.numeric_evidence import evidence_lines
    return evidence_lines(snapshots) if snapshots else ["(无快照证据)"]


@dataclass
class ValidationIssue:
    code: str    # untraceable_number | duplicate_heading | section_deleted |
                 # no_sections | too_short | size_explosion
    detail: str = ""
    heading: str = ""


@dataclass
class ValidationResult:
    ok: bool
    issues: list[ValidationIssue] = field(default_factory=list)


def validate_memory(
    new_md: str,
    *,
    old_md: str,
    pack: EvidencePack,
    tol_abs: float,
    tol_rel: float,
    max_untraceable: int,
    max_untraceable_ratio: float,
    max_section_deletion: float,
    max_growth: float,
) -> ValidationResult:
    """Deterministic validation of a candidate MEMORY.md.

    Hard fails (structure): too_short, no_sections, duplicate_heading,
    size_explosion, section_deleted. Soft (capped): untraceable_number —
    small models paraphrase and round, so a ratio+count cap rejects
    fabrication bursts without rejecting honest rewrites.
    """
    issues: list[ValidationIssue] = []
    new_md = new_md.strip()

    # R1 too_short
    if len(new_md) < _MIN_MEMORY_CHARS:
        issues.append(ValidationIssue("too_short",
                                      f"length {len(new_md)} < {_MIN_MEMORY_CHARS}"))
        return ValidationResult(False, issues)

    # R2 no_sections — commentary/refusals have no real ## sections
    if not _L2_HEADING_RE.search(new_md):
        issues.append(ValidationIssue("no_sections", "no ## sections found"))
        return ValidationResult(False, issues)
    sections = _claim_sections(new_md)

    # R3 duplicate_heading — corrupts the 1:1 heading→claim ledger mapping
    seen: dict[str, str] = {}
    for sec in sections:
        key = _claim_key(sec.title)
        if key in seen and key:
            issues.append(ValidationIssue(
                "duplicate_heading", f"heading repeated: {sec.title}",
                heading=sec.title))
        else:
            seen[key] = sec.title

    # R4 size_explosion — the model echoing the whole memory back repeatedly
    limit = max(len(old_md) * max_growth, _BASELINE_CHARS)
    if len(new_md) > limit:
        issues.append(ValidationIssue(
            "size_explosion", f"length {len(new_md)} > limit {int(limit)}"))

    # R5 section_deleted — wholesale knowledge loss beyond the cap
    old_sections = _claim_sections(old_md) if old_md.strip() else []
    if old_sections:
        old_keys = {_claim_key(s.title) for s in old_sections if _claim_key(s.title)}
        new_keys = {_claim_key(s.title) for s in sections if _claim_key(s.title)}
        deleted = old_keys - new_keys
        if old_keys and len(deleted) / len(old_keys) > max_section_deletion:
            sample = ", ".join(sorted(seen_old for seen_old in
                                      {_claim_key(s.title) for s in old_sections
                                       if _claim_key(s.title) not in new_keys}))[:200]
            issues.append(ValidationIssue(
                "section_deleted",
                f"{len(deleted)}/{len(old_keys)} sections deleted: {sample}"))

    # R6 untraceable_number — fabrication candidates, capped
    untraceable: list[float] = []
    total = 0
    for v in extract_numbers(new_md):
        total += 1
        if not matches(v, pack.allowed, tol_abs=tol_abs, tol_rel=tol_rel):
            untraceable.append(v)
    if untraceable and (len(untraceable) > max_untraceable
                        or (total and len(untraceable) / total > max_untraceable_ratio)):
        shown = ", ".join(f"{v:g}" for v in untraceable[:5])
        issues.append(ValidationIssue(
            "untraceable_number",
            f"{len(untraceable)}/{total} numbers not in evidence: {shown}"))

    # R7 (v0.8.7) no_evidence_numbers — number-free fabrication. R6 can only
    # reject numbers that were never shown; a confident hallucination that
    # writes NO numbers at all ("运行稳定，预计下月出现故障") passes every
    # check above and, once persisted, is injected into every QA/report
    # context as if it were learned knowledge. The learn prompt's own
    # contract says entries are evidence-grounded, so when the model adds
    # NEW sections (not carried over from old memory) and NONE of them cites
    # a traceable evidence number, the whole write is a structure-legal
    # fabrication burst → rejected. Sections are not policed individually:
    # qualitative sections ("阈值校准基本匹配实际波动") are legitimate, they
    # just cannot be the ONLY thing a pass contributes.
    old_keys = {_claim_key(s.title) for s in _claim_sections(old_md)} \
        if old_md.strip() else set()
    new_sections = [s for s in sections
                    if _claim_key(s.title) not in old_keys]
    if new_sections:
        anchored = any(
            matches(v, pack.allowed, tol_abs=tol_abs, tol_rel=tol_rel)
            for s in new_sections for v in extract_numbers(s.body)
        )
        if not anchored:
            titles = ", ".join(s.title for s in new_sections[:3])
            issues.append(ValidationIssue(
                "no_evidence_numbers",
                f"new sections cite no evidence number: {titles}"))

    return ValidationResult(not issues, issues)
