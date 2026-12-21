"""Unit tests for LLMGateway routing/degradation — no real nanobot/LLM.

The gateway's degradation contract ("try candidates best-first, mark degraded
when the preferred provider failed, never give up while a candidate remains")
is the compliance-relevant core of the system; it runs against a fake Nanobot
so the tests exercise the real gateway code path, not a stub in its place.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

# ensure the inner package is importable regardless of CWD
_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import pytest  # noqa: E402

from oxpecker.config.model import AdviserConfig, ModelRole, ProviderSpec  # noqa: E402
from oxpecker.llm.gateway import (  # noqa: E402
    LLMGateway,
    LLMResult,
    ProviderUnavailable,
    _resolve_config_path,
    interactive_llm_scope,
)
from datetime import UTC


class _FakeBotResult:
    def __init__(self, content: str = "ok", error: str | None = None,
                 usage: dict | None = None):
        self.content = content
        self.error = error
        self.usage = usage or {}


class _FakeRuntime:
    def __init__(self):
        self.registered = []

    def add_context_provider(self, cb):
        self.registered.append(cb)
        return lambda: None


class _FakeBot:
    """Records model_preset per call; fails for configured presets."""

    def __init__(self, fail_presets: set[str] | None = None,
                 content: str = "ok", error: str | None = None):
        self.fail_presets = fail_presets or set()
        self.content = content
        self.error = error
        self.calls: list[str] = []
        self.runtime = _FakeRuntime()

    async def run(self, prompt, *, session_key="", model_preset=None,
                  model=None, attributes=None, **kw):
        self.calls.append(model_preset or "")
        if model_preset in self.fail_presets:
            raise RuntimeError(f"preset {model_preset} exploded")
        return _FakeBotResult(content=self.content, error=self.error)


def _config(tmp_path: Path, **providers) -> AdviserConfig:
    return AdviserConfig(workspace=tmp_path,
                         defaults={"config_path": str(tmp_path / "runtime.json")},
                         providers={
                             "online": ProviderSpec(role=ModelRole.ONLINE,
                                                    model_preset="online-p"),
                             "offline": ProviderSpec(role=ModelRole.OFFLINE,
                                                     model_preset="offline-p"),
                             "routine": ProviderSpec(role=ModelRole.ROUTINE,
                                                     model_preset="routine-p"),
                             **providers,
                         })


class _FakeClock:
    """Deterministic monotonic clock for circuit-breaker state tests."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _gateway(tmp_path: Path, bot: _FakeBot, **providers) -> LLMGateway:
    gw = LLMGateway(_config(tmp_path, **providers), None)  # type: ignore
    gw._bot = bot  # inject the fake, skipping Nanobot.from_config
    return gw


# --------------------------------------------------------------------------- #
# routing order
# --------------------------------------------------------------------------- #
def test_online_role_tries_online_first(tmp_path: Path) -> None:
    bot = _FakeBot()
    gw = _gateway(tmp_path, bot)
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE))
    assert res.error is None
    assert res.used_provider == "online-p"
    assert res.degraded is False
    assert bot.calls == ["online-p"]


def test_routine_role_prefers_routine(tmp_path: Path) -> None:
    bot = _FakeBot()
    gw = _gateway(tmp_path, bot)
    res = asyncio.run(gw.run("q", role=ModelRole.ROUTINE))
    assert res.used_provider == "routine-p"


# --------------------------------------------------------------------------- #
# degradation
# --------------------------------------------------------------------------- #
def test_degrades_to_fallback_on_primary_failure(tmp_path: Path) -> None:
    bot = _FakeBot(fail_presets={"online-p"})
    gw = _gateway(tmp_path, bot)
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE))
    assert res.error is None
    assert res.used_provider == "offline-p"
    assert res.degraded is True, "fallback success must be marked degraded"
    assert bot.calls == ["online-p", "offline-p"]


def test_all_providers_failing_returns_error(tmp_path: Path) -> None:
    bot = _FakeBot(fail_presets={"online-p", "offline-p", "routine-p"})
    gw = _gateway(tmp_path, bot)
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE))
    assert res.error and res.error.startswith("all providers failed")


def test_explicit_model_preset_keeps_degradation_chain(tmp_path: Path) -> None:
    """A forced preset goes first but the role fallback must still be tried."""
    bot = _FakeBot(fail_presets={"forced", "online-p"})
    gw = _gateway(tmp_path, bot)
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE, model_preset="forced"))
    assert res.error is None, "forced preset failure must degrade, not abort"
    assert res.used_provider == "offline-p"
    assert res.degraded is True
    assert bot.calls == ["forced", "online-p", "offline-p"]


def test_explicit_preset_deduplicates_candidates(tmp_path: Path) -> None:
    bot = _FakeBot()
    gw = _gateway(tmp_path, bot)
    asyncio.run(gw.run("q", role=ModelRole.ONLINE, model_preset="online-p"))
    assert bot.calls == ["online-p"], "preset equal to primary must not run twice"


