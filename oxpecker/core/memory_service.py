"""Memory knowledge as a first-class, versioned, retrievable knowledge asset (N6/N8).

Edges:
  * N6 — upgraded retrieval: a lightweight stdlib keyword (TF) index that ranks
    MEMORY.md sections by *query relevance* instead of the legacy "most recent
    few sections". Configurable (``memory_index``: off | keywords | fts).
    ``fts`` (v0.8.4, opt-in) is a SQLite FTS5 bm25 index with the same
    interface; it falls back to ``keywords`` when the sqlite build lacks FTS5.
    ``off`` keeps byte-for-byte legacy behavior.
  * N8 — conflict & staleness handling: each learned MEMORY.md write is broken
    into claims; numerically contradictory claims mark the older one
    ``superseded`` (a conflict ledger records it), and claims older than
    ``memory_decay_s`` are treated as ``stale`` during retrieval. Configurable
    via ``memory_conflict_policy`` (off | flag). The ledger is bounded
    (v0.8.5): each write re-records every section, so rows are compacted to
    the latest row per (heading, status) with a hard cap, conflicts are
    capped, and retrieval judges a heading by its latest claim row (a
    historical supersede retires the old value, not the topic).

These sit entirely in oxpecker/ and wrap nanobot's MemoryStore (which owns
git-versioned persistence of memory/MEMORY.md) rather than modifying nanobot.
"""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from ..config.model import AssetSpec
from ..core.asset_store import _replace_retry, create_asset_memory_store

# --------------------------------------------------------------------------- #
# N6: lightweight keyword (TF) index over MEMORY.md sections
# --------------------------------------------------------------------------- #
_TOKEN_EN = re.compile(r"[a-z0-9_]+")


def _tokens(text: str) -> Counter:
    """English words + Chinese 2-grams, both lowercased (stdlib only)."""
    low = text.lower()
    toks = _TOKEN_EN.findall(low)
    for i in range(len(low) - 1):
        ch = low[i:i + 2]
        if "一" <= ch[0] <= "鿿" or "一" <= ch[1] <= "鿿":
            toks.append(ch)
    return Counter(t for t in toks if len(t) >= 1)


@dataclass
class _Section:
    title: str
    body: str


def split_sections(memory_md: str) -> list[_Section]:
    """Split MEMORY.md into (title, body) sections on ``## `` headings.

    Mirrors the legacy naive retrieval's boundary so indexing is a strict
    superset of the current behavior.
    """
    parts = [p for p in memory_md.split("\n## ") if p.strip()]
    out: list[_Section] = []
    for p in parts:
        lines = p.split("\n")
        title = lines[0].strip()
        body = "\n".join(lines[1:]).strip()
        out.append(_Section(title=title, body=body))
    return out


class KeywordMemoryIndex:
    """In-memory TF index over a MEMORY.md, built lazily and cached by mtime."""

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, dict[int, Counter], list[_Section]]] = {}

    def _build(self, path: Path) -> tuple[dict[int, Counter], list[_Section]]:
        sections = split_sections(path.read_text(encoding="utf-8"))
        index: dict[int, Counter] = {}
        for i, s in enumerate(sections):
            index[i] = _tokens(f"{s.title} {s.body}")
        return index, sections

    def get(self, path: Path) -> tuple[dict[int, Counter], list[_Section]]:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return {}, []
        cached = self._cache.get(str(path))
        if cached and cached[0] == mtime:
            return cached[1], cached[2]
        index, sections = self._build(path)
        self._cache[str(path)] = (mtime, index, sections)
        return index, sections

    def query(self, path: Path, query: str, top_k: int, *, decay: bool = False) -> list[tuple[int, str, float]]:
        """Return [(section_idx, title, score)] ranked by TF relevance."""
        index, sections = self.get(path)
        if not sections:
            return []
        q = _tokens(query)
        if not q:
            return []
        # document-length normalised dot product of TF vectors
        scores: list[float] = []
        for i, sec_idx in index.items():
            if sec_idx:
                dot = sum(q[t] * sec_idx[t] for t in q)
                norm = math.sqrt(sum(v * v for v in sec_idx.values()))
                scores.append(dot / (norm + 1e-9) if norm > 0 else 0.0)
            else:
                scores.append(0.0)
        order = sorted(range(len(sections)),
                       key=lambda i: scores[i], reverse=True)
        out: list[tuple[int, str, float]] = []
        for i in order[:top_k]:
            if scores[i] > 0:
                out.append((i, sections[i].title, scores[i]))
        if not out:
            # fall back to legacy "most recent" so a cold/unmatched query still yields knowledge
            for i in range(max(0, len(sections) - top_k), len(sections)):
                out.append((i, sections[i].title, 0.0))
        return out

    def sections(self, path: Path) -> list[_Section]:
        """Current section list (shared protocol with FtsMemoryIndex)."""
        return self.get(path)[1]


