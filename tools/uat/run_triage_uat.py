"""Self-contained UAT runner for the triage-card operator journey.

Boots an ISOLATED demo stack (press-line simulator + FastAPI web + built SPA)
on random free ports, drives the real UI with Playwright, and tears everything
down — no external services, no fixed ports, no leftover processes. Faults are
INJECTED through the writable LineControl nodes (the same path the HMI fault
panel uses), so a critical alert lands within the first monitor tick instead
of waiting ~4 minutes for the story wear ramp.

Usage:
    python tools/uat/run_triage_uat.py [--keep] [--artifacts DIR]

Prereqs: `pip install -e ".[dev]"` + `pip install playwright httpx` +
`playwright install chromium` + `cd hmi && npm run build`.
Exit code 0 = all hard assertions passed; soft (timing-dependent) assertions
warn but never fail the gate.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

PIN = "246810"
ASSET = "robot_out"          # OP60 — overheat fault 301 drives temp ≈94 > crit 90
METRIC = "temp"
NOTE = "伺服温度偏高：检查了散热风道积尘并清理滤网，温度随后回落。"

HARD: list[str] = []
SOFT: list[str] = []


def check(name: str, cond: bool, detail: str = "", *, soft: bool = False) -> None:
    tag = "PASS " if cond else ("SOFT-FAIL " if soft else "FAIL ")
    print(tag + name + (" | " + detail if detail else ""), flush=True)
    if not cond:
        (SOFT if soft else HARD).append(name)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_ready(url: str, proc: subprocess.Popen, log: Path,
               timeout_s: float = 90.0) -> None:
    """Poll the readiness endpoint; a dead child fails fast with its log tail."""
    import httpx
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        if proc.poll() is not None:
            tail = log.read_text(encoding="utf-8", errors="replace")[-2000:]
            raise RuntimeError(f"service exited (rc={proc.returncode}):\n{tail}")
        try:
            if httpx.get(url, timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise RuntimeError(f"{url} not ready within {timeout_s}s")


def write_config(tmp: Path, web_port: int, sim_port: int) -> Path:
    cfg = json.loads((ROOT / "config.demo.json").read_text(encoding="utf-8"))
    cfg["workspace"] = str(tmp / "ws")
    cfg["hmi_host"] = "127.0.0.1"
    cfg["hmi_port"] = web_port
    cfg["hmi_pin"] = PIN
    # healthy scenario: a clean line until WE inject — deterministic UAT start
    for s in cfg["sources"]:
        s["url"] = f"opc.tcp://127.0.0.1:{sim_port}"
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def inject_overheat(sim_port: int) -> None:
    """Drive the REAL writable LineControl nodes (same path as the HMI panel)."""
    from asyncua import Client, ua

    from simulation.pressline.server import control_node_id

    # Windows: the OPC UA client needs the Selector loop, Playwright's driver
    # subprocess needs the default Proactor loop — the policy is process-wide,
    # so switch for the injection only and restore it right after.
    async def run() -> None:
        async with Client(url=f"opc.tcp://127.0.0.1:{sim_port}") as c:
            asset = c.get_node(control_node_id("InjectAsset"))
            await asset.write_value(ua.Variant(ASSET, ua.VariantType.String))
            fault = c.get_node(control_node_id("InjectFault"))
            await fault.write_value(ua.Variant(301, ua.VariantType.Int32))

    if sys.platform == "win32":
        prev = asyncio.get_event_loop_policy()
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        try:
            asyncio.run(run())
        finally:
            asyncio.set_event_loop_policy(prev)
    else:
        asyncio.run(run())


def terminate(proc: subprocess.Popen) -> None:
    """Stop a child and its whole tree (uvicorn may spawn workers)."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=30)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--keep", action="store_true",
                    help="keep the scratch dir (config/workspace/logs) for debugging")
    ap.add_argument("--artifacts", default="",
                    help="output dir (default: a fresh scratch dir)")
    args = ap.parse_args()

    import shutil
    import tempfile

    from playwright.sync_api import sync_playwright

    tmp = Path(args.artifacts) if args.artifacts else Path(
        tempfile.mkdtemp(prefix="oxpecker-uat-"))
    tmp.mkdir(parents=True, exist_ok=True)
    shots = tmp / "shots"
    shots.mkdir(exist_ok=True)
    print(f"[uat] artifacts: {tmp}", flush=True)

    dist = ROOT / "hmi" / "dist" / "index.html"
    if not dist.exists():
        print("[uat] hmi/dist missing — run `cd hmi && npm run build` first")
        return 2

    web_port, sim_port = free_port(), free_port()
    base = f"http://127.0.0.1:{web_port}"
    api = base + "/api"
    cfg_path = write_config(tmp, web_port, sim_port)
    sim_log, web_log = tmp / "sim.log", tmp / "web.log"
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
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
        # sim readiness: retry the real OPC UA write until the server accepts it
        t0 = time.time()
        while True:
            if sim.poll() is not None:
                raise RuntimeError("simulator exited:\n"
                                   + sim_log.read_text(encoding="utf-8",
                                                       errors="replace")[-2000:])
            try:
                inject_overheat(sim_port)
                break
            except Exception:  # noqa: BLE001 — connection refused until ready
                if time.time() - t0 > 60:
                    raise
                time.sleep(1)
        print(f"[uat] stack up (web={web_port} sim={sim_port}), fault injected",
              flush=True)

        headers = _login(api)
        alert = _wait_alert(api, headers)
        print("[uat] alert:", alert["subject"], "|",
              alert.get("headline", "")[:80], flush=True)
        _wait_card_hit(api, headers)

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            _journey(browser, base, api, headers, shots)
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
            except Exception:  # noqa: BLE001 — sync playwright stops with the ctx
                pass
    finally:
        for p in reversed(procs):
            terminate(p)

    print("=" * 60, flush=True)
    print(f"[uat] elapsed {time.time() - t_start:.0f}s | artifacts {tmp}", flush=True)
    if SOFT:
        print("[uat] soft warnings (timing-dependent, not gating):", SOFT, flush=True)
    if HARD:
        print("UAT FAILURES:", HARD, flush=True)
        return 1
    print("UAT ALL PASS", flush=True)
    if not args.keep and not args.artifacts:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