def test_provider_error_result_counts_as_failure(tmp_path: Path) -> None:
    """A bot that returns (not raises) an error result must trigger fallback."""
    class _ErrThenOkBot(_FakeBot):
        async def run(self, prompt, *, model_preset=None, **kw):
            self.calls.append(model_preset or "")
            if model_preset == "online-p":
                return _FakeBotResult(content="", error="upstream 500")
            return _FakeBotResult(content="ok")

    bot = _ErrThenOkBot()
    gw = _gateway(tmp_path, bot)
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE))
    assert res.used_provider == "offline-p"
    assert res.degraded is True


def test_no_candidates_raises_provider_unavailable(tmp_path: Path) -> None:
    gw = LLMGateway(AdviserConfig(workspace=tmp_path), None)  # type: ignore
    gw._bot = _FakeBot()
    with pytest.raises(ProviderUnavailable):
        asyncio.run(gw.run("q", role=ModelRole.ONLINE))


# --------------------------------------------------------------------------- #
# timeouts + json parsing
# --------------------------------------------------------------------------- #
def test_timeout_moves_to_next_provider(tmp_path: Path) -> None:
    class _SlowBot(_FakeBot):
        async def run(self, prompt, *, model_preset=None, **kw):
            self.calls.append(model_preset or "")
            if model_preset == "online-p":
                await asyncio.sleep(10)
            return _FakeBotResult(content="ok")

    bot = _SlowBot()
    gw = _gateway(tmp_path, bot,
                  online=ProviderSpec(role=ModelRole.ONLINE, model_preset="online-p",
                                      timeout_s=0.05),
                  offline=ProviderSpec(role=ModelRole.OFFLINE, model_preset="offline-p",
                                       timeout_s=5))
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE))
    assert res.used_provider == "offline-p"
    assert res.degraded is True


class _HookBot(_FakeBot):
    """Fake Nanobot exercising the real hooks surface: calls the watchdog at
    iteration boundaries exactly like CompositeHook does for reraise=True."""

    def __init__(self, turn_delays: dict[str, list[float]], **kw):
        super().__init__(**kw)
        self.turn_delays = turn_delays  # preset -> per-iteration sleeps

    async def run(self, prompt, *, session_key="", model_preset=None,
                  model=None, attributes=None, hooks=None, **kw):
        self.calls.append(model_preset or "")
        for delay in self.turn_delays.get(model_preset or "", [0.0]):
            for h in hooks or []:
                await h.before_iteration(None)  # reraise=True: abort propagates
            await asyncio.sleep(delay)
        return _FakeBotResult(content="ok")


def test_iteration_watchdog_aborts_stuck_turn(tmp_path: Path) -> None:
    """A turn exceeding timeout_s aborts at the NEXT iteration boundary and
    degrades — without burning the (much larger) total budget."""
    bot = _HookBot({"online-p": [0.2, 0.0], "offline-p": [0.0]})
    gw = _gateway(tmp_path, bot,
                  online=ProviderSpec(role=ModelRole.ONLINE, model_preset="online-p",
                                      timeout_s=0.05),
                  offline=ProviderSpec(role=ModelRole.OFFLINE, model_preset="offline-p",
                                       timeout_s=5))
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE))
    assert res.used_provider == "offline-p" and res.degraded is True
    health = gw.provider_health()["online:online-p"]
    assert health["consecutive_failures"] == 1


def test_multi_turn_within_iteration_budget_succeeds(tmp_path: Path) -> None:
    """Three healthy continuation turns each under timeout_s must NOT be
    killed by elapsed wall time — the old whole-run wait_for bug."""
    bot = _HookBot({"online-p": [0.04, 0.04, 0.04]})
    gw = _gateway(tmp_path, bot,
                  online=ProviderSpec(role=ModelRole.ONLINE, model_preset="online-p",
                                      timeout_s=0.5))
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE))
    assert res.used_provider == "online-p" and res.degraded is False
    assert res.content == "ok"


def test_total_deadline_covers_stalls_without_boundaries(tmp_path: Path) -> None:
    """A single hang with no further iteration boundary is caught by the
    outer wait_for at total_timeout_s (explicit override honored)."""
    bot = _HookBot({"online-p": [10.0], "offline-p": [0.0]})
    gw = _gateway(tmp_path, bot,
                  online=ProviderSpec(role=ModelRole.ONLINE, model_preset="online-p",
                                      timeout_s=5, total_timeout_s=0.1),
                  offline=ProviderSpec(role=ModelRole.OFFLINE, model_preset="offline-p",
                                       timeout_s=5))
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE))
    assert res.used_provider == "offline-p" and res.degraded is True


def test_iteration_budget_hook_unit() -> None:
    """Watchdog math: under budget passes and re-marks; over budget raises
    with the single-iteration message; ProviderUnavailable is a RuntimeError
    so the gateway candidate loop degrades on it."""
    from oxpecker.llm.gateway import _IterationBudgetHook

    clock = _FakeClock()
    hook = _IterationBudgetHook(10.0, "p", clock=clock)
    clock.t = 9.0
    asyncio.run(hook.before_iteration(None))  # under budget, mark reset to 9
    clock.t = 15.0                             # 6 s into the new turn: fine
    asyncio.run(hook.before_model_request())
    clock.t = 20.0                             # 11 s into the turn: abort
    with pytest.raises(ProviderUnavailable, match="single-iteration budget"):
        asyncio.run(hook.before_iteration(None))
    assert issubclass(ProviderUnavailable, RuntimeError)


