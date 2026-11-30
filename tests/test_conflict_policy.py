"""Conservative memory conflict-policy tests."""

from pathlib import Path

from oxpecker.config.model import AssetSpec
from oxpecker.core.memory_service import MemoryService


def make_asset() -> AssetSpec:
    return AssetSpec(asset_id="pump1", name="P", kind="pump")


def test_conservative_uncorroborated_conflict_is_contested(tmp_path: Path) -> None:
    svc = MemoryService(
        make_asset(), tmp_path,
        index="off",
        conflict_policy="conservative",
    )
    svc.write("# 泵1 运行记忆\n\n## 温度上限\n\n- 温度上限 70 座。")
    svc.write(
        "# 泵1 运行记忆\n\n## 温度上限\n\n- 温度上限 99 座。",
        evidence_values={62.1, 64.0},
    )
    claims = svc._ledger._read(svc._ledger.claims_path)
    statuses = [c["status"] for c in claims if c["heading"] == "温度上限"]
    assert "contested" in statuses
    assert "99" not in "\n".join(svc.retrieve(top_k=10))


def test_conservative_corroborated_conflict_can_supersede(tmp_path: Path) -> None:
    svc = MemoryService(
        make_asset(), tmp_path,
        index="off",
        conflict_policy="conservative",
    )
    svc.write("# 泵1 运行记忆\n\n## 温度上限\n\n- 温度上限 70 座。")
    svc.write(
        "# 泵1 运行记忆\n\n## 温度上限\n\n- 温度上限 99 座。",
        evidence_values={99.0, 62.1},
    )
    claims = svc._ledger._read(svc._ledger.claims_path)
    statuses = [c["status"] for c in claims if c["heading"] == "温度上限"]
    assert "superseded" in statuses
