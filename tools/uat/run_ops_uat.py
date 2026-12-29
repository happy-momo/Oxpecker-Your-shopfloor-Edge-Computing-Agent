"""Self-contained UAT runner for the four product-gap journeys (W1–W4).

Boots an ISOLATED demo stack (press-line simulator + FastAPI web + built SPA)
on random free ports and drives the REAL production UI with Playwright:

  W1 quality baseline — vote on a triage card, then read the numbers back on
     the Settings 定位质量 panel (cards / honest refusals / useful rate).
  W2 self-monitoring — a real disk-budget breach fires a REAL self alert
     through the scheduler's SelfMonitor; the operator sees it in the Alerts
     center (self chip, friendly name, NO triage button), acks it, and the
     fleet sweep must NOT clear agent incidents. A notification channel
     subscribes the "self" subject + _system pseudo-asset through the UI.
  W3 knowledge backup — export the bundle via the download button, wipe the
     learned knowledge on disk (the dead-box scenario), import + replace
     restore with the double confirmation, and verify the Knowledge tab
     renders the restored MEMORY again.
  W4 upgrade/rollback — inject v1-spelled ledger rows into the exported
     bundle (an old-version backup), restore onto the live box, and verify
     the read path renders one v2 spelling (the cross-version drill through
     the same UI the operator uses).

Usage:
    python tools/uat/run_ops_uat.py [--keep] [--artifacts DIR]

Prereqs: `pip install -e ".[dev]"` + `pip install playwright httpx` +
`playwright install chromium` + `cd hmi && npm run build`.
Exit code 0 = all hard assertions passed.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools" / "uat"))

from run_triage_uat import (  # noqa: E402 — shared boot/teardown helpers
    check, free_port, terminate, wait_ready, HARD, SOFT,
)

PIN = "246810"
ASSET = "robot_out"          # OP60 — overheat fault 301 drives temp ≈94 > crit 90
MARKER = "UAT-RESTORE-9f3k"
V1_HEADING = "UAT-V1-claim-77q"


def write_config(tmp: Path, web_port: int, sim_port: int) -> Path:
    cfg = json.loads((ROOT / "config.demo.json").read_text(encoding="utf-8"))
    cfg["workspace"] = str(tmp / "ws")
    cfg["hmi_host"] = "127.0.0.1"
    cfg["hmi_port"] = web_port
    cfg["hmi_pin"] = PIN
    # W2 knobs ON: the runner pads the knowledge ledger past the 1MB budget
    # after boot — snapshot pruning cannot recover knowledge-dominated bytes,
    # so the real SelfMonitor fires the disk self alert (and never deletes
    # the learned knowledge). 60s self-check interval is what Settings shows.
    cfg["workspace_budget_mb"] = 1
    cfg["selfcheck_interval_s"] = 60
    for s in cfg["sources"]:
        s["url"] = f"opc.tcp://127.0.0.1:{sim_port}"
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def main() -> int:
    import shutil
    import tempfile

    from playwright.sync_api import sync_playwright

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--artifacts", default="")
    args = ap.parse_args()

    # ABSOLUTE artifacts dir: build_state resolves a relative config workspace
    # against the config file's directory, so a relative path here would nest
    # the workspace twice and desync the W3 on-disk wipe from the live server.
    tmp = (Path(args.artifacts) if args.artifacts else Path(
        tempfile.mkdtemp(prefix="oxpecker-ops-uat-"))).resolve()
    tmp.mkdir(parents=True, exist_ok=True)
    shots = tmp / "shots"
    shots.mkdir(exist_ok=True)
    print(f"[uat] artifacts: {tmp}", flush=True)

    if not (ROOT / "hmi" / "dist" / "index.html").exists():
        print("[uat] hmi/dist missing — run `cd hmi && npm run build` first")
        return 2

    web_port, sim_port = free_port(), free_port()
    base = f"http://127.0.0.1:{web_port}"
    api = base + "/api"
    cfg_path = write_config(tmp, web_port, sim_port)
    sim_log, web_log = tmp / "sim.log", tmp / "web.log"
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    # webhook URLs are vault-encrypted — the notification channel journey
    # needs a real credential store, so provision a throwaway Fernet key
    from cryptography.fernet import Fernet
    env["OXPECKER_CREDENTIAL_KEY"] = Fernet.generate_key().decode("ascii")
    procs: list[subprocess.Popen] = []
    t_start = time.time()

    def spawn(argv: list[str], log: Path) -> subprocess.Popen:
        kw: dict[str, Any] = {}
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
        with log.open("w", encoding="utf-8") as fh:
            p = subprocess.Popen(argv, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT,
                                 env=env, **kw)
        procs.append(p)
        return p

    browser = None
    try:
        sim = spawn([sys.executable, "-m", "simulation.pressline",
                     "--port", str(sim_port), "--scenario", "healthy", "--seed", "42"],
                    sim_log)
        web = spawn([sys.executable, "-m", "oxpecker.cli", "web", str(cfg_path)],
                    web_log)
        wait_ready(base + "/api/health", web, web_log)
        _wait_sim_and_inject(sim, sim_port, sim_log)
        print(f"[uat] stack up (web={web_port} sim={sim_port}), fault injected",
              flush=True)

        headers = _login(api)
        _wait_alert(api, headers)
        _wait_card_hit(api, headers)
        _seed_memory(tmp / "ws", api, headers)
        _fatten_workspace(tmp / "ws", api, headers)
        _wait_self_alert(api, headers)

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            _journey(browser, base, api, headers, tmp, shots)
            browser.close()
            browser = None
    except Exception as exc:  # noqa: BLE001 — any boot/journey failure is a UAT failure
        HARD.append(f"runner: {type(exc).__name__}: {exc}")
        print(f"[uat] RUNNER FAILURE: {exc}", flush=True)
        if browser is not None:
            try:
                for pg in browser.contexts[0].pages:
                    pg.screenshot(path=str(shots / "failure.png"))
            except Exception:  # noqa: BLE001 — best-effort evidence
                pass
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass
    finally:
        for p in reversed(procs):
            terminate(p)

    print("=" * 60, flush=True)
    print(f"[uat] elapsed {time.time() - t_start:.0f}s | artifacts {tmp}", flush=True)
    if SOFT:
        print("[uat] soft warnings:", SOFT, flush=True)
    if HARD:
        print("UAT FAILURES:", HARD, flush=True)
        return 1
    print("UAT ALL PASS", flush=True)
    if not args.keep and not args.artifacts:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


# --------------------------------------------------------------------------- #
# boot helpers
# --------------------------------------------------------------------------- #
def _wait_sim_and_inject(sim: subprocess.Popen, sim_port: int, log: Path) -> None:
    from run_triage_uat import inject_overheat
    t0 = time.time()
    while True:
        if sim.poll() is not None:
            raise RuntimeError("simulator exited:\n"
                               + log.read_text(encoding="utf-8", errors="replace")[-2000:])
        try:
            inject_overheat(sim_port)
            return
        except Exception:  # noqa: BLE001 — connection refused until ready
            if time.time() - t0 > 60:
                raise
            time.sleep(1)


def _login(api: str) -> dict[str, str]:
    import httpx
    r = httpx.post(api + "/auth/pin", json={"pin": PIN}, timeout=15)
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['data']['token']}"}


def _wait_alert(api: str, headers: dict[str, str], timeout_s: float = 150) -> None:
    import httpx
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        r = httpx.get(f"{api}/assets/{ASSET}/alerts", headers=headers, timeout=15)
        if [a for a in r.json().get("data", []) if not a.get("acked")]:
            return
        time.sleep(3)
    raise RuntimeError(f"no {ASSET} alert within {timeout_s}s")


def _wait_card_hit(api: str, headers: dict[str, str], timeout_s: float = 120) -> None:
    import httpx
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        r = httpx.post(f"{api}/assets/{ASSET}/triage",
                       json={"alert_ts": None, "lang": "zh"},
                       headers=headers, timeout=60).json()
        cands = (r.get("data") or {}).get("candidates") or []
        if cands and cands[0].get("metric") == "temp":
            return
        time.sleep(5)
    raise RuntimeError("temp never became top triage candidate")


def _seed_memory(ws: Path, api: str, headers: dict[str, str]) -> None:
    """Stand in for accumulated learning: the demo box has not run its learn
    cron yet, so MEMORY.md is written directly (same on-disk shape the
    learner produces) — the W3 export/wipe/restore journey needs real
    learned knowledge to carry."""
    import httpx
    body = (f"# {MARKER}\n\nUAT 恢复验证专用记忆。\n\n"
            "## 液压站压力经验\n\n压力波动与油温相关；升温后先查冷却回路。\n")
    for rel in ("MEMORY.md", "memory/MEMORY.md"):
        p = ws / "assets" / ASSET / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    k = httpx.get(f"{api}/assets/{ASSET}/knowledge", headers=headers,
                  timeout=15).json()["data"]
    if MARKER not in (k.get("memory_md") or ""):
        raise RuntimeError("seeded MEMORY not visible on the read path")


def _fatten_workspace(ws: Path, api: str, headers: dict[str, str]) -> None:
    """Simulate an outgrown knowledge base: the budget sweep prunes facts
    (snapshots) round-robin but NEVER touches learned knowledge — padding the
    MEMORY ledger past the budget is the honest "knowledge dominates the
    disk" breach that must raise a self alert instead of deleting value."""
    import httpx
    mem = ws / "assets" / "hydraulic" / "MEMORY.md"
    mem.parent.mkdir(parents=True, exist_ok=True)
    with mem.open("a", encoding="utf-8") as fh:
        fh.write("\n\n## UAT dense history\n")
        fh.write(("pressure trace note 0123456789abcdef " * 32 + "\n") * 1200)
    r = httpx.get(f"{api}/stats", headers=headers, timeout=30).json()
    used = ((r.get("data") or {}).get("storage") or {}).get("workspace_bytes", 0)
    print(f"[uat] workspace fattened to {used / 1048576:.2f}MB (budget 1MB)",
          flush=True)
    if used <= 1048576:
        raise RuntimeError("knowledge padding did not push workspace over budget")