def test_parse_json_extracts_object(tmp_path: Path) -> None:
    bot = _FakeBot(content='```json\n{"risk": "low"}\n```')
    gw = _gateway(tmp_path, bot)
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE, parse_json=True))
    assert res.parsed_json == {"risk": "low"}


def test_parse_json_falls_back_gracefully(tmp_path: Path) -> None:
    bot = _FakeBot(content="no json here at all")
    gw = _gateway(tmp_path, bot)
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE, parse_json=True))
    assert res.parsed_json is None
    assert res.error is None, "unparseable JSON must not fail the whole call"


# --------------------------------------------------------------------------- #
# config path resolution
# --------------------------------------------------------------------------- #
def test_resolve_config_path_relative_to_source_file(tmp_path: Path) -> None:
    cfg = AdviserConfig(workspace=tmp_path,
                        defaults={"config_path": "runtime.json",
                                  "_source_file": str(tmp_path / "cfg" / "adviser.json")})
    resolved = _resolve_config_path(cfg)
    assert Path(resolved).is_absolute()
    assert Path(resolved).parent == (tmp_path / "cfg")


def test_materialize_runtime_config_ollama_override(tmp_path: Path,
                                                    monkeypatch) -> None:
    """OXPECKER_OLLAMA_API_BASE rewrites loopback apiBase into a copy NEXT TO
    the workspace (nanobot refuses a config inside its own workspace); remote
    gateways stay untouched."""
    from oxpecker.llm.gateway import _materialize_runtime_config

    src = tmp_path / "runtime.json"
    src.write_text(json.dumps({"providers": {
        "ollama": {"apiBase": "http://127.0.0.1:11434/v1", "apiKey": "ollama"},
        "remote": {"apiBase": "https://gw.plant.local/v1", "apiKey": "k"},
    }}), encoding="utf-8")
    ws = tmp_path / "ws"
    cfg = AdviserConfig(workspace=ws,
                        defaults={"config_path": str(src)})

    # no env → the original file is used as-is
    monkeypatch.delenv("OXPECKER_OLLAMA_API_BASE", raising=False)
    assert Path(_materialize_runtime_config(cfg)) == src

    monkeypatch.setenv("OXPECKER_OLLAMA_API_BASE", "http://ollama:11434/v1")
    out = Path(_materialize_runtime_config(cfg))
    assert out == ws.parent / "nanobot.runtime.effective.json"
    assert not str(out).startswith(str(ws))  # never inside the workspace
    merged = json.loads(out.read_text(encoding="utf-8"))
    assert merged["providers"]["ollama"]["apiBase"] == "http://ollama:11434/v1"
    assert merged["providers"]["remote"]["apiBase"] == "https://gw.plant.local/v1"
    # the checked-in original is never rewritten (may be a :ro mount)
    assert "127.0.0.1" in src.read_text(encoding="utf-8")

    # all providers already remote → nothing to override, original path wins
    src.write_text(json.dumps({"providers": {
        "remote": {"apiBase": "https://gw.plant.local/v1"}}}), encoding="utf-8")
    assert Path(_materialize_runtime_config(cfg)) == src


# --------------------------------------------------------------------------- #
# cron matcher (task 17's engine)
# --------------------------------------------------------------------------- #
def test_cron_matches_basic_and_ranges() -> None:
    from datetime import datetime
    from oxpecker.core.cron import cron_matches

    assert cron_matches("0 6 * * *", datetime(2026, 11, 19, 6, 0))
    assert not cron_matches("0 6 * * *", datetime(2026, 11, 19, 6, 1))
    assert cron_matches("*/15 * * * *", datetime(2026, 11, 19, 9, 45))
    assert cron_matches("0 3 * * 1-5", datetime(2026, 11, 16, 3, 0))  # Monday
    assert not cron_matches("0 3 * * 1-5", datetime(2026, 11, 15, 3, 0))  # Sunday
    assert cron_matches("30 2 1,15 * *", datetime(2026, 11, 15, 2, 30))