# --------------------------------------------------------------------------- #
# API polling helpers (httpx — same endpoints the UI uses)
# --------------------------------------------------------------------------- #
def _login(api: str) -> dict[str, str]:
    import httpx
    r = httpx.post(api + "/auth/pin", json={"pin": PIN}, timeout=15)
    r.raise_for_status()
    body = r.json()
    token = body.get("data", {}).get("token") or body.get("token")
    if not token:
        raise RuntimeError(f"pin exchange shape unexpected: {body}")
    return {"Authorization": f"Bearer {token}"}


def _wait_alert(api: str, headers: dict[str, str],
                timeout_s: float = 150) -> dict:
    """Injected overheat: temp ≈94 > crit 90 with persist=3 s — the FIRST
    monitor tick (30 s) already carries a full critical window."""
    import httpx
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        r = httpx.get(f"{api}/assets/{ASSET}/alerts", headers=headers, timeout=15)
        live = [a for a in r.json().get("data", []) if not a.get("acked")]
        if live:
            return live[0]
        time.sleep(3)
    raise RuntimeError(f"no {ASSET} alert within {timeout_s}s (injection failed?)")


def _wait_card_hit(api: str, headers: dict[str, str],
                   timeout_s: float = 120) -> None:
    import httpx
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        r = httpx.post(f"{api}/assets/{ASSET}/triage",
                       json={"alert_ts": None, "lang": "zh"},
                       headers=headers, timeout=60).json()
        cands = (r.get("data") or {}).get("candidates") or []
        if cands and cands[0].get("metric") == METRIC:
            return
        time.sleep(5)
    raise RuntimeError(f"{METRIC} never became top candidate within {timeout_s}s")