# --------------------------------------------------------------------------- #
# v0.8.4: FTS5 bm25 index (same protocol as KeywordMemoryIndex)
# --------------------------------------------------------------------------- #
class FtsMemoryIndex:
    """SQLite FTS5 bm25 index over MEMORY.md sections (v0.8.4, opt-in).

    Tokenization deliberately reuses ``_tokens`` (English words + CJK 2-grams)
    so insertion and query share one vocabulary: FTS5's own trigram tokenizer
    cannot match 2-character Chinese queries, and unicode61 alone does not
    segment CJK at all. Tokens are joined by spaces into unicode61 documents;
    title tokens are inserted twice for a light relevance boost.

    The database lives in :memory: and is rebuilt on mtime change — no sidecar
    files, no migrations, no stale index on disk (MEMORY.md holds at most a
    few hundred sections; a rebuild is single-digit milliseconds).
    """

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, sqlite3.Connection, list[_Section]]] = {}

    def _build(self, path: Path) -> tuple[sqlite3.Connection, list[_Section]]:
        sections = split_sections(path.read_text(encoding="utf-8"))
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        conn.execute(
            "CREATE VIRTUAL TABLE sections USING fts5("
            "title, body, tokenize='unicode61')")
        for i, s in enumerate(sections):
            # unique tokens per field; title twice for a light boost. The
            # dict-from-Counter trick preserves order while deduplicating.
            title_toks = " ".join(dict.fromkeys(_tokens(s.title)))
            body_toks = " ".join(dict.fromkeys(_tokens(s.body)))
            conn.execute(
                "INSERT INTO sections(rowid, title, body) VALUES (?, ?, ?)",
                (i, title_toks, title_toks + " " + body_toks))
        conn.commit()
        return conn, sections

    def get(self, path: Path) -> tuple[sqlite3.Connection | None, list[_Section]]:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            self._cache.pop(str(path), None)  # file removed: drop stale index
            return None, []
        cached = self._cache.get(str(path))
        if cached and cached[0] == mtime:
            return cached[1], cached[2]
        conn, sections = self._build(path)
        self._cache[str(path)] = (mtime, conn, sections)
        return conn, sections

    def query(self, path: Path, query: str, top_k: int,
              *, decay: bool = False) -> list[tuple[int, str, float]]:
        """Return [(section_idx, title, score)] ranked by bm25 (desc)."""
        conn, sections = self.get(path)
        if conn is None or not sections:
            return []
        q = _tokens(query)
        if not q:
            return []
        # tokens are [a-z0-9_]+ or CJK 2-grams — no FTS5 query-syntax chars,
        # so joining with OR needs no escaping. OR (not implicit AND) because
        # a QA query whose terms only partially cover a section must still
        # match it; bm25 ranking sorts the noise out.
        match = " OR ".join(sorted(dict.fromkeys(q)))
        try:
            rows = conn.execute(
                "SELECT rowid, bm25(sections) AS r FROM sections "
                "WHERE sections MATCH ? ORDER BY r LIMIT ?",
                (match, top_k)).fetchall()
        except sqlite3.Error:
            rows = []
        out = [(int(r), sections[int(r)].title, -float(s)) for r, s in rows]
        if not out:
            # fall back to legacy "most recent" (same behavior as keywords)
            for i in range(max(0, len(sections) - top_k), len(sections)):
                out.append((i, sections[i].title, 0.0))
        return out

    def sections(self, path: Path) -> list[_Section]:
        """Current section list (shared protocol with KeywordMemoryIndex)."""
        return self.get(path)[1]


def _fts5_available() -> bool:
    """Probe this sqlite build for the FTS5 extension."""
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        finally:
            conn.close()
        return True
    except sqlite3.Error:
        return False


def _new_memory_index(mode: str) -> tuple[Any, str]:
    """Build the retrieval index for a mode; fts falls back to keywords."""
    if mode == "fts" and _fts5_available():
        return FtsMemoryIndex(), "fts"
    if mode == "fts":
        logging.getLogger(__name__).warning(
            "memory_index=fts requested but this sqlite build has no FTS5 "
            "support; falling back to keywords (same interface, TF ranking)")
        return KeywordMemoryIndex(), "keywords"
    return KeywordMemoryIndex(), mode