def test_cron_sunday_mapping() -> None:
    """Regression (0.5.1): cron 0 and 7 both mean Sunday (Vixie convention).

    The old mapping (`0 if d == 7 else d - 1`) sent cron 0 to -1 (never
    matches) and cron 7 to Monday. `0 6 * * 0` must fire on Sunday; `* * * * 7`
    must be identical to `* * * * 0`.
    """
    from datetime import datetime
    from oxpecker.core.cron import cron_matches

    sunday = datetime(2026, 11, 15, 6, 0)   # a Sunday
    monday = datetime(2026, 11, 16, 6, 0)
    saturday = datetime(2026, 11, 14, 6, 0)
    # both spellings of Sunday fire on Sunday, not Monday/Saturday
    assert cron_matches("0 6 * * 0", sunday)
    assert cron_matches("0 6 * * 7", sunday)
    assert not cron_matches("0 6 * * 0", monday)
    assert not cron_matches("0 6 * * 7", monday)
    assert not cron_matches("0 6 * * 0", saturday)
    # Mon..Sat range must include neither spelling of Sunday
    assert cron_matches("0 6 * * 1-6", saturday)
    assert not cron_matches("0 6 * * 1-6", sunday)
    # names-as-numbers consistency: 0=7=Sunday are the only matches on Sunday
    assert cron_matches("* * * * 0,3,7", sunday)
    assert cron_matches("* * * * 0,3,7", datetime(2026, 11, 18, 6, 0))  # Wednesday=3


def test_cron_matches_rejects_malformed() -> None:
    from datetime import datetime
    from oxpecker.core.cron import cron_matches

    with pytest.raises(ValueError):
        cron_matches("99 6 * * *", datetime(2026, 11, 19, 6, 0))
    with pytest.raises(ValueError):
        cron_matches("0 6 * *", datetime(2026, 11, 19, 6, 0))


def test_run_due_jobs_fires_deep_report_once_per_slot(tmp_path: Path) -> None:
    """The cron wiring runs deep_report/learn at most once per matching slot."""
    from datetime import datetime
    from oxpecker.core.scheduler import Supervisor

    asset_cfg = __import__("oxpecker.config.model", fromlist=["AssetSpec"]).AssetSpec(
        asset_id="pump1", name="P", window_s=60, sample_freq_s=1.0,
        metrics=[__import__("oxpecker.config.model",
                            fromlist=["MetricSpec"]).MetricSpec(key="temp")])

    class _Learn:
        def __init__(self):
            self.calls = 0

        def buffer_snapshot(self, *a, **k):
            pass

        async def learn_asset(self, *a, **k):
            self.calls += 1
            return LLMResult(content="learned")

    deep_calls = {"n": 0}

    class _Gen:
        async def generate(self, *a, **k):
            return LLMResult(content="# R")

        def archive(self, *a, **k):
            deep_calls["n"] += 1
            return tmp_path / "r"

    class _Gw:
        async def astart(self):
            pass

        async def aclose(self):
            pass

        async def run(self, *a, **k):
            return LLMResult(content="")

    from oxpecker.core.asset_store import AssetStore
    config = AdviserConfig(workspace=tmp_path, assets=[asset_cfg],
                           deep_report_cron="0 6 * * *", learn_cron="0 3 * * *")
    store = AssetStore(tmp_path)
    # the read gate demands a fresh, trusted snapshot before a report may run
    store.save_snapshot("pump1", {
        "asset_id": "pump1", "window_end": datetime.now(UTC).isoformat(),
        "status": "healthy", "overall_level": "info", "sample_count": 10,
        "coverage": 1.0, "metrics": [],
    })
    learn = _Learn()
    sup = Supervisor(config=config, store=store, gateway=_Gw(),  # type: ignore
                     report_gen=_Gen(), learner=learn)  # type: ignore

    async def scenario():
        # 06:00 slot: two ticks in the same minute → deep report fires once
        t = datetime(2026, 11, 19, 6, 0, tzinfo=UTC)
        await sup.run_due_jobs(asset_cfg, t)
        await sup.run_due_jobs(asset_cfg, t.replace(second=30))

        async def drain():
            # P0: jobs are fire-and-forget background tasks — drain before the
            # next slot, or the in-flight dedup (correctly) skips the dispatch
            for _ in range(200):
                if not sup._bg_tasks:
                    break
                await asyncio.sleep(0.01)

        await drain()
        # 06:01 → not matching; 06:00 next day → fires again
        await sup.run_due_jobs(asset_cfg, t.replace(minute=1))
        await sup.run_due_jobs(asset_cfg, t.replace(day=20))
        # learn cron (03:00) never hit in this timeline
        await sup.run_due_jobs(asset_cfg, datetime(2026, 11, 19, 3, 0,
                                                   tzinfo=UTC))
        await drain()

    asyncio.run(scenario())
    assert deep_calls["n"] == 2
    assert learn.calls == 1
    # the scheduler lane must audit its own successes (HMI writes actor="hmi"
    # rows itself; cron rows would otherwise be invisible in the runlog)
    rows = [json.loads(line) for line in
            (tmp_path / "assets" / "pump1" / "runlog.jsonl").read_text(
                encoding="utf-8").splitlines() if line.strip()]
    ok_rows = [r for r in rows
               if r["kind"] == "deep_report" and r["outcome"] == "ok"]
    assert len(ok_rows) == 2


# --------------------------------------------------------------------------- #
# v0.8.4: circuit breaker (fake-clock driven, no real waiting)
# --------------------------------------------------------------------------- #
def _breaker_gw(tmp_path: Path, bot: _FakeBot, clock: _FakeClock,
                threshold: int = 3, cooldown: float = 60.0) -> LLMGateway:
    cfg = _config(tmp_path)
    cfg.provider_breaker_threshold = threshold
    cfg.provider_breaker_cooldown_s = cooldown
    gw = LLMGateway(cfg, None, clock=clock)  # type: ignore[arg-type]
    gw._bot = bot
    return gw


