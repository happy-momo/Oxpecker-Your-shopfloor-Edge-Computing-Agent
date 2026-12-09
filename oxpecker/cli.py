"""Oxpecker CLI — operate the edge deployment from a terminal.

Commands:
    oxpecker setup <config>          validate config & materialize ASSET.md
    oxpecker run <config> --once     pull+analyze+archive one window
    oxpecker monitor <config>        routine local-model status for all assets
    oxpecker report <config> <asset> deep report (online, degrades to local)
    oxpecker learn <config> [asset]  run the historical-learning pass
    oxpecker ask <config> <asset> "<question>"   Q&A style status query
    oxpecker feedback <config> <asset> "<note>"  record operator feedback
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
from .core.credential_vault import CredentialVault
from .core.scheduler import Supervisor
from .ingest import create_source
from .learn.feedback import FeedbackService
from .learn.learner import Learner
from .llm.context import ContextBuilder
from .llm.gateway import LLMGateway
from .qa.engine import QAEngine
from .report.generator import ReportGenerator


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
    import os
    env_ws = os.environ.get("OXPECKER_WORKSPACE")
    if env_ws:
        config.workspace = Path(env_ws)
    store = AssetStore(config.workspace)
    for asset in config.assets:
        store.ensure_asset(asset)
    credential_vault = CredentialVault(
        store.workspace / ".connector_credentials.enc",
        os.environ.get("OXPECKER_CREDENTIAL_KEY"),
    )
    ctx = ContextBuilder(config, store)
    gateway = LLMGateway(config, ctx)
    report_gen = ReportGenerator(config, store, gateway)
    learner = Learner(config, store, gateway)
    qa = QAEngine(config, store, gateway)
    feedback = FeedbackService(store)
    # v0.7: retrospective evaluation loop (engine wired unconditionally; the
    # cron gate in run_due_jobs + CLI decide when it actually runs)
    from .eval.engine import EvalEngine
    eval_engine = EvalEngine(config, store, gateway,
                             reviewer_role=config.eval_reviewer_role)
    return _Context(
        config, store, gateway, report_gen, learner, qa, feedback, credential_vault,
        eval_engine,
    )


class _Context:
    def __init__(self, config, store, gateway, report_gen, learner, qa, feedback,
                 credential_vault, eval_engine=None):
        self.config = config
        self.store = store
        self.gateway = gateway
        self.report_gen = report_gen
        self.learner = learner
        self.qa = qa
        self.feedback = feedback
        self.credential_vault = credential_vault
        self.eval_engine = eval_engine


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
    return Supervisor(
        config=c.config, store=c.store, gateway=c.gateway,
        report_gen=c.report_gen, learner=c.learner,
        # N9: pass the configured analysis-regime label (no hardcoded "degrade").
        default_regime=c.config.analysis_regime,
        credential_lookup=c.credential_vault.get,
        eval_engine=c.eval_engine,
    )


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


async def _cmd_feedback(c: _Context, asset_id: str, note: str) -> None:
    c.feedback.record(asset_id, note)
    print(f"[feedback] recorded for {asset_id}")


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
        except Exception as exc:
            print(f"[serve] alert err {asset.asset_id}: {exc}")

    ticks = 0
    try:
        while max_ticks is None or ticks < max_ticks:
            # P2: sharded-parallel asset runs (max_shard_size via gather);
            # delivery (printing/alerts) rides the on_snapshot callback
            await sup.run_tick(on_snapshot=_deliver)
            ticks += 1
            for asset in c.config.assets:
                try:
                    await sup.run_due_jobs(asset, _dt.datetime.now(_dt.UTC))
                except Exception:
                    pass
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
    # `docker run` boots the simulator fleet with the offline MockGateway —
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
            print("[web] WARNING: built-in demo config (simulator + mock "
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
    if not _DIST.exists():
        print(f"[web] frontend not built; expected at {_DIST}")
        print("[web]   cd hmi && npm install && npm run build")
    print(f"[web] Oxpecker HMI -> http://{bind_host}:{bind_port}/  "
          f"(api=/api, sse=/stream)")
    cfg = uvicorn.Config(app, host=bind_host, port=bind_port, log_level="info")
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
            await _cmd_feedback(c, args.asset, args.note)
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