def _wait_self_alert(api: str, headers: dict[str, str], timeout_s: float = 180) -> dict:
    """The 1MB budget vs the fattened workspace: the scheduler's SelfMonitor
    sweep prunes old snapshots, stays over, fires the disk self alert."""
    import httpx
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        r = httpx.get(f"{api}/self/alerts", headers=headers, timeout=15)
        rows = r.json().get("data", [])
        if rows:
            print("[uat] self alert:", rows[0].get("dedup_key"), flush=True)
            return rows[0]
        time.sleep(3)
    raise RuntimeError("no self alert within timeout (budget sweep never fired?)")


def _panel(p, title: str):
    return p.locator("section.op", has=p.locator(".op-title", has_text=title)).first


# --------------------------------------------------------------------------- #
# the operator journeys
# --------------------------------------------------------------------------- #
def _journey(browser, base: str, api: str, headers: dict[str, str],
             tmp: Path, shots: Path) -> None:
    import httpx

    def shot(p, name: str) -> None:
        p.screenshot(path=str(shots / f"{name}.png"))

    ctx = browser.new_context(viewport={"width": 1600, "height": 1000},
                              locale="zh-CN", accept_downloads=True)
    ctx.add_init_script(
        "localStorage.setItem('ea_locale','zh-CN');"
        "localStorage.setItem('ea_alert_asset','');"
        "localStorage.setItem('ea_alert_sev','');"
        "localStorage.setItem('ea_alert_acked','open');")
    p = ctx.new_page()
    errs: list[str] = []
    p.on("pageerror", lambda e: errs.append(str(e)))

    # -- 0. PIN login on the production build --
    p.goto(base + "/dist/", wait_until="load")
    pin = p.locator(".pin-dialog input")
    pin.wait_for(state="visible", timeout=15000)
    pin.fill(PIN)
    p.locator(".pin-btn-primary").click()
    p.wait_for_timeout(2500)
    check("pin login", p.locator(".pin-dialog").count() == 0)

    # == W1: vote on a card, then read the baseline numbers on Settings ========
    p.goto(base + "/dist/alerts", wait_until="load")
    p.locator(".al-row").first.wait_for(state="visible", timeout=20000)
    row = p.locator(".al-row", has_text="OP60").first
    row.locator(".al-triage").click()
    p.locator(".td-panel").wait_for(state="visible", timeout=10000)
    p.locator(".td-panel .td-state").wait_for(state="detached", timeout=30000)
    p.locator(".td-vote-btn", has_text="有用").first.click()
    p.locator(".td-voted").wait_for(state="visible", timeout=10000)
    check("W1 vote recorded inline", p.locator(".td-voted").inner_text() != "")
    p.locator(".td-x").last.click()
    p.locator(".td-panel").wait_for(state="detached", timeout=5000)

    p.goto(base + "/dist/settings", wait_until="load")
    tq = _panel(p, "定位质量")
    tq.wait_for(state="visible", timeout=20000)
    # /api/stats is the slow read — wait for the numbers to land
    p.wait_for_function(
        "() => {const el=[...document.querySelectorAll('section.op')]"
        ".find(s=>s.querySelector('.op-title')?.textContent.includes('定位质量'));"
        "return el && !el.textContent.includes('有用 0 / 投票 0');}", timeout=30000)
    tq_text = tq.inner_text()
    check("W1 useful votes counted", "有用 1 / 投票 1" in tq_text, tq_text[:200])
    check("W1 useful rate rendered", "100%" in tq_text)
    check("W1 cards delivered", "交付" in tq_text)
    check("W1 honest-refusal cell", "诚实拒答" in tq_text)
    shot(p, "w1_quality_panel")

    # == W2: budget/selfcheck cells + the self alert in the Alerts center ======
    st = _panel(p, "运行统计")
    st.wait_for(state="visible", timeout=20000)
    # /api/stats is the slow read — wait for the budget cell to land
    p.wait_for_function(
        "() => {const el=[...document.querySelectorAll('section.op')]"
        ".find(s=>s.querySelector('.op-title')?.textContent.includes('运行统计'));"
        "return el && el.textContent.includes('预算占用');}", timeout=30000)
    st_text = st.inner_text()
    check("W2 budget usage rendered", "预算占用" in st_text and "/ 1MB" in st_text,
          st_text[:300])
    check("W2 selfcheck interval rendered", "每 60s 自检" in st_text)
    shot(p, "w2_stats_cells")

    # notification channel: subscribe the self subject + _system pseudo-asset
    # (both ConfigurationManager and NotificationManager use .cm-* classes —
    # scope to the notification panel so the right "add" button is clicked)
    nm = _panel(p, "告警通知")
    nm.scroll_into_view_if_needed()
    nm.locator(".cm-toolbar .cm-primary").click()
    dlg = p.locator(".cm-dialog").first
    dlg.wait_for(state="visible", timeout=8000)
    dlg.locator('input[placeholder="nightshift"]').fill("uatself")
    dlg.locator("fieldset").nth(0).locator("input").nth(1).fill("UAT 自身告警通道")
    dlg.locator('input[type="password"]').fill("http://127.0.0.1:9/uat-hook")
    dlg.locator(".nm-chip", has_text="Oxpecker 自身").click()
    dlg.locator(".nm-chip").filter(has_text="self").last.click()
    dlg.locator('button[type="submit"]').click()
    p.locator(".cm-dialog").first.wait_for(state="detached", timeout=15000)
    view = httpx.get(f"{api}/notifications", headers=headers, timeout=15).json()["data"]
    chans = view["channels"]
    check("W2 credential store ready", view.get("credential_store_available") is True)
    uat_ch = next((c for c in chans if c["id"] == "uatself"), None)
    check("W2 channel created via UI", uat_ch is not None)
    check("W2 channel opted into self", bool(uat_ch)
          and "self" in uat_ch["subjects"] and "_system" in uat_ch["assets"],
          str(uat_ch))
    shot(p, "w2_notification_channel")

    # the self alert row: friendly name, self label, NO triage action
    p.goto(base + "/dist/alerts", wait_until="load")
    p.locator(".al-row").first.wait_for(state="visible", timeout=20000)
    self_row = p.locator(".al-row", has_text="Oxpecker 自身").first
    check("W2 self row visible", self_row.count() > 0)
    check("W2 self severity label", "自身告警" in self_row.inner_text())
    check("W2 no triage on self row", self_row.locator(".al-triage").count() == 0)
    self_chip = p.locator(".al-chip", has_text="自身告警")
    check("W2 self chip present", self_chip.count() == 1)
    shot(p, "w2_self_alert_row")

    # fleet sweep must NOT clear agent incidents (deliberate handling only)
    p.locator(".al-bulk-fleet").click()
    ad = p.locator(".ad")
    ad.wait_for(state="visible", timeout=8000)
    ad.locator(".ad-op").fill("UAT 操作工")
    ad.locator(".ad-btn-primary").click()
    p.wait_for_timeout(2000)
    p.reload(wait_until="load")
    p.locator(".al-row").first.wait_for(state="visible", timeout=20000)
    check("W2 fleet ack leaves self alert open",
          p.locator(".al-row", has_text="Oxpecker 自身").count() > 0)

    # ack the self alert through its own dialog
    self_row = p.locator(".al-row", has_text="Oxpecker 自身").first
    self_row.locator(".al-ack").click()
    ad = p.locator(".ad")
    ad.wait_for(state="visible", timeout=8000)
    ad.locator(".ad-op").fill("UAT 操作工")
    ad.locator(".ad-note").fill("磁盘预算过低是 UAT 故意配置，已确认。")
    ad.locator(".ad-btn-primary").click()
    p.wait_for_timeout(2000)
    self_left = httpx.get(f"{api}/self/alerts", headers=headers, timeout=15).json()["data"]
    check("W2 self alert acked via UI", not self_left, str(self_left)[:200])
    shot(p, "w2_self_acked")

    # == W3: export → wipe → import + replace restore → Knowledge tab ==========
    p.goto(base + "/dist/settings", wait_until="load")
    kb = _panel(p, "知识备份与恢复")
    kb.wait_for(state="visible", timeout=20000)
    with p.expect_download(timeout=30000) as dl:
        kb.locator("button", has_text="导出知识包").click()
    download = dl.value
    bundle_path = tmp / "knowledge-bundle.json"
    download.save_as(str(bundle_path))
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    check("W3 download filename", download.suggested_filename == "oxpecker-knowledge.json",
          download.suggested_filename)
    check("W3 bundle format", bundle.get("format") == "oxpecker-knowledge-backup")
    check("W3 bundle carries knowledge", bool(bundle.get("assets", {}).get(ASSET, {})
                                               .get("memory_md")))
    shot(p, "w3_kb_panel")

    # the dead-box scenario: learned knowledge wiped on disk (sizes change so
    # the store's read cache cannot serve stale content)
    ws = tmp / "ws" / "assets" / ASSET
    marker_mem = f"# {MARKER}\n\nUAT 恢复验证专用记忆。\n"
    (ws / "MEMORY.md").write_text("# wiped-by-uat", encoding="utf-8")
    (ws / "memory" / "MEMORY.md").write_text("# wiped-by-uat", encoding="utf-8")
    k = httpx.get(f"{api}/assets/{ASSET}/knowledge", headers=headers, timeout=15).json()["data"]
    check("W3 knowledge really wiped", MARKER not in k["memory_md"]
          and "wiped-by-uat" in k["memory_md"])

    # import + replace with the double confirmation (signature + confirm word)
    kb.locator(".kb-file").set_input_files(str(bundle_path))
    p.locator(".kb-picked").wait_for(state="visible", timeout=8000)
    check("W3 picked file shown", "knowledge-bundle.json" in kb.inner_text())
    kb.locator('.kb-mode input[value="replace"]').check()
    kb.locator(".kb-form .sec-input").nth(0).fill("UAT 操作工")
    kb.locator(".kb-form .sec-input").nth(1).fill("wrong-word")
    kb.locator("button", has_text="执行恢复").click()
    err = kb.locator(".sec-error")
    err.wait_for(state="visible", timeout=8000)
    check("W3 wrong confirm word refused", "确认词不匹配" in err.inner_text(),
          err.inner_text())
    shot(p, "w3_confirm_guard")
    kb.locator(".kb-form .sec-input").nth(1).fill("覆盖恢复")
    kb.locator("button", has_text="执行恢复").click()
    p.locator(".kb-ok").wait_for(state="visible", timeout=20000)
    check("W3 restore success message", "已恢复" in p.locator(".kb-ok").inner_text())
    k = httpx.get(f"{api}/assets/{ASSET}/knowledge", headers=headers, timeout=15).json()["data"]
    check("W3 knowledge restored on disk", bool(k["memory_md"])
          and "wiped-by-uat" not in k["memory_md"])
    restored_memory = k["memory_md"]
    shot(p, "w3_restored")

    # the Knowledge tab renders the restored MEMORY (the operator-visible proof)
    p.goto(base + f"/dist/asset/{ASSET}", wait_until="load")
    p.locator('[data-tab-key="knowledge"]').click()
    p.locator(".tk").wait_for(state="visible", timeout=15000)
    p.wait_for_timeout(1200)
    tk_text = p.locator(".tk").inner_text()
    check("W3 knowledge tab shows restored memory",
          restored_memory.splitlines()[0].lstrip("# ").strip()[:20] in tk_text
          and "wiped-by-uat" not in tk_text, tk_text[:200])
    shot(p, "w3_knowledge_tab")

    # == W4: an OLD-version bundle (v1 rows) restored onto the live box ========
    old_bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    rec = old_bundle["assets"][ASSET]
    rec["memory_md"] = marker_mem
    rec["memory_authoritative"] = marker_mem
    rec["claims"] = [
        # authentic v1 demo spelling — the pre-0.11 producer
        {"claim_id": "uat-v1", "claim": V1_HEADING, "reason": "旧版本证据",
         "ts": "2026-09-01T00:00:00+00:00", "source": "old-box"},
        # v2 spelling — mixed rows inside one bundle must land as one shape
        {"id": "uat-v2", "heading": "UAT-V2-claim", "text": "新版本证据",
         "created_at": "2026-11-01T00:00:00+00:00",
         "source_window": "w1", "status": "active"},
    ]
    old_path = tmp / "old-version-bundle.json"
    old_path.write_text(json.dumps(old_bundle, ensure_ascii=False), encoding="utf-8")

    p.goto(base + "/dist/settings", wait_until="load")
    kb = _panel(p, "知识备份与恢复")
    kb.wait_for(state="visible", timeout=20000)
    kb.locator(".kb-file").set_input_files(str(old_path))
    p.locator(".kb-picked").wait_for(state="visible", timeout=8000)
    kb.locator('.kb-mode input[value="replace"]').check()
    kb.locator(".kb-form .sec-input").nth(0).fill("UAT 操作工")
    kb.locator(".kb-form .sec-input").nth(1).fill("覆盖恢复")
    kb.locator("button", has_text="执行恢复").click()
    p.locator(".kb-ok").wait_for(state="visible", timeout=20000)
    k = httpx.get(f"{api}/assets/{ASSET}/knowledge", headers=headers, timeout=15).json()["data"]
    check("W4 old-bundle memory restored", MARKER in k["memory_md"])
    headings = [c.get("heading") for c in k["claims"]]
    check("W4 v1 claim normalized to v2", V1_HEADING in headings, str(headings)[:200])
    check("W4 v2 claim passes through", "UAT-V2-claim" in headings)
    check("W4 one spelling on the read path",
          all("claim" not in c and "ts" not in c for c in k["claims"]))

    p.goto(base + f"/dist/asset/{ASSET}", wait_until="load")
    p.locator('[data-tab-key="knowledge"]').click()
    p.locator(".tk").wait_for(state="visible", timeout=15000)
    p.wait_for_timeout(1200)
    tk_text = p.locator(".tk").inner_text()
    check("W4 knowledge tab shows rolled-back memory", MARKER in tk_text)
    check("W4 normalized claim rendered", V1_HEADING in tk_text)
    shot(p, "w4_rollback_knowledge")

    check("zero JS page errors", not errs, "; ".join(errs[:5]))
    ctx.close()


if __name__ == "__main__":
    sys.exit(main())