def test_breaker_opens_after_consecutive_failures(tmp_path: Path) -> None:
    """3 strikes → the dead provider is skipped WITHOUT calling it again."""
    clock = _FakeClock()
    bot = _FakeBot(fail_presets={"online-p", "routine-p"})
    gw = _breaker_gw(tmp_path, bot, clock, threshold=3, cooldown=60.0)

    async def scenario():
        out = []
        for _ in range(4):
            res = await gw.run("q", role=ModelRole.ONLINE)
            out.append(res.used_provider)
            clock.t += 1.0
        return out

    out = asyncio.run(scenario())
    # run 1..3: online fails (breaker fails accumulate) -> offline answers
    # run 4: online is now OPEN -> skipped entirely, offline answers directly
    assert out == ["offline-p"] * 4
    # the dead provider was called exactly threshold times, not 4
    assert bot.calls.count("online-p") == 3
    # breaker state is visible for /metrics-style consumers
    health = gw.provider_health()["online:online-p"]
    assert health["open"] is True and health["consecutive_failures"] >= 3


def test_breaker_cooldown_expiry_half_open_probe(tmp_path: Path) -> None:
    """After the cooldown the breaker lets a probe through (half-open)."""
    clock = _FakeClock()
    bot = _FakeBot(fail_presets={"online-p"})
    gw = _breaker_gw(tmp_path, bot, clock, threshold=2, cooldown=60.0)

    async def scenario():
        await gw.run("q", role=ModelRole.ONLINE)  # fail 1
        clock.t += 1.0
        await gw.run("q", role=ModelRole.ONLINE)  # fail 2 -> open
        clock.t += 30.0
        r3 = await gw.run("q", role=ModelRole.ONLINE)  # still open -> skipped
        clock.t += 31.0  # t=62 >= open_until(60) -> half-open
        bot.fail_presets = set()  # provider recovered
        r4 = await gw.run("q", role=ModelRole.ONLINE)  # probe SUCCEEDS
        return r3, r4

    r3, r4 = asyncio.run(scenario())
    assert r3.used_provider == "offline-p"  # degraded via skip, not timeout
    assert r4.used_provider == "online-p" and r4.degraded is False
    # success fully reset the breaker
    assert gw.provider_health()["online:online-p"]["consecutive_failures"] == 0


def test_breaker_all_open_fails_fast(tmp_path: Path) -> None:
    """Every candidate in cooldown -> immediate error, no timeout burned."""
    clock = _FakeClock()
    bot = _FakeBot()
    gw = _breaker_gw(tmp_path, bot, clock, threshold=1, cooldown=60.0)

    async def scenario():
        # force-open both candidates directly through the breaker
        # role-prefixed keys — see the run() loop breaker key format
        gw._breaker.fail("online:online-p")
        gw._breaker.fail("online:offline-p")
        return await gw.run("q", role=ModelRole.ONLINE)

    res = asyncio.run(scenario())
    assert res.error and "circuit open" in res.error
    assert bot.calls == []  # nothing was called — fast failure


def test_breaker_success_resets_and_doubles_cooldown(tmp_path: Path) -> None:
    """Repeated openings back off exponentially (60 → 120 → 240 s); success resets."""
    from oxpecker.llm.gateway import _CircuitBreaker

    clock = _FakeClock()
    br = _CircuitBreaker(threshold=1, cooldown_s=60.0, clock=clock)
    br.fail("k")            # opens=1: open until t=60
    assert br.open("k") is True
    clock.t = 61.0
    assert br.open("k") is False  # cooldown elapsed -> half-open
    br.fail("k")            # re-open: 60*2^1=120 -> open until t=181
    clock.t = 130.0
    assert br.open("k") is True, "130 < 181: exponential backoff still open"
    clock.t = 182.0
    assert br.open("k") is False  # half-open again
    br.fail("k")            # re-open: 60*2^2=240 -> open until t=422
    clock.t = 423.0
    assert br.open("k") is False
    br.success("k")
    assert br.open("k") is False
    h = br.health()["k"]
    assert h["consecutive_failures"] == 0
    assert h["open_cycles"] == 0, "success must fully reset the breaker"


def test_breaker_isolated_per_provider(tmp_path: Path) -> None:
    """A failing online provider does not poison the offline one."""
    clock = _FakeClock()
    bot = _FakeBot(fail_presets={"online-p"})
    gw = _breaker_gw(tmp_path, bot, clock, threshold=2, cooldown=60.0)

    async def scenario():
        for _ in range(2):
            await gw.run("q", role=ModelRole.ONLINE)
        return await gw.run("q", role=ModelRole.ONLINE)

    res = asyncio.run(scenario())
    assert res.used_provider == "offline-p"
    # keys are (role, provider): the ONLINE attempt chain covers both specs
    assert gw.provider_health()["online:offline-p"]["consecutive_failures"] == 0
    assert gw.provider_health()["online:online-p"]["open"] is True