# --------------------------------------------------------------------------- #
# the operator journey (ported from the session UAT that found the TDZ and
# scrollbar-gutter defects — selectors verified against the production build)
# --------------------------------------------------------------------------- #
def _journey(browser, base: str, api: str, headers: dict[str, str],
             shots: Path) -> None:
    import httpx

    def shot(p, name: str) -> None:
        p.screenshot(path=str(shots / f"{name}.png"))

    def open_card(p) -> None:
        p.locator(".td-panel").wait_for(state="visible", timeout=10000)
        p.locator(".td-panel .td-state").wait_for(state="detached", timeout=30000)
        p.locator(".td-sec").first.wait_for(state="visible", timeout=10000)
        p.wait_for_timeout(400)

    ctx = browser.new_context(viewport={"width": 1600, "height": 1000},
                              locale="zh-CN")
    ctx.add_init_script(
        "localStorage.setItem('ea_locale','zh-CN');"
        "localStorage.setItem('ea_alert_asset','');"
        "localStorage.setItem('ea_alert_sev','');"
        "localStorage.setItem('ea_alert_acked','open');")
    p = ctx.new_page()
    errs: list[str] = []
    p.on("pageerror", lambda e: errs.append(str(e)))

    # -- 1. PIN login on the production build --
    p.goto(base + "/dist/", wait_until="load")
    pin = p.locator(".pin-dialog input")
    pin.wait_for(state="visible", timeout=15000)
    pin.fill(PIN)
    p.locator(".pin-btn-primary").click()
    p.wait_for_timeout(2500)
    check("pin login", p.locator(".pin-dialog").count() == 0)
    shot(p, "01_overview_after_pin")

    # -- 2. alerts center: the 快速定位 action on every row --
    p.goto(base + "/dist/alerts", wait_until="load")
    p.locator(".al-row").first.wait_for(state="visible", timeout=20000)
    rows = p.locator(".al-row").count()
    tri_btns = p.locator(".al-triage").count()
    check("triage button on every row", rows > 0 and tri_btns == rows,
          f"rows={rows} triage={tri_btns}")
    btn_text = p.locator(".al-triage").first.inner_text()
    check("zh button label", btn_text == "快速定位", btn_text)
    shot(p, "02_alerts_rows")

    # -- 3. open the card for the injected OP60 overheat alert --
    target = p.locator(".al-row", has_text="OP60").first
    check("robot_out row visible", target.count() > 0)
    target.locator(".al-triage").click()
    open_card(p)
    panel_text = p.locator(".td-panel").inner_text()
    check("card eyebrow", "快速定位" in panel_text)
    check("card headline carried", "OP60" in p.locator(".td-title").inner_text(),
          p.locator(".td-title").inner_text())
    causes = p.locator(".td-cause")
    check("ranked candidates present", causes.count() >= 1, f"n={causes.count()}")
    top = causes.first.inner_text().replace("\n", " | ")
    print("top candidate:", top[:160], flush=True)
    check("top candidate cites temp", "temp" in top)
    check("band citation rendered", "警告上限" in top or "严重上限" in top)
    # timing-dependent: demo-seeded history may or may not yield chronic chips
    check("chronic chips present", p.locator(".td-chip").count() >= 1, soft=True)
    check("interpretation section", "解读" in panel_text or "建议" in panel_text)
    check("provenance (mock provider)", "mock" in panel_text)
    check("vote footer", p.locator(".td-vote-btn").count() == 2)
    shot(p, "03_triage_card_zh")
    box = p.locator(".td-panel").bounding_box()
    check("drawer width 440 on desktop", box and abs(box["width"] - 440) < 2,
          str(box))

    # -- 4. zero-burden vote (no signature required) --
    p.locator(".td-vote-btn", has_text="有用").first.click()
    p.locator(".td-voted").wait_for(state="visible", timeout=10000)
    check("vote recorded inline", p.locator(".td-voted").inner_text() != "")
    check("vote buttons disabled after voting",
          p.locator(".td-vote-btn:disabled").count() == 2)
    fb = httpx.get(f"{api}/assets/{ASSET}/feedback", headers=headers,
                   timeout=15).json()["data"]
    votes = [f for f in fb if f.get("kind") == "triage_vote"]
    check("vote landed in feedback ledger", len(votes) >= 1)
    rl = httpx.get(f"{api}/assets/{ASSET}/runlog", headers=headers,
                   timeout=15).json()["data"]["rows"]
    check("vote audited", any(e["kind"] == "triage_vote" for e in rl))
    check("triage audited", any(e["kind"] == "triage" and e["outcome"] == "ok"
                                for e in rl))
    shot(p, "04_vote_recorded")

    # -- 5. close, ack with a handling note (the zero-burden loop's raw input) --
    p.locator(".td-x").last.click()
    p.locator(".td-panel").wait_for(state="detached", timeout=5000)
    target.locator(".al-ack").click()
    dlg = p.locator(".ad")
    dlg.wait_for(state="visible", timeout=8000)
    dlg.locator(".ad-op").fill("UAT 操作工")
    dlg.locator(".ad-note").fill(NOTE)
    shot(p, "05_ack_dialog_note")
    dlg.locator(".ad-btn-primary").click()
    p.locator(".th-msg").last.wait_for(state="visible", timeout=15000)
    p.wait_for_timeout(1500)

    # -- 6. re-open the card on the ACKED row → experience resurfaces --
    p.locator(".al-sel").nth(1).click()
    p.locator(".al-pop-item").last.click()   # ACKED_OPTS: open/acked/all
    p.wait_for_timeout(800)
    acked_row = p.locator(".al-row", has_text="OP60").first
    check("acked row keeps triage action",
          acked_row.locator(".al-triage").count() == 1)
    acked_row.locator(".al-triage").click()
    open_card(p)
    exp_notes = p.locator(".td-exp").all_inner_texts()
    check("ack note resurfaces as experience",
          any("散热风道" in t for t in exp_notes),
          " || ".join(t.replace("\n", " ")[:100] for t in exp_notes))
    check("experience attributed to ack",
          any("来自告警备注" in t for t in exp_notes))
    shot(p, "06_experience_loop")

    # -- 7. English sweep (close the drawer first — the modal overlay blocks
    #       the rail's locale switch) --
    p.locator(".td-x").last.click()
    p.locator(".td-panel").wait_for(state="detached", timeout=5000)
    p.locator(".locale-switch").click()
    p.wait_for_timeout(600)
    acked_row.locator(".al-triage").click()   # re-open → fresh lang=en request
    open_card(p)
    en_text = p.locator(".td-panel").inner_text()
    check("en chrome: causes", "Most likely causes" in en_text)
    check("en chrome: experience", "Similar past cases" in en_text)
    check("en chrome: vote", "Useful" in en_text and "Not useful" in en_text)
    check("en button label on rows",
          p.locator(".al-triage").first.inner_text() == "Triage")
    shot(p, "07_triage_card_en")
    p.locator(".td-x").last.click()
    p.locator(".td-panel").wait_for(state="detached", timeout=5000)
    p.locator(".locale-switch").click()       # back to zh
    p.wait_for_timeout(400)

    # -- 8. mobile 390px: drawer within viewport, vote reachable --
    # target the OP60 row explicitly: other assets may have drifted stale by
    # now (their cards legitimately refuse) — the geometry check needs the
    # same live card as the desktop journey. Filters reset: fresh context.
    mctx = browser.new_context(viewport={"width": 390, "height": 844},
                               locale="zh-CN")
    mctx.add_init_script(
        "localStorage.setItem('ea_locale','zh-CN');"
        "localStorage.setItem('ea_alert_asset','');"
        "localStorage.setItem('ea_alert_sev','');"
        "localStorage.setItem('ea_alert_acked','open');")
    mp = mctx.new_page()
    mp.on("pageerror", lambda e: errs.append("mobile: " + str(e)))
    mp.goto(base + "/dist/alerts", wait_until="load")
    mpin = mp.locator(".pin-dialog input")
    if mpin.count():
        mpin.wait_for(state="visible", timeout=15000)
        mpin.fill(PIN)
        mp.locator(".pin-btn-primary").click()
        mp.wait_for_timeout(2000)
    mp.locator(".al-row").first.wait_for(state="visible", timeout=20000)
    mbtn = mp.locator(".al-row", has_text="OP60").first.locator(".al-triage")
    mbox = mbtn.bounding_box()
    check("mobile triage tap target >= 40px", mbox and mbox["height"] >= 40,
          str(mbox))
    mbtn.click()
    open_card(mp)
    mp.wait_for_timeout(600)   # let the td-in spring overshoot settle
    dbox = mp.locator(".td-panel").bounding_box()
    check("mobile drawer within viewport",
          dbox and dbox["width"] <= 390 and dbox["x"] >= 0, str(dbox))
    vote_box = mp.locator(".td-vote-btn").first.bounding_box()
    check("mobile vote button visible",
          vote_box and vote_box["y"] + vote_box["height"] <= 844, str(vote_box))
    shot(mp, "08_mobile_card")
    mctx.close()

    check("zero JS page errors", not errs, "; ".join(errs[:5]))


if __name__ == "__main__":
    sys.exit(main())