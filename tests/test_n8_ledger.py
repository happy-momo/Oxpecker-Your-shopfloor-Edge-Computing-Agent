"""N8 claim/conflict ledger bounding — the memory_claims growth fix (v0.8.5).

Pre-0.8.5, record_claims re-appended EVERY section of a rewrite-merged
MEMORY.md on each write, so memory_claims.jsonl grew by N rows per learn
round with no ceiling, and memory_conflicts.jsonl followed it. Worse,
retrieve() judged a heading by ANY claim row: one historical supersede
excluded the topic from retrieval forever (and the ledger re-recorded
sections every write, so burned topics only accumulated). These tests pin
the bounded semantics: dedup on identical text, compaction to the latest
row per (heading, status), hard caps on both files, and latest-row
retrieval judgment.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import oxpecker.core.memory_service as mem_mod  # noqa: E402
from oxpecker.config.model import AssetSpec  # noqa: E402
from oxpecker.core.memory_service import (  # noqa: E402
    MemoryConflictLedger, MemoryService)


def make_asset() -> AssetSpec:
    return AssetSpec(asset_id="pump1", name="pump", window_s=60, sample_freq_s=1.0)


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_repeated_write_of_same_memory_does_not_grow_claims(tmp_path: Path) -> None:
    """MEMORY.md is rewrite-merged: re-learning unchanged knowledge must not
    append rows — the pre-0.8.5 behavior grew the ledger N rows per round."""
    svc = MemoryService(make_asset(), tmp_path, index="off", conflict_policy="flag")
    mem = "# K\n## A\n文本一。\n## B\n文本二。\n"
    svc.write(mem)
    first = len(_rows(svc._ledger.claims_path))
    svc.write(mem)
    svc.write(mem)
    assert len(_rows(svc._ledger.claims_path)) == first == 3  # #K + A + B


def test_unchanged_sections_not_re_recorded(tmp_path: Path) -> None:
    """A write that changes one section appends exactly one new claim; the
    old row turns into the single superseded witness, siblings untouched."""
    svc = MemoryService(make_asset(), tmp_path, index="off", conflict_policy="flag")
    svc.write("# K\n## A\n正常范围 [40, 60]。\n## B\n文本。\n## C\n文本C。\n")
    svc.write("# K\n## A\n正常范围 [70, 90]。\n## B\n文本。\n## C\n文本C。\n")
    claims = _rows(svc._ledger.claims_path)
    # #K, A(old, superseded), A(new, active), B, C — B/C NOT duplicated
    assert len(claims) == 5
    assert sum(1 for c in claims if c["status"] == "superseded") == 1
    assert sum(1 for c in claims if c["heading"] == "B") == 1
    assert sum(1 for c in claims if c["heading"] == "C") == 1


def test_topic_survives_historical_supersede_in_retrieve(tmp_path: Path) -> None:
    """The retrieval burn fix: a superseded row is the witness of an OLD
    value. Once a newer active row exists the topic must stay retrievable —
    pre-0.8.5 any superseded row excluded the heading forever."""
    svc = MemoryService(make_asset(), tmp_path, index="off", conflict_policy="flag")
    svc.write("# K\n## 阈值\n正常范围 [40, 60]。\n")
    svc.write("# K\n## 阈值\n正常范围 [70, 90]。\n")
    svc.write("# K\n## 阈值\n正常范围 [100, 120]。\n")
    claims = _rows(svc._ledger.claims_path)
    # compacted: one superseded witness (the [70, 90] row) + one active row
    statuses = sorted(c["status"] for c in claims if c["heading"] == "阈值")
    assert statuses == ["active", "superseded"]
    hits = svc.retrieve(top_k=2, max_chars=2000)
    joined = "\n".join(hits)
    assert "100" in joined          # newest value retrievable: topic alive
    assert "阈值" in joined


def test_contested_survives_rewrite_not_whitelashed(tmp_path: Path) -> None:
    """Anti-whitewash: re-writing the same contested content must NOT mint a
    fresh active row (dedup compares against the LATEST row whatever its
    status), so a conservative contested judgment sticks."""
    svc = MemoryService(make_asset(), tmp_path, index="off",
                        conflict_policy="conservative")
    svc.write("# K\n## 温度上限\n- 上限 70 度。\n")
    svc.write("# K\n## 温度上限\n- 上限 99 度。\n")  # no evidence → contested
    after = _rows(svc._ledger.claims_path)
    svc.write("# K\n## 温度上限\n- 上限 99 度。\n")  # same content again
    claims = _rows(svc._ledger.claims_path)
    assert len(claims) == len(after)  # no row appended
    assert not any(c["heading"] == "温度上限" and c["status"] == "active"
                   and "99" in c["text"] for c in claims)
    assert "99" not in "\n".join(svc.retrieve(top_k=10))


def test_claim_ledger_hard_capped(tmp_path: Path) -> None:
    """More distinct topics than the cap: oldest rows are dropped, the file
    never exceeds _CLAIM_LEDGER_CAP rows even under adversarial growth."""
    svc = MemoryService(make_asset(), tmp_path, index="off", conflict_policy="flag")
    sections = "\n".join(f"## T{i}\n文本{i}。\n" for i in range(1, 8))
    old = mem_mod._CLAIM_LEDGER_CAP
    mem_mod._CLAIM_LEDGER_CAP = 5
    try:
        svc.write("# K\n" + sections)
    finally:
        mem_mod._CLAIM_LEDGER_CAP = old
    claims = _rows(svc._ledger.claims_path)
    assert len(claims) == 5
    headings = {c["heading"] for c in claims}
    assert headings == {"T3", "T4", "T5", "T6", "T7"}  # newest topics kept


def test_conflict_ledger_capped(tmp_path: Path) -> None:
    """Alternating conflicting values drive conflict records past the cap:
    only the most recent _CONFLICT_LEDGER_CAP rows survive."""
    svc = MemoryService(make_asset(), tmp_path, index="off", conflict_policy="flag")
    old = mem_mod._CONFLICT_LEDGER_CAP
    mem_mod._CONFLICT_LEDGER_CAP = 3
    try:
        for lo, hi in ((40, 60), (70, 90), (40, 60), (70, 90), (40, 60)):
            svc.write(f"# K\n## 阈值\n正常范围 [{lo}, {hi}]。\n")
    finally:
        mem_mod._CONFLICT_LEDGER_CAP = old
    conflicts = _rows(svc._ledger.conflicts_path)
    assert len(conflicts) == 3
    assert "40" in conflicts[-1]["new"]   # newest conflict: the [40,60] write
    assert "70" in conflicts[0]["old"]    # oldest kept: superseded [70,90]


def test_legacy_bloated_ledger_compacts_on_first_write(tmp_path: Path) -> None:
    """Deployments carrying a pre-0.8.5 bloated ledger: the first post-upgrade
    write collapses duplicate rows to the latest per (heading, status)."""
    ledger = MemoryConflictLedger(tmp_path)
    row = {"id": "old", "heading": "阈值", "text": "正常范围 [40, 60]。",
           "created_at": "2026-01-01T00:00:00+00:00", "source_window": "",
           "status": "active"}
    with open(ledger.claims_path, "w", encoding="utf-8") as f:
        for _ in range(40):
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    ledger.record_claims("# K\n## 阈值\n正常范围 [70, 90]。\n", policy="flag")
    claims = _rows(ledger.claims_path)
    # split_sections also yields the "# K" document title as a section, so:
    # 40 duplicate rows → 1 superseded witness + "# K" + 1 active row
    assert len(claims) == 3
    statuses = sorted(c["status"] for c in claims if c["heading"] == "阈值")
    assert statuses == ["active", "superseded"]
    assert len(_rows(ledger.conflicts_path)) == 1


# --------------------------------------------------------------------------- #
# v0.8.7 knowledge-base anti-corruption
# --------------------------------------------------------------------------- #
def test_confidence_prefix_not_recorded_as_claim(tmp_path: Path) -> None:
    """The [confidence: low] stamp is a reader-facing caveat, not knowledge:
    the claims ledger must record the unstamped text (ledger_text=), or the
    prefix line pollutes claim bookkeeping every soft-gated write."""
    svc = MemoryService(make_asset(), tmp_path, index="off",
                        conflict_policy="flag")
    stamped = "[confidence: low]\n# K\n## 运行洞察\n温度均值 62 度。\n"
    svc.write(stamped, ledger_text="# K\n## 运行洞察\n温度均值 62 度。\n")
    claims = _rows(svc._ledger.claims_path)
    assert not any("confidence" in str(c.get("text", "")) for c in claims)
    assert any(c.get("heading") == "运行洞察" for c in claims)
    # default (no ledger_text) still records what it is given — callers
    # opt into stripping, the service does not guess
    svc2 = MemoryService(make_asset(), tmp_path / "w2", index="off",
                         conflict_policy="flag")
    svc2.write(stamped)
    assert any("confidence" in str(c.get("text", ""))
               for c in _rows(svc2._ledger.claims_path))


def test_legacy_retrieval_excludes_contested_topics(tmp_path: Path) -> None:
    """conflict exclusion must be enforced on the memory_index=off path too —
    pre-fix the ledger recorded contested/superseded topics but the legacy
    naive retrieval injected them anyway (ledger decorative for the default
    configuration)."""
    from oxpecker.core.memory_service import MemoryService as MS
    svc = MS(make_asset(), tmp_path, index="off", conflict_policy="conservative")
    svc.write("# K\n## 轴承寿命\n- 额定寿命 20000 小时。\n")
    # a later, uncorroborated contradicting claim → contested
    svc.write("# K\n## 轴承寿命\n- 额定寿命 8000 小时。\n",
              evidence_values=set())
    assert "轴承寿命" in svc.excluded_headings()
    # legacy naive retrieval: the contested block is dropped, not injected
    from oxpecker.llm.context import ContextBuilder
    from oxpecker.config.model import AdviserConfig
    cfg = AdviserConfig(workspace=tmp_path, assets=[make_asset()],
                        memory_index="off",
                        memory_conflict_policy="conservative",
                        history_top_k=6, history_max_chars=2400)
    builder = ContextBuilder(cfg, _FakeStore(mem="# K\n## 轴承寿命\n- 额定寿命 8000 小时。\n"))
    got = builder.retrieve_knowledge("pump1", query="轴承")
    assert not any("轴承" in b for b in got)


class _FakeStore:
    def __init__(self, mem: str):
        self._mem = mem

    def read_memory_md(self, asset_id: str) -> str:
        return self._mem