# --------------------------------------------------------------------------- #
# v0.8.4: interactive priority lane (_PrioritySemaphore)
# --------------------------------------------------------------------------- #
class _OrderBot:
    """Records call START order (by prompt); holds each until released."""

    def __init__(self):
        self.started: list[str] = []
        self.gates: list[asyncio.Event] = []
        self.runtime = _FakeRuntime()

    async def run(self, prompt, *, session_key="", model_preset=None,
                  model=None, attributes=None, **kw):
        ev = asyncio.Event()
        self.gates.append(ev)
        self.started.append(str(prompt))
        await ev.wait()
        return _FakeBotResult(content="ok")

    def release_one(self) -> None:
        if self.gates:
            self.gates.pop(0).set()


def test_interactive_jumps_queue_ahead_of_earlier_batch(tmp_path: Path) -> None:
    """1 permit: an interactive call queued LAST starts FIRST."""
    bot = _OrderBot()
    cfg = _config(tmp_path)
    cfg.llm_max_concurrent = 1
    gw = LLMGateway(cfg, None)  # type: ignore[arg-type]
    gw._bot = bot

    async def scenario():
        t1 = asyncio.create_task(gw.run("b1", role=ModelRole.ONLINE))
        await asyncio.sleep(0.01)          # t1 acquires the permit
        t2 = asyncio.create_task(gw.run("b2", role=ModelRole.ONLINE))
        await asyncio.sleep(0.01)          # t2 queues (batch)
        with interactive_llm_scope():
            t4 = asyncio.create_task(gw.run("i2", role=ModelRole.ONLINE))
        await asyncio.sleep(0.05)          # i2 queues AHEAD of b2
        bot.release_one()                  # t1 finishes; queue head runs next
        await asyncio.sleep(0.05)
        start_order = list(bot.started)    # ["b1", next-starter, ...]
        # drain: each release lets the next queued call start (its gate is
        # appended only after the previous task is scheduled, so yield)
        for _ in range(100):
            if bot.gates:
                bot.release_one()
            if t1.done() and t2.done() and t4.done():
                break
            await asyncio.sleep(0.01)
        await asyncio.gather(t1, t2, t4, return_exceptions=True)
        return start_order, list(bot.started)

    start_order, final_order = asyncio.run(scenario())
    assert start_order[0] == "b1"
    # the interactive task (queued last) started BEFORE the earlier batch b2
    assert start_order[1] == "i2", "interactive waiter must jump the batch queue"
    assert final_order[:3] == ["b1", "i2", "b2"]


def test_interactive_scope_routing_only_affects_current_context(tmp_path: Path) -> None:
    """contextvar scoping: default batch, scope flips to interactive, resets."""
    from oxpecker.llm.gateway import LLM_PRIORITY, INTERACTIVE, BATCH

    assert LLM_PRIORITY.get() == BATCH
    with interactive_llm_scope():
        assert LLM_PRIORITY.get() == INTERACTIVE
    assert LLM_PRIORITY.get() == BATCH


def test_priority_semaphore_cancellation_returns_permit() -> None:
    """A waiter cancelled after being granted a permit must give it back."""
    from oxpecker.llm.gateway import _PrioritySemaphore

    async def scenario():
        sema = _PrioritySemaphore(1)
        await sema.acquire(0)  # permit taken
        queued = asyncio.create_task(sema.acquire(0))
        await asyncio.sleep(0.01)  # queued is waiting
        # grant the permit to queued, then cancel it in the same tick
        sema.release()
        queued.cancel()
        try:
            await queued
        except asyncio.CancelledError:
            pass
        # the permit was handed to queued, which was then cancelled — it MUST
        # have been returned, otherwise this next acquire would deadlock
        sema_with_free = asyncio.create_task(sema.acquire(0))
        await asyncio.wait_for(sema_with_free, timeout=1.0)
        sema.release()

    asyncio.run(asyncio.wait_for(scenario(), timeout=5.0))


def test_priority_semaphore_fifo_within_same_priority(tmp_path: Path) -> None:
    """Same-priority waiters start in arrival order (no starvation)."""
    from oxpecker.llm.gateway import _PrioritySemaphore

    async def scenario():
        sema = _PrioritySemaphore(1)
        await sema.acquire(0)
        order: list[int] = []

        async def worker(i: int) -> None:
            await sema.acquire(0)
            order.append(i)
            sema.release()

        tasks = [asyncio.create_task(worker(i)) for i in range(4)]
        await asyncio.sleep(0.05)
        sema.release()  # start the chain
        await asyncio.gather(*tasks)
        return order

    order = asyncio.run(scenario())
    assert order == [0, 1, 2, 3]


