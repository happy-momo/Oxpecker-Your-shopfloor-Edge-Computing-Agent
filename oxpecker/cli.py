"""Oxpecker CLI — operate the edge deployment from a terminal.

Commands:
    oxpecker setup <config>          validate config & materialize ASSET.md
    oxpecker run <config> --once     pull+analyze+archive one window
    oxpecker monitor <config>        routine local-model status for all assets
    oxpecker report <config> <asset> deep report (online, degrades to local)
    oxpecker learn <config> [asset]  run the historical-learning pass
    oxpecker ask <config> <asset> "<question>"   Q&A style status query
    oxpecker feedback <config> <asset> "<note>"  record operator feedback
    oxpecker benchmark <config>      offline quality benchmark (confusion matrices)
    oxpecker serve <config>          run the long-lived supervisor loop
    oxpecker web <config> [--host H] [--port P]   serve the B/S HMI (FastAPI)

Uses the same nanobot config/workspace wiring as the SDK.

`web` serves the human-machine interface: a FastAPI backend (REST /api + SSE
/stream) plus the built Vue SPA. Build the frontend first:
    cd hmi && npm install && npm run build
Then `oxpecker web <config>` (default http://0.0.0.0:8000/).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from .config import load_config
from . import __version__
from .core import AssetStore
from .core.scheduler import Supervisor
from .ingest import create_source

if sys.platform == "win32":
    # paho-mqtt (aiomqtt) drives its socket via loop.add_reader/add_writer,
    # which the Windows Proactor loop does not implement. Without this the
    # MQTT connector can never receive a message on Windows (serve and web
    # both run inside this loop — uvicorn's "auto" only skips its asyncio.run
    # wrapper when a loop is already running).
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def _build(config_path: str | Path) -> "_Context":  # noqa: UP037 — forward ref
    config = load_config(config_path)
    # Resolve a relative workspace against the config file's directory (same rule
    # as server.deps.build_state) so CLI runs are independent of the process CWD
    # and land in the same workspace the web HMI uses.
    if not config.workspace.is_absolute():
        base = Path(config_path).resolve().parent
        config.workspace = (base / config.workspace).resolve()
    # Container deployments point the workspace at a mounted volume without
    # editing the config: OXPECKER_WORKSPACE overrides whatever the file says.
    env_ws = os.environ.get("OXPECKER_WORKSPACE")
    if env_ws:
        config.workspace = Path(env_ws)
    # 0.8.8: one graph factory for both entrypoints (eval wired everywhere).
    from .graph import build_service_graph
    g = build_service_graph(config)
    return _Context(
        g.config, g.store, g.gateway, g.report_gen, g.learner, g.qa,
        g.feedback, g.credential_vault, g.eval_engine, g.supervisor,
        notifier=g.notifier,
    )


class _Context:
    def __init__(self, config, store, gateway, report_gen, learner, qa, feedback,
                 credential_vault, eval_engine=None, supervisor=None, notifier=None):
        self.config = config
        self.store = store
        self.gateway = gateway
        self.report_gen = report_gen
        self.learner = learner
        self.qa = qa
        self.feedback = feedback
        self.credential_vault = credential_vault
        self.eval_engine = eval_engine
        self.supervisor = supervisor
        self.notifier = notifier


async def _cmd_setup(c: _Context) -> None:
    for asset in c.config.assets:
        p = c.store.ensure_asset(asset)
        print(f"[setup] {asset.asset_id}: ASSET.md -> {p}")
    print(f"[setup] workspace: {c.config.workspace}")


async def _cmd_run_once(c: _Context, asset_id: str) -> None:
    asset = c.config.asset(asset_id)
    if asset is None:
        raise SystemExit(f"unknown asset: {asset_id}")
    src = _make_source(c, asset_id)
    snap = await _supervisor(c).run_once(asset, src)
    print(snap)


def _make_source(c: _Context, asset_id: str):
    spec = next((s for s in c.config.sources if s.asset_id == asset_id), None)
    if spec is None:
        raise SystemExit(f"no source for asset {asset_id}")
    try:
        credentials = (
            c.credential_vault.get(spec.credential_id)
            if spec.credential_id else None
        )
        return create_source(spec, credentials=credentials)
    except NotImplementedError as exc:
        raise SystemExit(f"source not available: {exc}") from None
    except (KeyError, RuntimeError, ValueError, OSError) as exc:
        raise SystemExit(f"connector credentials unavailable: {exc}") from None


def _supervisor(c: _Context) -> Supervisor:
    # 0.8.8: the graph owns exactly one Supervisor — the old code built a
    # fresh one per call, duplicating per-asset locks and background tasks.
    return c.supervisor


async def _cmd_monitor(c: _Context, asset_id: str) -> None:
    asset = c.config.asset(asset_id)
    if asset is None:
        raise SystemExit(f"unknown asset: {asset_id}")
    src = _make_source(c, asset_id)
    sup = _supervisor(c)
    await sup.gateway.astart()
    try:
        await sup.run_once(asset, src)
        res = await sup.run_monitor(asset)
        print(res.content or res.error or "(empty)")
    finally:
        await sup.stop()


async def _cmd_report(c: _Context, asset_id: str) -> None:
    asset = c.config.asset(asset_id)
    sup = _supervisor(c)
    await sup.gateway.astart()
    try:
        res = await sup.run_deep_report(asset)
        print(json_dumps(res))
    finally:
        await sup.stop()


async def _cmd_learn(c: _Context, asset_id: str | None) -> None:
    sup = _supervisor(c)
    await sup.gateway.astart()
    try:
        targets = [asset for asset in c.config.assets
                   if asset_id is None or asset.asset_id == asset_id]
        for asset in targets:
            res = await sup.run_learn(asset)
            print(f"[learn] {asset.asset_id}: {res.content[:200].strip() or res.error}")
    finally:
        await sup.stop()


async def _cmd_eval(c: _Context, asset_id: str | None) -> None:
    """One retrospective evaluation pass (debug/demo; production runs on cron)."""
    if c.eval_engine is None:
        raise SystemExit("eval engine not wired")
    await c.gateway.astart()
    try:
        summary = await c.eval_engine.eval_all(asset_filter=asset_id)
    finally:
        await c.gateway.aclose()
    for asset_id_, s in summary["per_asset"].items():
        if s.get("skipped"):
            print(f"[eval] {asset_id_}: skipped — {s.get('reason')}")
        else:
            print(f"[eval] {asset_id_}: n={s['n']} accuracy={s['accuracy']} "
                  f"verdicts={s['verdicts']}")
    print(f"[eval] overall: accuracy={summary['accuracy']} "
          f"(seed_key={summary['seed_key']})")


async def _cmd_ask(c: _Context, asset_id: str, question: str) -> None:
    asset = c.config.asset(asset_id)
    await c.gateway.astart()
    try:
        res = await c.qa.ask(asset, question)
        print(res.content or res.error or "(empty)")
    finally:
        await c.gateway.aclose()


async def _cmd_feedback(c: _Context, asset_id: str, note: str, operator: str = "") -> None:
    from .server.alerts import clean_operator
    name = clean_operator(operator)
    c.feedback.record(asset_id, f"【{name}】{note}" if name else note)
    print(f"[feedback] recorded for {asset_id}")


async def _cmd_benchmark(c: _Context, args) -> None:
    """Offline quality benchmark in an isolated workspace (evidence tool).

    Matrix A always runs (zero LLM); --llm adds the real-model judgment layer
    through the shared QA path. Nothing touches the production workspace.
    """
    from .eval.benchmark import (DEFAULT_CASES, DEFAULT_SCENARIOS,
                                 DEFAULT_SEEDS, DEFAULT_WINDOW_S,
                                 run_benchmark)
    scenarios = (tuple(s.strip() for s in args.scenarios.split(",") if s.strip())
                 if args.scenarios else DEFAULT_SCENARIOS)
    try:
        seeds = (tuple(int(s) for s in args.seeds.split(",") if s.strip())
                 if args.seeds else DEFAULT_SEEDS)
    except ValueError:
        raise SystemExit("--seeds must be comma-separated integers") from None
    out_dir = Path(args.out) if args.out else Path("benchmark-out")
    workspace = out_dir.resolve() / "workspace"
    gateway = None
    if args.llm:
        gateway = c.gateway
        await gateway.astart()
    try:
        report = await run_benchmark(
            c.config, scenarios=scenarios, seeds=seeds,
            duration_s=args.duration, window_s=DEFAULT_WINDOW_S,
            cases=args.cases or DEFAULT_CASES, llm=args.llm, gateway=gateway,
            workspace=workspace, out_dir=out_dir, progress=print)
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
    finally:
        if gateway is not None:
            await gateway.aclose()
    m = report["matrix_engine"]
    print(f"[benchmark] engine: n={m['n']} precision={m['precision']} "
          f"recall={m['recall']} fpr={m['fpr']} fnr={m['fnr']}")
    if report["llm"]:
        b = report["llm"]["matrix"]
        print(f"[benchmark] llm: n={b['n']} precision={b['precision']} "
              f"recall={b['recall']} agreement={report['llm']['agreement_with_engine']}")
    print(f"[benchmark] {report['n_windows']} windows; "
          f"report: {out_dir / 'benchmark-report.md'}")


class _ServeAlertSink:
    """Minimal duck-typed ``state`` for serve-mode alert derivation.

    ``ingest_alert`` only touches ``state.store`` (alerts.jsonl ledger) — it
    needs no bus, feedback service, or gateway, so headless serve mode can
    share the exact same dedup/persist rules as the HMI without building an
    AppState.
    """

    def __init__(self, store: AssetStore):
        self.store = store


async def _cmd_serve(c: _Context, *, max_ticks: int | None = None) -> None:
    """Headless supervisor loop.

    ``max_ticks`` bounds the loop for tests (None = run forever, the only
    production behavior); the parameter is not exposed on the CLI.
    """
    sup = _supervisor(c)
    # monitor each asset every monitor_interval_s; deep-report/learn fire on
    # their configured cron expressions (no more hardcoded daily)
    import datetime as _dt
    await sup.start()

    # W2: headless serve shares the SAME self-monitor as the web loop — an
    # unattended Docker box without the HMI is exactly who self-alerts exist
    # for. No bus here (publish=None); alerts land in the system ledger and
    # ride the webhook dispatcher.
    import time as _time
    from .core.selfmon import SelfMonitor, SYSTEM_ASSET_ID
    last_tick = [_time.time()]
    selfmon = SelfMonitor(
        c.config, c.store, c.gateway, c.notifier,
        tick_age=lambda: _time.time() - last_tick[0])

    async def _deliver(asset, snap):
        # P4: surface (rather than discard) a failed/empty window so the
        # operator sees why a report may be missing.
        if snap.get("error"):
            print(f"[serve] {asset.asset_id}: run not OK — {snap.get('error')} "
                  f"(state={snap.get('status', snap.get('error'))})")
        # 0.5.1: headless serve derives + persists alerts too — a Docker
        # deployment without the HMI still needs the alerts.jsonl ledger
        # (same dedup rule as the web loop) or a critical/offline asset
        # would never raise an operator-visible alert.
        try:
            from .server.alerts import ingest_alert
            alert = ingest_alert(_ServeAlertSink(c.store), asset.asset_id, snap)
            if alert:
                print(f"[serve] ALERT {asset.asset_id}: "
                      f"[{alert.get('subject')}] {alert.get('headline') or alert.get('reason')}")
                # v0.11: headless serve pushes webhooks too — the night shift
                # with no HMI open is exactly who notification channels exist
                # for. Fire-and-forget; failures are audited by the dispatcher.
                if c.notifier is not None:
                    c.notifier.dispatch(alert)
        except Exception as exc:
            print(f"[serve] alert err {asset.asset_id}: {exc}")

    ticks = 0
    try:
        while max_ticks is None or ticks < max_ticks:
            last_tick[0] = _time.time()  # scheduler liveness for the self-check
            # P2: sharded-parallel asset runs (max_shard_size via gather);
            # delivery (printing/alerts) rides the on_snapshot callback
            await sup.run_tick(on_snapshot=_deliver)
            ticks += 1
            for asset in c.config.assets:
                try:
                    await sup.run_due_jobs(asset, _dt.datetime.now(_dt.UTC))
                except Exception:
                    pass
            await selfmon.maybe_check()
            # surface freshly landed self alerts on stdout too (headless UX
            # parity with the machine-alert prints in _deliver)
            for a in c.store.read_alerts(SYSTEM_ASSET_ID):
                if not a.get("acked") and a.get("ts", 0) > last_tick[0]:
                    print(f"[serve] SELF-ALERT: {a.get('headline') or a.get('reason')}")
            if max_ticks is not None and ticks >= max_ticks:
                break
            await asyncio.sleep(c.config.monitor_interval_s)
    finally:
        await sup.stop()


async def _cmd_web(c: _Context, host: str | None, port: int | None,
                   demo: bool = False) -> int:
    """Serve the B/S human-machine interface (FastAPI + built SPA).

    Rebuild the frontend first: `cd hmi && npm install && npm run build`.
    Otherwise the API is served and `/` returns a hint pointing at the build dir.
    """
    import uvicorn
    from .server.app import create_app, _DIST

    app = create_app(c.config.defaults.get("_source_file", "config.json"),
                     demo=demo or None)
    bind_host = host or getattr(c.config, "hmi_host", "0.0.0.0")
    bind_port = port or getattr(c.config, "hmi_port", 8000)
    # Safety inversion: an unauthenticated HMI bound to a non-loopback
    # interface is the single most dangerous default in this codebase —
    # refuse it rather than silently exposing thresholds, fleet acks and
    # LLM spend to the LAN. OXPECKER_ALLOW_OPEN_HMI is the documented escape
    # hatch for deliberately air-gapped/isolated deployments.
    #
    # Exception: the built-in demo config (Docker image fallback). A bare
    # `docker run` boots the press-line simulation with the offline MockGateway —
    # nothing real to expose, and refusing to start would make the image
    # look broken in first-try evaluations. Refusal still applies to ANY
    # user-supplied config without a PIN.
    pin = getattr(c.config, "hmi_pin", "none")
    builtin_demo = bool(getattr(c.config, "demo", False))
    if pin == "none" and bind_host not in ("127.0.0.1", "localhost", "::1"):
        if os.environ.get("OXPECKER_ALLOW_OPEN_HMI") == "1":
            print("[web] WARNING: OXPECKER_ALLOW_OPEN_HMI=1 — unauthenticated "
                  "HMI exposed beyond loopback")
        elif builtin_demo:
            print("[web] WARNING: built-in demo config (press-line simulation + mock "
                  "gateway) serving unauthenticated on a non-loopback bind")
            print("[web]   production config MUST set \"hmi_pin\" — this "
                  "demo fallback is for evaluation only.")
        else:
            print("[web] refusing to start: hmi_pin=\"none\" with a "
                  f"non-loopback bind ({bind_host}) exposes write, scan and "
                  "LLM-spend endpoints to the network without auth.", file=sys.stderr)
            print("[web]   fix: set \"hmi_pin\" in the config, bind "
                  "--host 127.0.0.1 (behind a reverse proxy), or export "
                  "OXPECKER_ALLOW_OPEN_HMI=1 to override.", file=sys.stderr)
            return 2
    # Short legacy PINs keep working (an upgrade must not lock out a live
    # plant), but a network-exposed 4-digit PIN is brute-forceable between
    # lockouts — point the operator at the in-UI rotation flow.
    if pin not in ("none", "") and len(pin) < 8 \
            and bind_host not in ("127.0.0.1", "localhost", "::1"):
        print("[web] WARNING: hmi_pin is shorter than 8 characters on a "
              "non-loopback bind — rotate it in Settings → 访问安全 "
              "(POST /api/auth/change-pin).")
    # Native TLS (optional): both PEM paths set together, files must exist —
    # failing loudly here beats uvicorn's opaque socket error mid-startup.
    ssl_cert = getattr(c.config, "hmi_ssl_certfile", "") or ""
    ssl_key = getattr(c.config, "hmi_ssl_keyfile", "") or ""
    if bool(ssl_cert) != bool(ssl_key):
        print("[web] refusing to start: hmi_ssl_certfile and hmi_ssl_keyfile "
              "must be set together.", file=sys.stderr)
        return 2
    if ssl_cert:
        for p in (ssl_cert, ssl_key):
            if not Path(p).is_file():
                print(f"[web] refusing to start: TLS file not found: {p}",
                      file=sys.stderr)
                return 2
    if not _DIST.exists():
        print(f"[web] frontend not built; expected at {_DIST}")
        print("[web]   cd hmi && npm install && npm run build")
    scheme = "https" if ssl_cert else "http"
    print(f"[web] Oxpecker HMI -> {scheme}://{bind_host}:{bind_port}/  "
          f"(api=/api, sse=/stream)")
    cfg = uvicorn.Config(app, host=bind_host, port=bind_port, log_level="info",
                         ssl_certfile=ssl_cert or None,
                         ssl_keyfile=ssl_key or None)
    server = uvicorn.Server(cfg)
    await server.serve()
    return 0


def json_dumps(obj) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False, indent=2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oxpecker", description=__doc__)
    # SECURITY.md points vulnerability reporters here — keep it working.
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add(cmd, help_):
        p = sub.add_parser(cmd, help=help_)
        p.add_argument("config", type=Path)
        return p

    add("setup", "validate config & materialize ASSET.md")
    p = add("run", "pull+analyze+archive one window"); p.add_argument("asset")
    p = add("monitor", "routine status"); p.add_argument("asset")
    p = add("report", "deep report"); p.add_argument("asset")
    p = add("learn", "learn pass"); p.add_argument("asset", nargs="?")
    p = add("eval", "one retrospective evaluation pass (scores the learned knowledge)")
    p.add_argument("asset", nargs="?")
    p = add("ask", "Q&A"); p.add_argument("asset"); p.add_argument("question")
    p = add("feedback", "record feedback"); p.add_argument("asset"); p.add_argument("note")
    p.add_argument("--operator", default="", help="operator signature for the audit trail")
    pb = add("benchmark", "offline quality benchmark (press-line replay, confusion matrices)")
    pb.add_argument("--scenarios", default="",
                    help="comma-separated scenarios (default: healthy,wear,crash,story,network,estop)")
    pb.add_argument("--seeds", default="", help="comma-separated integer seeds (default: 42,7,2026)")
    pb.add_argument("--duration", type=float, default=1800.0,
                    help="replay seconds per scenario/seed (default 1800)")
    pb.add_argument("--cases", type=int, default=0,
                    help="LLM cases per scenario/seed/asset/stratum (default 2)")
    pb.add_argument("--llm", action="store_true", dest="llm",
                    help="also score the real-model judgment layer (matrix B)")
    pb.add_argument("--no-llm", action="store_false", dest="llm",
                    help="deterministic engine layer only (default)")
    pb.set_defaults(llm=False)
    pb.add_argument("--out", default="", help="report output directory (default benchmark-out)")
    add("serve", "run supervisor loop")
    pw = add("web", "serve the B/S human-machine interface (FastAPI)")
    pw.add_argument("--host", default=None)
    pw.add_argument("--port", type=int, default=None)
    pw.add_argument("--demo", action="store_true",
                    help="force demo mode (MockGateway + seeded workspace)")

    args = parser.parse_args(argv)
    c = _build(args.config)

    async def _dispatch() -> int:
        if args.cmd == "setup":
            await _cmd_setup(c)
        elif args.cmd == "run":
            await _cmd_run_once(c, args.asset)
        elif args.cmd == "monitor":
            await _cmd_monitor(c, args.asset)
        elif args.cmd == "report":
            await _cmd_report(c, args.asset)
        elif args.cmd == "learn":
            await _cmd_learn(c, getattr(args, "asset", None))
        elif args.cmd == "eval":
            await _cmd_eval(c, getattr(args, "asset", None))
        elif args.cmd == "ask":
            await _cmd_ask(c, args.asset, args.question)
        elif args.cmd == "feedback":
            await _cmd_feedback(c, args.asset, args.note,
                                operator=getattr(args, "operator", ""))
        elif args.cmd == "benchmark":
            await _cmd_benchmark(c, args)
        elif args.cmd == "serve":
            await _cmd_serve(c)
        elif args.cmd == "web":
            return await _cmd_web(c, host=args.host, port=args.port,
                                  demo=getattr(args, "demo", False))
        return 0

    try:
        return asyncio.run(_dispatch())
    except KeyboardInterrupt:
        print("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())