# --------------------------------------------------------------------------- #
# N8: claim ledger for conflict & staleness
# --------------------------------------------------------------------------- #
def _extract_numeric_claims(text: str) -> list[tuple[str, float]]:
    """Pull (unitless, value) pairs like ``70.0`` / ``[60, 80]`` from a claim body."""
    bounds = re.findall(r"\[(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\]", text)
    nums: list[tuple[str, float]] = [("lo", float(a)) for a, b in bounds]
    nums += [("hi", float(b)) for a, b in bounds]
    for v in re.findall(r"\d+(?:\.\d+)?", text):
        nums.append(("v", float(v)))
    return nums


def _numeric_conflict(old: list[tuple[str, float]], new: list[tuple[str, float]]) -> bool:
    """Two claims conflict when they both assert a value for the same axis and it
    moved by more than a deterministic tolerance."""
    for a, b in zip(old, new, strict=False):
        if a[0] != b[0]:
            continue
        tol = max(1.0, 0.1 * abs(a[1]))
        if abs(b[1] - a[1]) > tol:
            return True
    return False


# Ledger bounds (v0.8.5): module constants so tests monkeypatch them the
# same way as eval._EVAL_LEDGER_CAP.
_CLAIM_LEDGER_CAP = 200
_CONFLICT_LEDGER_CAP = 50


