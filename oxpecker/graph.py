"""Single service-graph factory — the ONE place the runtime object graph is
assembled.

cli._build and server.deps.AppState used to each assemble their own copy of
the same graph (store → vault → context → gateway → engines → supervisor).
The copies drifted: the CLI wired EvalEngine, the web server silently did
not — so the retrospective evaluation loop promised by eval_cron never ran
in the primary deployment mode. This factory exists so the two entrypoints
cannot drift again: anything added to the graph is wired everywhere at once.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from .config.model import AdviserConfig
from .core.asset_store import AssetStore
from .core.credential_vault import CredentialVault
from .core.notify import NotificationDispatcher
from .core.scheduler import Supervisor
from .eval.engine import EvalEngine
from .learn import FeedbackService
from .learn.learner import Learner
from .llm.context import ContextBuilder
from .qa.engine import QAEngine
from .qa.triage import TriageService
from .report.generator import ReportGenerator


@dataclass
class ServiceGraph:
    """Every runtime service, assembled exactly once."""
    config: AdviserConfig
    store: AssetStore
    credential_vault: CredentialVault
    context: ContextBuilder
    # gateway is deliberately duck-typed: MockGateway (demo) and test stubs
    # satisfy the same run() surface the engines use.
    gateway: Any
    report_gen: ReportGenerator
    learner: Learner
    qa: QAEngine
    triage: TriageService
    feedback: FeedbackService
    eval_engine: EvalEngine
    supervisor: Supervisor
    # v0.11: outbound alert webhooks — wired here so web AND headless serve
    # push through the exact same dispatcher (no drift, same lesson as eval).
    notifier: NotificationDispatcher


def build_service_graph(
    config: AdviserConfig,
    *,
    gateway: Any | None = None,
    store: AssetStore | None = None,
) -> ServiceGraph:
    """Assemble the full service graph from a loaded config.

    ``store`` may be injected when the caller already owns one; otherwise
    one is built from ``config.workspace``. ``gateway`` injection is for
    offline tests and demo mode (MockGateway).
    """
    if store is None:
        store = AssetStore(config.workspace)
        for asset in config.assets:
            store.ensure_asset(asset)
    # M-2: the store owns the runlog on/off switch so the config flag is
    # honored at the single write path (append_runlog).
    store.runlog_enabled = bool(config.runlog_enabled)
    # M-1: cap the feedback ledger from config (0.8.8).
    store.max_feedback_rows = int(config.max_feedback_rows)

    credential_vault = CredentialVault(
        store.workspace / ".connector_credentials.enc",
        os.environ.get("OXPECKER_CREDENTIAL_KEY"),
    )
    context = ContextBuilder(config, store)
    if gateway is None:
        if config.demo:
            from .llm.mock import MockGateway
            gateway = MockGateway(config)
        else:
            from .llm.gateway import LLMGateway
            gateway = LLMGateway(config, context)
    # gateway is deliberately duck-typed: MockGateway (demo) and test stubs
    # satisfy the same run() surface the engines use.
    report_gen = ReportGenerator(config, store, gateway)  # type: ignore[arg-type]
    learner = Learner(config, store, gateway)  # type: ignore[arg-type]
    qa = QAEngine(config, store, gateway)  # type: ignore[arg-type]
    triage = TriageService(config, store, qa, context_builder=context)
    feedback = FeedbackService(store)
    eval_engine = EvalEngine(config, store, gateway,
                             reviewer_role=config.eval_reviewer_role)
    supervisor = Supervisor(
        config=config,
        store=store,
        gateway=gateway,  # type: ignore[arg-type]
        report_gen=report_gen,
        learner=learner,
        # N9: pass the configured analysis-regime label (no hardcoded "degrade").
        default_regime=config.analysis_regime,
        credential_lookup=credential_vault.get,
        eval_engine=eval_engine,
        qa=qa,
    )
    notifier = NotificationDispatcher(config, store, credential_vault.get)
    return ServiceGraph(
        config=config, store=store, credential_vault=credential_vault,
        context=context, gateway=gateway, report_gen=report_gen,
        learner=learner, qa=qa, triage=triage, feedback=feedback,
        eval_engine=eval_engine,
        supervisor=supervisor, notifier=notifier,
    )
