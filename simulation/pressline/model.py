"""Press-line physics model — pure functions of elapsed time, no I/O.

Simulates an automotive body-panel stamping line running a synchronized
10 SPM cadence (6 s per stroke):

    OP10 destacker → OP20 2000 t link-drive draw press → OP30/40/50 800 t
    trim/pierce/restrike presses → OP60 unloading robot, fed by a shared
    hydraulic power unit and inter-station shuttles.

Every device exposes numeric metrics whose values are deterministic
functions of (t, scenario, seed-driven noise), so tests can replay exact
windows and the demo tells the same story on every boot.

Fault design follows the field-proven weld-line mock: each default-scenario
device carries ONE distinct characteristic so the analytics engine lands on
distinct verdicts (healthy / warn+trend / critical / downtime / partial
coverage), plus injectable sudden faults (die crash, e-stop, vacuum leak,
network silence) through the scenario timeline or the writable control node.

SICAR-style flavor (NOT an official Siemens SICAR implementation): line /
station hierarchy, operating-mode words and fault codes per station.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

# --------------------------------------------------------------------------- #
# Line cadence
# --------------------------------------------------------------------------- #

STROKE_PERIOD_S = 6.0          # 10 strokes per minute, shared line-wide
PICK_CYCLE_S = STROKE_PERIOD_S  # destacker picks one blank per stroke

# Operating-mode words (SICAR-style; documented in simulation/README.md)
MODE_AUTO = 1
MODE_DIE_CHANGE = 4
MODE_ESTOP = 5
MODE_PAUSE = 6
MODE_FAULT = 7

# Fault codes written to each station's FaultCode node
FAULT_NONE = 0
FAULT_WEAR = 101
FAULT_DIE_CRASH = 201
FAULT_OVERHEAT = 301
FAULT_VACUUM_LEAK = 401
FAULT_ESTOP = 900

SCENARIOS = ("story", "healthy", "wear", "crash", "diechange", "network", "estop")


@dataclass(frozen=True)
class MetricDef:
    key: str
    browse_name: str
    unit: str                  # EngineeringUnits display text
    description: str


@dataclass(frozen=True)
class DeviceDef:
    asset_id: str
    station: str               # OPC UA object browse name (S7-style)
    display_name: str
    tick_s: float              # device update cadence (SourceTimestamp domain)
    metrics: tuple[MetricDef, ...]


_PRESS_METRICS = (
    MetricDef("slide_vibration", "SlideVibration", "mm/s", "滑块导轨振动速度"),
    MetricDef("oil_temp", "OilTemp", "degC", "液压油温"),
    MetricDef("motor_current_a", "MotorCurrent", "A", "主电机电流"),
    MetricDef("cycle_time_s", "CycleTime", "s", "实际冲次周期"),
)

DEVICES: tuple[DeviceDef, ...] = (
    DeviceDef("destacker", "OP10_Destacker", "OP10 拆垛磁力上料机", 1.0, (
        MetricDef("cycle_time_s", "CycleTime", "s", "拾料周期"),
        MetricDef("vacuum_kPa", "Vacuum", "kPa", "真空吸盘负压(负值)"),
        MetricDef("motor_temp", "MotorTemp", "degC", "升降电机温度"),
    )),
    DeviceDef("press_op20", "OP20_DrawPress", "OP20 2000t 拉延主压机", 1.0,
              _PRESS_METRICS + (
                  MetricDef("oil_pressure_bar", "OilPressure", "bar", "液压系统压力"),
              )),
    DeviceDef("press_op30", "OP30_TrimPress", "OP30 800t 修边压机", 1.0, _PRESS_METRICS),
    DeviceDef("press_op40", "OP40_PiercePress", "OP40 800t 冲孔压机", 1.0, _PRESS_METRICS),
    DeviceDef("press_op50", "OP50_RestrikePress", "OP50 800t 整形压机", 1.5, _PRESS_METRICS),
    DeviceDef("shuttle", "ST_Transfer", "工位间穿梭输送机", 1.0, (
        MetricDef("belt_speed_mps", "BeltSpeed", "m/s", "输送速度"),
        MetricDef("motor_temp", "MotorTemp", "degC", "驱动电机温度"),
        MetricDef("vibration", "Vibration", "mm/s", "机架振动速度"),
    )),
    DeviceDef("robot_out", "OP60_UnloadRobot", "OP60 线尾卸料机器人", 1.0, (
        MetricDef("servo_current_a", "ServoCurrent", "A", "伺服母线电流"),
        MetricDef("temp", "ServoTemp", "degC", "伺服电机温度"),
        MetricDef("vibration", "Vibration", "mm/s", "臂端振动速度"),
    )),
    DeviceDef("hydraulic", "HPU_Hydraulics", "液压泵站", 1.0, (
        MetricDef("oil_temp", "OilTemp", "degC", "油箱油温"),
        MetricDef("oil_pressure_bar", "OilPressure", "bar", "系统压力"),
        MetricDef("pump_vibration", "PumpVibration", "mm/s", "泵组振动速度"),
    )),
)

DEVICE_BY_ID = {d.asset_id: d for d in DEVICES}


# --------------------------------------------------------------------------- #
# Scenario timeline — deterministic story arc, all times in seconds from boot
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Event:
    at_s: float
    kind: str                  # wear | crash | diechange | overheat | leak | estop | network
    asset: str = ""
    duration_s: float = 0.0    # 0 = permanent step


def story_timeline() -> list[Event]:
    """Default demo arc: the line boots healthy, then the field findings appear.

    t+0     OP40 planned die change (10 min) — matches the demo seeder's
            injected downtime window (now-2min .. now+10min)
    t+90s   OP20 bearing wear starts ramping (warn ~t+210s, keeps climbing)
    t+150s  OP30 die chipping — per-stroke current/vibration impact spikes
    t+240s  OP60 servo overheating step (critical)
    t+300s  HPU oil temperature slow drift (trend)
    OP50 runs a slow PLC tick from boot (partial coverage, no event needed)
    """
    return [
        Event(0.0, "diechange", "press_op40", duration_s=600.0),
        Event(90.0, "wear", "press_op20"),
        Event(150.0, "crash", "press_op30"),
        Event(240.0, "overheat", "robot_out"),
        Event(300.0, "wear", "hydraulic"),
    ]


def scenario_timeline(scenario: str) -> list[Event]:
    if scenario == "story":
        return story_timeline()
    if scenario == "healthy":
        return []
    if scenario == "wear":
        return [Event(0.0, "wear", "press_op20"), Event(0.0, "wear", "hydraulic")]
    if scenario == "crash":
        return [Event(0.0, "crash", "press_op30")]
    if scenario == "diechange":
        return [Event(0.0, "diechange", "press_op40", duration_s=600.0)]
    if scenario == "network":
        return [Event(0.0, "network", "press_op50")]
    if scenario == "estop":
        return [Event(30.0, "estop", duration_s=120.0)]
    raise ValueError(f"unknown scenario: {scenario!r}")


# --------------------------------------------------------------------------- #
# Line model
# --------------------------------------------------------------------------- #

@dataclass
class _DeviceState:
    wear_since: float | None = None
    crash_since: float | None = None
    overheat_since: float | None = None
    leak_since: float | None = None
    diechange_until: float | None = None
    silent: bool = False


@dataclass
class PressLineModel:
    """Deterministic value source for every mapped node.

    ``values(asset_id, t)`` returns {metric_key: value} for the device; the
    server stamps them at the device tick. ``silent(asset_id)`` devices are
    connected-but-silent (network failure): the server stops re-stamping so
    SourceTimestamp goes stale, exactly like a real dead PLC segment.
    """

    scenario: str = "story"
    seed: int = 42
    events: list[Event] = field(default_factory=list)
    _states: dict[str, _DeviceState] = field(default_factory=dict)
    _estop_windows: list[tuple[float, float]] = field(default_factory=list)
    _rng: random.Random = field(init=False)

    def __post_init__(self) -> None:
        if not self.events:
            self.events = scenario_timeline(self.scenario)
        self._rng = random.Random(self.seed)
        self._states = {d.asset_id: _DeviceState() for d in DEVICES}
        for ev in sorted(self.events, key=lambda e: e.at_s):
            self._apply(ev, ev.at_s)

    # ---- fault injection (writable control node / tests) ------------------ #

    def inject(self, kind: str, asset: str = "", at_s: float = 0.0,
               duration_s: float = 0.0) -> None:
        self._apply(Event(at_s, kind, asset, duration_s), at_s)

    def _apply(self, ev: Event, now: float) -> None:
        st = self._states.get(ev.asset)
        if ev.kind == "estop":
            end = now + ev.duration_s if ev.duration_s else math.inf
            self._estop_windows.append((now, end))
            return
        if st is None:
            return
        if ev.kind == "wear" and st.wear_since is None:
            st.wear_since = now
        elif ev.kind == "crash" and st.crash_since is None:
            st.crash_since = now
        elif ev.kind == "overheat" and st.overheat_since is None:
            st.overheat_since = now
        elif ev.kind == "leak" and st.leak_since is None:
            st.leak_since = now
        elif ev.kind == "diechange":
            st.diechange_until = now + (ev.duration_s or 600.0)
        elif ev.kind == "network":
            st.silent = True
        elif ev.kind == "clear":
            self._states[ev.asset] = _DeviceState()

    def clear_estop(self) -> None:
        self._estop_windows = []

    # ---- line-level state -------------------------------------------------- #

    def estopped(self, t: float) -> bool:
        return any(start <= t < end for start, end in self._estop_windows)

    def die_changing(self, asset: str, t: float) -> bool:
        until = self._states[asset].diechange_until
        return until is not None and t < until

    def silent(self, asset: str) -> bool:
        return self._states[asset].silent

    def upstream_blocked(self, asset: str, t: float) -> bool:
        """Starvation: when the OP20 draw press is down (die change on the
        lead press or line e-stop), downstream stations idle between strokes."""
        if self.estopped(t):
            return True
        if asset in ("press_op30", "press_op40", "press_op50", "robot_out", "shuttle"):
            return self.die_changing("press_op20", t)
        return False

    def mode(self, asset: str, t: float) -> int:
        if self.estopped(t):
            return MODE_ESTOP
        if self.die_changing(asset, t):
            return MODE_DIE_CHANGE
        st = self._states[asset]
        if st.crash_since is not None and t >= st.crash_since:
            return MODE_FAULT
        if self.upstream_blocked(asset, t):
            return MODE_PAUSE
        return MODE_AUTO

    def fault_code(self, asset: str, t: float) -> int:
        if self.estopped(t):
            return FAULT_ESTOP
        st = self._states[asset]
        if st.crash_since is not None and t >= st.crash_since:
            return FAULT_DIE_CRASH
        if st.overheat_since is not None and t >= st.overheat_since:
            return FAULT_OVERHEAT
        if st.leak_since is not None and t >= st.leak_since:
            return FAULT_VACUUM_LEAK
        if st.wear_since is not None and t >= st.wear_since:
            return FAULT_WEAR
        return FAULT_NONE

    # ---- signal helpers ---------------------------------------------------- #

    def _noise(self, amp: float) -> float:
        return self._rng.uniform(-amp, amp)

    def _stroke_phase(self, t: float) -> float:
        return (t % STROKE_PERIOD_S) / STROKE_PERIOD_S

    def _stroke_pulse(self, t: float) -> float:
        """0..1 impact envelope around the stamping instant (phase ~0.55)."""
        phase = self._stroke_phase(t)
        d = abs(phase - 0.55)
        return max(0.0, 1.0 - d / 0.08)

    def _wear_ramp(self, asset: str, t: float) -> float:
        since = self._states[asset].wear_since
        if since is None or t < since:
            return 0.0
        # 0 → 1 over 4 minutes, then keeps creeping (bearing wear never heals)
        return min(1.0, (t - since) / 240.0) + max(0.0, (t - since - 240.0) / 1800.0)

    def _cycle_time(self, asset: str, t: float) -> float:
        if self.estopped(t) or self.die_changing(asset, t):
            return 0.0
        if self.upstream_blocked(asset, t):
            return STROKE_PERIOD_S * 2.0 + self._noise(0.2)
        return STROKE_PERIOD_S + self._noise(0.08)

    def _press_current(self, asset: str, t: float, idle: float, peak: float) -> float:
        if self.estopped(t) or self.die_changing(asset, t):
            return idle * 0.4 + self._noise(0.5)
        if self.upstream_blocked(asset, t):
            return idle + self._noise(0.8)
        val = idle + (peak - idle) * self._stroke_pulse(t)
        st = self._states[asset]
        if st.crash_since is not None and t >= st.crash_since:
            # chipped die: sharp extra impact every stroke + raised baseline.
            # The baseline must persist BETWEEN strokes: at the 1 s device tick
            # a pulse-only signature lands on 1 isolated sample per stroke and
            # the persistence filter (persist>=3) legitimately erases it.
            val += 55.0 * self._stroke_pulse(t) + 160.0
        return val + self._noise(1.2)

    def _press_vibration(self, asset: str, t: float, base: float) -> float:
        if self.estopped(t) or self.die_changing(asset, t):
            return 0.3 + self._noise(0.05)
        val = base + 0.6 * self._stroke_pulse(t) + self._noise(0.12)
        val += 2.6 * self._wear_ramp(asset, t)
        st = self._states[asset]
        if st.crash_since is not None and t >= st.crash_since:
            # sustained rough running + per-stroke impact (see _press_current)
            val += 3.4 * self._stroke_pulse(t) + 2.2
        return val

    def _oil_temp(self, asset: str, t: float, base: float) -> float:
        # load-following slow integral + ambient ripple; wear adds friction heat
        running = 0.0 if (self.estopped(t) or self.die_changing(asset, t)) else 1.0
        val = base + 2.0 * running + 0.8 * math.sin(t / 240.0)
        val += 3.0 * self._wear_ramp(asset, t)
        return val + self._noise(0.25)

    # ---- per-device value sets --------------------------------------------- #

    def values(self, asset: str, t: float) -> dict[str, float]:
        fn = getattr(self, f"_values_{asset}")
        return {k: round(v, 3) for k, v in fn(t).items()}

    def _values_destacker(self, t: float) -> dict[str, float]:
        st = self._states["destacker"]
        idle = self.estopped(t)
        phase = (t % PICK_CYCLE_S) / PICK_CYCLE_S
        # vacuum pulls to -68 kPa during pick, releases to -5 kPa on drop
        vacuum = -68.0 + 63.0 * max(0.0, (phase - 0.7) / 0.3)
        if st.leak_since is not None and t >= st.leak_since:
            vacuum += 26.0  # leaking grip: cannot reach holding vacuum
        return {
            "cycle_time_s": 0.0 if idle else PICK_CYCLE_S + self._noise(0.1),
            "vacuum_kPa": (vacuum if not idle else -2.0) + self._noise(1.0),
            "motor_temp": (38.0 if idle else 46.0) + 1.2 * math.sin(t / 300.0)
                          + self._noise(0.3),
        }

    def _values_press_op20(self, t: float) -> dict[str, float]:
        return {
            "slide_vibration": self._press_vibration("press_op20", t, 2.4),
            "oil_temp": self._oil_temp("press_op20", t, 47.0),
            "oil_pressure_bar": (0.0 if self.estopped(t) else
                                 210.0 + 25.0 * self._stroke_pulse(t)
                                 - 18.0 * self._wear_ramp("press_op20", t)
                                 + self._noise(2.0)),
            "motor_current_a": self._press_current("press_op20", t, 85.0, 320.0),
            "cycle_time_s": self._cycle_time("press_op20", t),
        }

    def _values_press_op30(self, t: float) -> dict[str, float]:
        return {
            "slide_vibration": self._press_vibration("press_op30", t, 2.0),
            "oil_temp": self._oil_temp("press_op30", t, 44.0),
            "motor_current_a": self._press_current("press_op30", t, 45.0, 150.0),
            "cycle_time_s": self._cycle_time("press_op30", t),
        }

    def _values_press_op40(self, t: float) -> dict[str, float]:
        return {
            "slide_vibration": self._press_vibration("press_op40", t, 1.9),
            "oil_temp": self._oil_temp("press_op40", t, 43.0),
            "motor_current_a": self._press_current("press_op40", t, 44.0, 148.0),
            "cycle_time_s": self._cycle_time("press_op40", t),
        }

    def _values_press_op50(self, t: float) -> dict[str, float]:
        return {
            "slide_vibration": self._press_vibration("press_op50", t, 2.1),
            "oil_temp": self._oil_temp("press_op50", t, 44.5),
            "motor_current_a": self._press_current("press_op50", t, 46.0, 152.0),
            "cycle_time_s": self._cycle_time("press_op50", t),
        }

    def _values_shuttle(self, t: float) -> dict[str, float]:
        idle = self.estopped(t) or self.upstream_blocked("shuttle", t)
        return {
            "belt_speed_mps": (0.0 if idle else 1.2 + 0.15 * math.sin(t / 18.0))
                              + self._noise(0.02),
            "motor_temp": (36.0 if idle else 52.0) + 1.0 * math.sin(t / 260.0)
                          + self._noise(0.3),
            "vibration": (0.2 if idle else 1.4) + self._noise(0.08),
        }

    def _values_robot_out(self, t: float) -> dict[str, float]:
        st = self._states["robot_out"]
        idle = self.estopped(t) or self.upstream_blocked("robot_out", t)
        hot = st.overheat_since is not None and t >= st.overheat_since
        servo_t = (42.0 if idle else 61.0)
        if hot:
            servo_t = 94.0 + min(6.0, (t - st.overheat_since) / 120.0)
        return {
            "servo_current_a": (4.0 if idle else
                                12.0 + 6.0 * self._stroke_pulse(t)
                                + (5.0 if hot else 0.0)) + self._noise(0.4),
            "temp": servo_t + 1.0 * math.sin(t / 200.0) + self._noise(0.4),
            "vibration": (0.3 if idle else 1.8 + (1.2 if hot else 0.0))
                         + self._noise(0.1),
        }

    def _values_hydraulic(self, t: float) -> dict[str, float]:
        wear = self._wear_ramp("hydraulic", t)
        idle = self.estopped(t)
        return {
            "oil_temp": (38.0 if idle else 48.0) + 8.0 * wear
                        + 0.6 * math.sin(t / 300.0) + self._noise(0.2),
            "oil_pressure_bar": (0.0 if idle else
                                 205.0 + 12.0 * math.sin(t / 9.0)
                                 - 10.0 * wear) + self._noise(1.5),
            "pump_vibration": (0.4 if idle else 2.3 + 1.4 * wear)
                              + self._noise(0.1),
        }