class MemoryConflictLedger:
    """Append-only sidecar tracking claims, conflicts, and staleness (N8).

    Bounded (v0.8.5): record_claims re-records every section of a
    rewrite-merged MEMORY.md on each write, so unchanged sections are
    skipped, the claims file is compacted to the latest row per
    (heading, status) and capped at _CLAIM_LEDGER_CAP, and conflicts are
    capped at _CONFLICT_LEDGER_CAP.
    """

    def __init__(self, asset_dir: Path):
        self.claims_path = asset_dir / "memory_claims.jsonl"
        self.conflicts_path = asset_dir / "memory_conflicts.jsonl"
        self.asset_dir = asset_dir

    def _read(self, path: Path) -> list[dict]:
        if not path.exists():
            return []
        out: list[dict] = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return out

    def _append(self, path: Path, rec: dict) -> None:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _rewrite(self, path: Path, rows: list[dict]) -> None:
        # atomic rewrite: readers never observe a partially truncated file
        tmp = path.with_suffix(".jsonl.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for rec in rows:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        _replace_retry(tmp, path)

    def record_claims(
        self,
        memory_md: str,
        *,
        source_window: str = "",
        evidence_values: set[float] | frozenset[float] | None = None,
        policy: str = "flag",
    ) -> None:
        """Break a newly-learned MEMORY.md into claims and append them.

        MEMORY.md is rewrite-merged, so a section whose topic already holds
        a claim row with identical text is NOT re-appended — otherwise every
        learn round would grow the ledger by N rows for zero new knowledge.
        The comparison uses the LATEST row per topic whatever its status, so
        a contested judgment survives a re-write of the same content instead
        of being whitewashed into a fresh active row. Changed sections append
        a fresh row; _check_conflicts then marks the old one
        superseded/contested and compacts.
        """
        evidence = frozenset(float(v) for v in (evidence_values or set()))
        latest_text: dict[str, str] = {}
        for claim in self._read(self.claims_path):
            # file order: the last row of a topic wins, whatever its status
            latest_text[_claim_key(claim.get("heading", ""))] = claim.get("text", "")
        for sec in split_sections(memory_md):
            text = sec.title + " " + sec.body
            if latest_text.get(_claim_key(sec.title)) == text:
                continue
            rec = {
                "id": _claim_id(sec.title),
                "heading": sec.title,
                "text": text,
                "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "source_window": source_window,
                "status": "active",
                "evidence_values": sorted(evidence) if evidence else [],
            }
            self._append(self.claims_path, rec)
        self._check_conflicts(evidence=evidence, policy=policy)

    def _check_conflicts(
        self,
        *,
        evidence: frozenset[float] | set[float] = frozenset(),
        policy: str = "flag",
    ) -> None:
        claims = self._read(self.claims_path)
        active: dict[str, dict] = {}
        for claim in claims:
            if claim.get("status") != "active":
                continue
            key = _claim_key(claim.get("heading", ""))
            prev = active.get(key)
            if prev and _numeric_conflict(
                _extract_numeric_claims(prev.get("text", "")),
                _extract_numeric_claims(claim.get("text", "")),
            ):
                contested = False
                if policy == "conservative":
                    from ..core.numeric_evidence import matches
                    claim_numbers = re.findall(
                        r"-?\d+(?:\.\d+)?", claim.get("text", "")
                    )
                    corroborated = bool(claim_numbers) and all(
                        matches(float(v), evidence) for v in claim_numbers
                    )
                    contested = not corroborated
                if policy == "conservative" and contested:
                    claim["status"] = "contested"
                else:
                    prev["status"] = "superseded"
                self._append(self.conflicts_path, {
                    "id": f"{prev['id']}->{claim['id']}",
                    "heading": claim.get("heading", ""),
                    "old": prev.get("text", ""),
                    "new": claim.get("text", ""),
                    "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "status": "contested" if contested else "superseded",
                })
            active[key] = claim
        # atomic rewrite with compaction: latest row per (heading, status),
        # capped at _CLAIM_LEDGER_CAP — the ledger cannot grow unboundedly
        self._rewrite(self.claims_path, _compact_claim_rows(claims))
        # bound the conflict ledger too: keep the most recent rows only
        conflicts = self._read(self.conflicts_path)
        if len(conflicts) > _CONFLICT_LEDGER_CAP:
            self._rewrite(self.conflicts_path, conflicts[-_CONFLICT_LEDGER_CAP:])

    def conflicts_for(self, heading: str) -> list[dict]:
        return [c for c in self._read(self.conflicts_path) if heading in c.get("heading", "")]


def _compact_claim_rows(rows: list[dict]) -> list[dict]:
    """Keep the latest row per (heading, status), then cap the total.

    The superseded row is the conflict witness (what the value used to be),
    the active/contested row is the live claim — one of each per topic.
    Rows are dropped from the head when over _CLAIM_LEDGER_CAP (oldest
    topics go first). Pre-0.8.5 ledgers compact on the first write.
    """
    latest: dict[tuple[str, str], dict] = {}
    for row in rows:
        key = (str(row.get("heading", "")), str(row.get("status", "active")))
        if key in latest:
            del latest[key]  # re-append at the end = newest position
        latest[key] = row
    out = list(latest.values())
    if _CLAIM_LEDGER_CAP and len(out) > _CLAIM_LEDGER_CAP:
        out = out[-_CLAIM_LEDGER_CAP:]
    return out


def _claim_id(heading: str) -> str:
    import hashlib
    return hashlib.sha1(heading.encode("utf-8")).hexdigest()[:12]


def _claim_key(heading: str) -> str:
    # topic key: normalized tokens of the heading, ignoring trailing digits
    toks = [t for t in _TOKEN_EN.findall(heading.lower()) if not t.isdigit()]
    return " ".join(toks) or heading.lower()


# --------------------------------------------------------------------------- #
# MemoryService — versioned read/write + retrieval for an asset
# --------------------------------------------------------------------------- #
class MemoryService:
    """Wrap nanobot's git-versioned MemoryStore so knowledge writes are versioned,
    and expose query-driven retrieval with optional conflict/staleness handling."""

    def __init__(self, asset: AssetSpec, workspace: Path,
                 *, index: str = "off", conflict_policy: str = "flag",
                 decay_s: int = 7776000):
        self.asset = asset
        self.asset_dir = Path(workspace) / "assets" / asset.asset_id
        self.asset_dir.mkdir(parents=True, exist_ok=True)
        self._nb = create_asset_memory_store(asset, Path(workspace))
        self._index_mode = index
        self._conflict_policy = conflict_policy
        self._decay_s = decay_s
        # v0.8.4: "fts" uses the FTS5 bm25 index (falls back to keywords when
        # the sqlite build lacks FTS5); the effective mode is recorded so
        # retrieve() can branch on what actually got built.
        self._index, self._index_eff = _new_memory_index(index)
        self._ledger = MemoryConflictLedger(self.asset_dir)
        self._migrate()

    def _migrate(self) -> None:
        """One-time copy of root MEMORY.md -> nanobot memory/MEMORY.md if any."""
        root = self.asset_dir / "MEMORY.md"
        nb_memory = self.asset_dir / "memory" / "MEMORY.md"
        if root.exists() and not nb_memory.exists():
            try:
                nb_memory.parent.mkdir(parents=True, exist_ok=True)
                nb_memory.write_text(root.read_text(encoding="utf-8"), encoding="utf-8")
            except OSError:
                pass

    def read(self) -> str:
        return self._nb.read_memory()

    def write(
        self,
        content: str,
        *,
        evidence_values: set[float] | frozenset[float] | None = None,
        ledger_text: str | None = None,
    ) -> None:
        # route through nanobot so MEMORY.md is git-versioned
        self._nb.write_memory(content)
        # keep the legacy root file in sync for any old reader (non-authoritative)
        try:
            (self.asset_dir / "MEMORY.md").write_text(content, encoding="utf-8")
        except OSError:
            pass
        if self._conflict_policy != "off":
            # ledger_text lets the caller record the UNSTAMPED knowledge text —
            # stamps like "[confidence: low]" are reader-facing caveats, not
            # claims; bookkeeping them would pollute the claims ledger.
            self._ledger.record_claims(
                ledger_text if ledger_text is not None else content,
                evidence_values=evidence_values,
                policy=self._conflict_policy,
            )

    def _memory_path(self) -> Path:
        return self.asset_dir / "memory" / "MEMORY.md"

    def excluded_headings(self) -> set[str]:
        """Section titles the conflict policy excludes from retrieval.

        Latest ledger row per heading wins (file order): contested/superseded
        topics are excluded, stale ones are kept but labeled by retrieve().
        Shared by the indexed retrieval path and the legacy naive path so the
        ledger's verdicts are enforced everywhere, not only when the index is
        enabled.
        """
        if self._conflict_policy == "off":
            return set()
        latest: dict[str, str] = {}
        for c in self._ledger._read(self._ledger.claims_path):
            latest[str(c.get("heading", ""))] = str(c.get("status", "active"))
        return {h for h, status in latest.items()
                if status in ("contested", "superseded")}

    def retrieve(self, query: str = "", top_k: int = 6, max_chars: int = 2400) -> list[str]:
        """Retrieve knowledge sections for a query.

        With memory_index=keywords/fts: relevance ranking (TF / bm25); with
        off: legacy most-recent sections (byte-for-byte legacy behavior).
        Honors max_chars.
        """
        path = self._memory_path()
        if not path.exists():
            return []
        if self._index_mode in ("keywords", "fts") and query:
            ranked = self._index.query(path, query, top_k)
        else:
            sections = split_sections(path.read_text(encoding="utf-8"))
            ranked = [(i, s.title, 0.0) for i, s in
                      enumerate(sections[-top_k:], start=max(0, len(sections) - top_k))]

        out: list[str] = []
        chars = 0
        staled = set()
        excluded = set()
        if self._conflict_policy != "off":
            claims = self._ledger._read(self._ledger.claims_path)
            # latest row per heading wins (file order): a superseded row is
            # the historical witness of an OLD value — the topic stays live
            # once a newer row exists. Judging by ANY row (pre-0.8.5) burned
            # topics permanently, because the ledger re-recorded sections
            # every write and one historical supersede excluded the topic
            # forever.
            latest: dict[str, dict] = {}
            for c in claims:
                latest[str(c.get("heading", ""))] = c
            for heading, c in latest.items():
                status = str(c.get("status", "active"))
                if status in ("contested", "superseded"):
                    excluded.add(heading)
                age = 0.0
                try:
                    created = datetime.fromisoformat(c.get("created_at", ""))
                    # claims may carry naive (legacy) or aware (UTC) timestamps;
                    # normalize to aware UTC before subtracting or this raises
                    # TypeError and takes down retrieve() for every query.
                    if created.tzinfo is None:
                        created = created.replace(tzinfo=UTC)
                    age = (datetime.now(UTC) - created).total_seconds()
                except (ValueError, TypeError):
                    pass
                if status == "stale" or (self._decay_s and age > self._decay_s):
                    staled.add(heading)
        for idx, title, _score in ranked:
            if self._index_mode in ("keywords", "fts"):
                sections = self._index.sections(path)
            else:
                sections = split_sections(path.read_text(encoding="utf-8"))
            sec = sections[idx]
            if sec.title in excluded:
                continue
            label = f"## {sec.title}"
            if self._conflict_policy != "off" and title in staled:
                label += " [stale]"
            text = f"{label}\n{sec.body}".rstrip()
            if chars + len(text) > max_chars:
                break
            out.append(text)
            chars += len(text)
        return out


def _fmt_conflict(conflict: dict) -> str:
    return (f"[superseded] {conflict.get('heading')}: was "
            f"'{conflict.get('old','')[:120]}' now '{conflict.get('new','')[:120]}'")


def build_conflict_block(memory_service: MemoryService) -> str | None:
    """Render superseded-claim evolution hints for context injection (N8)."""
    conflicts = memory_service._ledger._read(memory_service._ledger.conflicts_path)
    if not conflicts:
        return None
    lines = [f"  - {_fmt_conflict(c)}" for c in conflicts[-3:]]
    return "Known superseded knowledge (historical only):\n" + "\n".join(lines)