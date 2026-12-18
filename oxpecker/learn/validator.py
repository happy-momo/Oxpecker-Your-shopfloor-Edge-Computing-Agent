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

# --------------------------------------------------------------------------- #
# Deterministic operator-feedback ledger (0.9.2). ui_stress_v1: 8/11 learn
# passes were rejected by R7 because the small model answered qualitative
# feedback with a NEW number-free section — operator records never reached
# MEMORY.md. The ledger closes the loop WITHOUT weakening R7: feedback lands
# verbatim as a system-owned section, and the model cannot forge that section
# (any model copy is stripped before validation/persistence).
# --------------------------------------------------------------------------- #
FEEDBACK_HEADING = "运维反馈记录"
_FEEDBACK_SECTION_RE = re.compile(
    r"(?:^|\n)## " + FEEDBACK_HEADING + r"[^\n]*(?:\n(?!## )[^\n]*)*")
_FEEDBACK_LINE_RE = re.compile(r"^- \[([^\]]+)\] (.*)$")
# ledger timestamps are bookkeeping, not claims: R6 must not count their
# digits as evidence numbers (a feedback ts is never in the allowed set)
_LEDGER_TS_RE = re.compile(r"(?m)^- \[[^\]]+\] ")
_LEDGER_CAP = 20
_NOTE_MAX_CHARS = 280
# system bookkeeping note: readers see the provenance, the model is told (via
# the learn prompt) to treat this section as read-only records
_LEDGER_NOTE = "（系统维护的操作员原始记录，模型请勿改写；洞察请写入其他章节）"


def strip_feedback_section(memory_md: str) -> str:
    """Remove the system-owned ledger section from model-facing text.

    The ledger is Oxpecker bookkeeping, not model knowledge to rewrite: the
    model never sees it in the prompt and any imitated copy is stripped from
    its reply, so a hallucination cannot smuggle claims through the one
    section R7 exempts.
    """
    return _FEEDBACK_SECTION_RE.sub("", memory_md).strip()


def feedback_ledger_lines(memory_md: str) -> set[str]:
    """Normalized ledger entry lines currently present in MEMORY.md.

    Shared by the learner's idempotent merge check: comparing rendered lines
    (not timestamps) keeps legacy rows without a parseable timestamp honest.
    """
    m = _FEEDBACK_SECTION_RE.search(memory_md)
    if not m:
        return set()
    return {line.strip() for line in m.group(0).splitlines()
            if _FEEDBACK_LINE_RE.match(line.strip())}


def feedback_ledger_notes(memory_md: str) -> set[str]:
    """Normalized note TEXTS already recorded in the ledger.

    Dedup is by note text, not (timestamp, note): re-submitting the same
    observation gets a fresh server timestamp and must not duplicate the
    record (observed live in feedback_ledger_v1).
    """
    out: set[str] = set()
    for line in feedback_ledger_lines(memory_md):
        m = _FEEDBACK_LINE_RE.match(line)
        if m:
            out.add(" ".join(m.group(2).split()))
    return out


def _ledger_line(row: dict[str, Any]) -> str:
    ts = str(row.get("timestamp", "") or "?")
    # one bullet per record: collapse newlines so an operator note can never
    # forge headings or extra ledger entries
    note = " ".join(str(row.get("note", "") or "").split())[:_NOTE_MAX_CHARS]
    return f"- [{ts}] {note}"


def merge_feedback_ledger(memory_md: str, rows: list[dict[str, Any]],
                          *, keep_md: str = "") -> tuple[str, int]:
    """Idempotently merge feedback rows into MEMORY.md's ledger section.

    Existing entries are preserved verbatim (dedup by (timestamp, note)); new
    rows append at the tail, the section is capped at _LEDGER_CAP entries
    (oldest drop first — feedback.jsonl remains the full record). Returns
    (new markdown, count of newly added rows).

    ``keep_md`` carries authoritative ledger entries from another document
    (the pre-strip MEMORY.md): they are preserved even when ``memory_md``
    (the model reply, forged copy stripped) has no ledger section at all —
    a successful rewrite can never silently drop landed operator records.
    """
    old_section = ""
    m = _FEEDBACK_SECTION_RE.search(memory_md)
    if m:
        old_section = m.group(0).strip()
    km = _FEEDBACK_SECTION_RE.search(keep_md) if keep_md else None
    if km:
        old_section = (old_section + "\n" + km.group(0).strip()).strip()
    # always rebuild from the model-free base: the caller passes model text
    # with any forged copy stripped, and the system note is re-rendered so a
    # model-imitated (or outdated) note line can never accumulate
    base = strip_feedback_section(memory_md)
    # dedup by normalized note TEXT (latest submission wins): existing lines
    # are pre-seeded, then an incoming row with the same text replaces the
    # older entry instead of appending a duplicate
    by_note: dict[str, str] = {}
    for line in old_section.splitlines():
        lm = _FEEDBACK_LINE_RE.match(line.strip())
        if lm:
            by_note[" ".join(lm.group(2).split())[:_NOTE_MAX_CHARS]] = line.strip()
    added = 0
    for row in rows:
        note = " ".join(str(row.get("note", "") or "").split())
        if not note:
            continue
        key = note[:_NOTE_MAX_CHARS]
        if key not in by_note:
            added += 1
        by_note[key] = _ledger_line(row)
    merged = list(by_note.values())
    if not merged:
        return (base + "\n") if base else "", 0
    section = (f"## {FEEDBACK_HEADING}\n{_LEDGER_NOTE}\n"
               + "\n".join(merged[-_LEDGER_CAP:]) + "\n")
    out = (base.rstrip() + "\n\n" + section) if base else section
    return out, added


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
    feedback_ledger: bool = False,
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

    # R6 untraceable_number — fabrication candidates, capped. Ledger entry
    # timestamps are system bookkeeping: mask them so their digits are not
    # judged as evidence claims (the notes themselves ARE judged — they are
    # operator data whose numbers are in the allowed set).
    untraceable: list[float] = []
    total = 0
    for v in extract_numbers(_LEDGER_TS_RE.sub("- ", new_md)):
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
    # 0.9.2: the system-owned feedback ledger is verbatim operator DATA, not
    # a model claim — it is exempt from R7 (it legitimately carries no
    # evidence numbers). The exemption is safe because the learner strips
    # any model copy of this section before validation: the model can never
    # forge its way through it. Without a pending ledger merge, a NEW
    # "运维反馈记录" section is just fabrication and R7 judges it normally.
    ledger_key = _claim_key(FEEDBACK_HEADING)
    new_sections = [s for s in sections
                    if _claim_key(s.title) not in old_keys
                    and not (feedback_ledger and _claim_key(s.title) == ledger_key)]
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