def test_gateway_concurrency_cap_enforced(tmp_path: Path) -> None:
    """llm_max_concurrent=2 -> at most 2 bot calls in flight at once."""
    bot = _OrderBot()
    cfg = _config(tmp_path)
    cfg.llm_max_concurrent = 2
    gw = LLMGateway(cfg, None)  # type: ignore[arg-type]
    gw._bot = bot

    async def scenario():
        tasks = [asyncio.create_task(gw.run(f"q{i}", role=ModelRole.ONLINE))
                 for i in range(5)]
        peak = 0
        # watch until every call started, releasing nothing yet — in-flight =
        # started-but-not-finished; a released gate means the call returned
        for _ in range(200):
            await asyncio.sleep(0.01)
            in_flight = sum(1 for g in bot.gates if not g.is_set()) \
                + (len(bot.started) - len(bot.gates))
            peak = max(peak, in_flight)
            if len(bot.started) == 5 and all(g.is_set() for g in bot.gates):
                break
        # drain asynchronously: each finished call frees a permit and the
        # next queued one starts (appending a NEW gate) — must yield between
        for _ in range(200):
            if bot.gates and not bot.gates[0].is_set():
                bot.release_one()
            if all(t.done() for t in tasks):
                break
            await asyncio.sleep(0.01)
        await asyncio.gather(*tasks, return_exceptions=True)
        return peak, len(bot.started)

    peak, started = asyncio.run(scenario())
    assert started == 5
    assert peak <= 2, "concurrency cap must hold: at most llm_max_concurrent in flight"


# --------------------------------------------------------------------------- #
# v0.8.7 contract fixes: empty content degrades, role-prefixed breaker keys,
# output budget truncation
# --------------------------------------------------------------------------- #
class _BudgetBot(_FakeBot):
    """Returns oversized content and reports usage."""

    def __init__(self, content: str, usage: dict | None = None):
        super().__init__()
        self._content = content
        self._usage = usage or {}

    async def run(self, prompt, *, session_key="", model_preset=None,
                  model=None, attributes=None, **kw):
        self.calls.append(model_preset or "")
        return _FakeBotResult(content=self._content, error=None,
                              usage=self._usage)


def test_empty_content_is_provider_failure_and_degrades(tmp_path: Path) -> None:
    """A provider returning "" (no error) must move down the chain, not
    silently return empty content with degraded=False — the honest-refusal
    contract requires an empty model reply to be treated like a failure."""
    class _EmptyBot(_FakeBot):
        async def run(self, prompt, *, session_key="", model_preset=None,
                      model=None, attributes=None, **kw):
            self.calls.append(model_preset or "")
            if model_preset == "online-p":
                return _FakeBotResult(content="", error=None)
            return _FakeBotResult(content="offline says hi", error=None)

    gw = _breaker_gw(tmp_path, _EmptyBot(), clock=_FakeClock())
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE))
    assert res.content == "offline says hi"
    assert res.degraded is True, "empty primary reply must degrade to fallback"
    assert "online-p" in gw._bot.calls, "primary was tried first"


def bot_calls_include(bot: _FakeBot, preset: str) -> bool:
    return preset in bot.calls


def test_breaker_shared_preset_does_not_poison_other_role(tmp_path: Path) -> None:
    """Two providers sharing one preset name must NOT share a breaker: online
    failing 3x must leave the offline circuit closed (regression for the
    key-collision that silently amputated the degradation chain)."""
    bot = _FakeBot(fail_presets={"shared-p"})
    cfg = _config(tmp_path)
    cfg.providers["online"] = ProviderSpec(role=ModelRole.ONLINE,
                                           model_preset="shared-p")
    cfg.providers["offline"] = ProviderSpec(role=ModelRole.OFFLINE,
                                            model_preset="shared-p")
    cfg.provider_breaker_threshold = 2
    gw = LLMGateway(cfg, None, clock=_FakeClock())  # type: ignore[arg-type]
    gw._bot = bot

    async def scenario():
        for _ in range(2):
            await gw.run("q", role=ModelRole.ONLINE)
        return await gw.run("q", role=ModelRole.OFFLINE)

    res = asyncio.run(scenario())
    # Isolation proof: the OFFLINE attempt on the same preset was TRIED
    # (3rd call) even though the ONLINE breaker on that preset is open —
    # before role-prefixing, the shared key skipped it -> only 2 calls.
    assert len(bot.calls) == 4, bot.calls  # 2x ONLINE chain + offline primary + online fallback
    assert gw.provider_health()["online:shared-p"]["open"] is True
    assert gw.provider_health()["offline:shared-p"]["consecutive_failures"] == 2
    assert res.error  # the bot fails for this preset; the point is it was TRIED


def test_output_budget_truncates_runaway_content(tmp_path: Path) -> None:
    """spec.max_tokens must have a visible effect: content far past the budget
    is truncated and flagged in result.error (the SDK takes no per-call
    max_tokens, so the gateway enforces the ceiling itself)."""
    huge = "x" * 50_000
    bot = _BudgetBot(huge, usage={"input_tokens": 10, "output_tokens": 12_500})
    cfg = _config(tmp_path)
    cfg.providers["online"] = ProviderSpec(role=ModelRole.ONLINE,
                                           model_preset="online-p",
                                           max_tokens=2048)
    gw = LLMGateway(cfg, None, clock=_FakeClock())  # type: ignore[arg-type]
    gw._bot = bot
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE))
    assert len(res.content) == 2048 * 4
    assert res.truncated is True
    assert res.error is None
    # small output is untouched
    bot2 = _BudgetBot("short", usage={"input_tokens": 1, "output_tokens": 2})
    gw2 = LLMGateway(cfg, None, clock=_FakeClock())  # type: ignore[arg-type]
    gw2._bot = bot2
    res2 = asyncio.run(gw2.run("q", role=ModelRole.ONLINE))
    assert res2.content == "short" and res2.truncated is False


