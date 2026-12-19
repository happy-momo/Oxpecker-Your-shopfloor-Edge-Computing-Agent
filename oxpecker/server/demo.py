"""Demo workspace seeding — history ledger so knowledge/audit pages have data.

Called from the FastAPI lifespan when ``config.demo`` is true, *before* the
scheduler loop starts. Since 0.10.0 the demo fleet is fed by the EXTERNAL
press-line OPC UA simulator (spawned by the image entrypoint), so the seeder
no longer fabricates snapshots: live snapshots/reports/alerts are produced by
the real scheduler pulling the real OPC UA source, exactly like a deployed
plant connection. The seeder only pre-writes the source-independent history:

  * runlog audit rows for the last 3 days
  * operator feedback notes (press-line context)
  * MEMORY.md / claims+conflicts rows for the knowledge ledger
  * a small set of backdated alerts (one already acknowledged)

Idempotent per calendar day via a marker file — restarts within the same day do
not duplicate data, and a new day reseeds with fresh relative timestamps.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, UTC
from pathlib import Path
from typing import Any

from ..core.runlog import log_run_event
from .deps import AppState

SEED_VERSION = 2
MARKER = ".demo_seed.json"


def _today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _seeded_today(state: AppState) -> bool:
    p = Path(state.config.workspace) / MARKER
    if not p.exists():
        return False
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("date") == _today()
    except Exception:  # noqa: BLE001 — corrupt marker → reseed
        return False


def _mark_seeded(state: AppState) -> None:
    p = Path(state.config.workspace) / MARKER
    p.write_text(json.dumps({"date": _today(), "version": SEED_VERSION},
                            ensure_ascii=False, indent=2), encoding="utf-8")


async def seed_demo_workspace(state: AppState) -> None:
    """Populate the demo workspace history ledger (idempotent per day)."""
    # The die-change window must be re-injected on EVERY startup (it is an
    # in-memory window anchored to `now`), before the seeded-today early
    # return: without this, a same-day restart leaves the placeholder window
    # and press_op40 drifts from "planned die change" to an OFFLINE alarm.
    _inject_die_change_window(state)
    if _seeded_today(state):
        return
    now = datetime.now(UTC)

    known = {a.asset_id for a in state.config.assets}
    for asset in state.config.assets:
        _seed_runlog(state, asset.asset_id, now)
        _seed_feedback(state, asset.asset_id)
        _seed_memory(state, asset.asset_id)

    _seed_alerts(state, now, known)
    _mark_seeded(state)


# --------------------------------------------------------------------------- #
def _inject_die_change_window(state: AppState) -> None:
    """Give press_op40 an in-memory die-change window covering the boot phase.

    The simulator's story timeline runs OP40's die change at t+0..t+600s;
    the config JSON keeps a placeholder and the seeder owns a live window
    (now-2min .. now+10min) so the demo always shows a planned_downtime
    station during the opening minutes regardless of when it starts.
    """
    for asset in state.config.assets:
        if asset.asset_id != "press_op40":
            continue
        now = datetime.now(UTC)
        asset.downtime_windows = [
            {"start": (now - timedelta(minutes=2)).isoformat(),
             "end": (now + timedelta(minutes=10)).isoformat()}
        ]


def _seed_alerts(state: AppState, now: datetime, known: set[str]) -> None:
    """Backdated history alerts; live alerts stay scheduler-derived."""
    def rec(asset_id: str, subject: str, state_: str, level: str,
            headline: str, age_min: float, acked: bool) -> dict[str, Any]:
        ts = (now - timedelta(minutes=age_min)).timestamp()
        return {
            "asset_id": asset_id,
            "state": state_,
            "subject": subject,
            "reason": "seeded demo alert",
            "overall_level": level,
            "headline": headline,
            "window_end": (now - timedelta(minutes=age_min)).isoformat(timespec="seconds"),
            "ts": ts,
            "acked": acked,
            "acked_at": (now - timedelta(minutes=age_min - 5)).isoformat(timespec="seconds") if acked else None,
            "dedup_key": f"{asset_id}:{subject}",
        }

    alerts = [
        rec("press_op20", "warn", "healthy", "warn",
            "滑块振动持续高于警告阈值,疑似导轨磨损初期", 40, False),
        rec("press_op30", "critical", "healthy", "critical",
            "每冲次电流冲击尖峰,疑似模具崩刃", 12, False),
        rec("hydraulic", "warn", "healthy", "warn",
            "油温缓升引起的临时警告(已确认)", 26 * 60, True),
    ]
    for a in alerts:
        if a["asset_id"] not in known:
            continue
        p = state.store.asset_dir(a["asset_id"]) / "alerts.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(a, ensure_ascii=False) + "\n")


def _seed_runlog(state: AppState, asset_id: str, now: datetime) -> None:
    """~5 audit rows per day for the last 3 days."""
    for back in range(3):
        day = (now - timedelta(days=back)).strftime("%Y-%m-%d")
        stamp = (now - timedelta(days=back, hours=6)).isoformat(timespec="seconds")
        log_run_event(state.store, asset_id, "run_once", "ok",
                      reason="", timestamp=stamp, date=day, state="healthy")
        log_run_event(state.store, asset_id, "run_once", "ok",
                      reason="", timestamp=stamp, date=day, state="healthy")
        log_run_event(state.store, asset_id, "deep_report", "ok",
                      reason="", timestamp=stamp, date=day)
        log_run_event(state.store, asset_id, "learn", "ok",
                      reason="", timestamp=stamp, date=day)
        log_run_event(state.store, asset_id, "monitor", "ok",
                      reason="", timestamp=stamp, date=day)


def _seed_feedback(state: AppState, asset_id: str) -> None:
    notes = {
        "press_op20": ["滑块振动偏大时优先检查导轨润滑与连杆间隙。",
                       "夜班节拍降低时振动阈值可适当放宽。"],
        "press_op30": ["修边模崩刃会先出现每冲次电流尖峰,再出现毛刺。"],
        "robot_out": ["伺服温升与车间室温相关,夏季阈值需复核。"],
        "hydraulic": ["油温缓升多为冷却器结垢,先查水冷回路。"],
    }
    for note in notes.get(asset_id, ["运行正常,无特别备注。"]):
        state.store.append_feedback(asset_id, note)


def _seed_memory(state: AppState, asset_id: str) -> None:
    """Pre-write MEMORY.md; press_op20 gets claims/conflicts ledger rows."""
    mem = {
        "press_op20": "# press_op20 运行记忆\n\n## 运行洞察\n\n- 滑块振动均值长期在 2.5 上下波动,接近警告边界。\n- 油温随负载与室温有 ±2℃ 的慢漂移,属正常。\n\n## 维护动作\n\n- 2026-11 曾对导轨重新润滑,振动短暂下降后回升。\n\n## 数据质量\n\n- 数据覆盖率稳定;换模窗口为空属计划停机,门禁已拦截。\n",
        "press_op30": "# press_op30 运行记忆\n\n## 运行洞察\n\n- 每冲次电流冲击尖峰是模具崩刃的先导特征。\n\n## 维护动作\n\n- 修边模刃口常规修磨周期 3 个月,上次修磨已记录。\n",
        "hydraulic": "# hydraulic 运行记忆\n\n## 运行洞察\n\n- 油温缓升伴随压力波动,多为冷却器效率下降。\n\n## 数据质量\n\n- 建议对油温趋势窗口提高 persist 要求以避免误报。\n",
    }
    content = mem.get(asset_id)
    if content:
        state.store.write_memory_md(asset_id, content)

    if asset_id != "press_op20":
        return
    claims_path = state.store.asset_dir(asset_id) / "memory_claims.jsonl"
    conflicts_path = state.store.asset_dir(asset_id) / "memory_conflicts.jsonl"
    now_iso = datetime.now(UTC).isoformat(timespec="seconds")
    # v2 ledger spelling — the SAME shape MemoryService.record_claims writes
    # (0.6.0 schema unification): the HMI reads one shape, not two.
    claims = [
        {"id": "c1", "heading": "滑块振动均值稳定在 2.3~2.7 区间",
         "text": "滑块振动均值稳定在 2.3~2.7 区间",
         "created_at": now_iso, "source_window": "learn", "status": "active"},
        {"id": "c2", "heading": "导轨润滑后振动应低于 2.2",
         "text": "导轨润滑后振动应低于 2.2",
         "created_at": now_iso, "source_window": "feedback", "status": "stale"},
    ]
    conflicts = [
        {"id": "f1", "heading": "导轨润滑后振动应低于 2.2",
         "old": "c2", "new": "当前振动均值高于该声明值",
         "created_at": now_iso},
    ]
    for path, rows in ((claims_path, claims), (conflicts_path, conflicts)):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")