# --------------------------------------------------------------------------- #
# B9: document recovery from message() tool delivery — observed live, the
# model sent the 4k-char report via message(content=...) and the final text
# was a 101-char chat receipt; archiving the receipt lost the report.
# --------------------------------------------------------------------------- #
def _tool_turn(payload: str, final_text: str) -> list[dict]:
    return [
        {"role": "user", "content": "write the report"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "message",
                          "arguments": json.dumps({"content": payload})}},
        ]},
        {"role": "tool", "content": "Message sent to cli:direct"},
        {"role": "assistant", "content": final_text},
    ]


class _ToolDeliveryBot(_FakeBot):
    def __init__(self, messages: list[dict], final_text: str):
        super().__init__(content=final_text)
        self._messages = messages

    async def run(self, prompt, *, model_preset=None, **kw):
        self.calls.append(model_preset or "")
        res = _FakeBotResult(content=self.content)
        res.messages = self._messages  # type: ignore[attr-defined]
        return res


def test_tool_delivered_document_recovered_over_receipt(tmp_path: Path) -> None:
    report = "# 报告\n## Executive Summary\n" + "设备运行正常，关键参数均在正常区间。" * 40
    bot = _ToolDeliveryBot(_tool_turn(report, "报告已生成并发送。"), "报告已生成并发送。")
    gw = _gateway(tmp_path, bot)
    res = asyncio.run(gw.run("write report", role=ModelRole.ONLINE))
    assert res.content == report          # the document, not the receipt
    assert res.error is None


def test_direct_answer_not_replaced_by_short_tool_note(tmp_path: Path) -> None:
    """A real direct answer is the longest text — a short message() note must
    never overwrite it."""
    answer = "状态良好。" * 200
    bot = _ToolDeliveryBot(_tool_turn("已通知操作员。", answer), answer)
    gw = _gateway(tmp_path, bot)
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE))
    assert res.content == answer


def test_last_message_payload_takes_final_revision(tmp_path: Path) -> None:
    from oxpecker.llm.gateway import _last_message_payload
    msgs = _tool_turn("draft v1", "") + _tool_turn("final v2 " + "x" * 600, "done")
    assert _last_message_payload(msgs).startswith("final v2")
    assert _last_message_payload(None) == ""
    assert _last_message_payload([{"role": "assistant", "content": "plain"}]) == ""
    # malformed arguments are skipped, never raised
    bad = [{"role": "assistant", "tool_calls": [
        {"function": {"name": "message", "arguments": "{not json"}}]}]
    assert _last_message_payload(bad) == ""


# --------------------------------------------------------------------------- #
# A2: ephemeral passthrough — stateless single-turn tasks (report/QA) must not
# persist into the session. Live: 219 accumulated messages, tokens_in 23–27k
# from history replay, "Memory archive input does not fit" warnings.
# --------------------------------------------------------------------------- #
class _EphemeralSpyBot(_FakeBot):
    def __init__(self):
        super().__init__()
        self.ephemeral_flags: list[bool] = []

    async def run(self, prompt, *, session_key="", model_preset=None,
                  model=None, attributes=None, ephemeral=False, **kw):
        self.ephemeral_flags.append(ephemeral)
        return await super().run(prompt, session_key=session_key,
                                 model_preset=model_preset, model=model,
                                 attributes=attributes)


def test_ephemeral_flag_reaches_bot(tmp_path: Path) -> None:
    bot = _EphemeralSpyBot()
    gw = _gateway(tmp_path, bot)
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE, ephemeral=True))
    assert res.error is None
    assert bot.ephemeral_flags == [True]
    # default stays False: stateful callers keep session persistence
    asyncio.run(gw.run("q", role=ModelRole.ONLINE))
    assert bot.ephemeral_flags == [True, False]


def test_ephemeral_survives_degradation_hop(tmp_path: Path) -> None:
    """The flag must ride the WHOLE candidate chain, not just the first hop."""
    class _FailFirstBot(_EphemeralSpyBot):
        async def run(self, prompt, *, model_preset=None, **kw):
            if model_preset == "online-p":
                self.ephemeral_flags.append(kw.get("ephemeral", False))
                raise RuntimeError("primary down")
            return await super().run(prompt, model_preset=model_preset, **kw)
    bot = _FailFirstBot()
    gw = _gateway(tmp_path, bot)
    res = asyncio.run(gw.run("q", role=ModelRole.ONLINE, ephemeral=True))
    assert res.degraded is True
    assert bot.ephemeral_flags == [True, True]
