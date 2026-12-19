"""CI smoke: the press-line simulator answers a REAL OpcUaSource pull.

Starts `python -m simulation.pressline` as a subprocess (exactly how the
container entrypoint and the installers run it), waits for the port, then
pulls a live window through the production connector and asserts samples,
metric coverage and fresh SourceTimestamps. No docker needed.

Run:  python scripts/sim_smoke.py
"""

from __future__ import annotations

import asyncio
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from oxpecker.config.model import SourceKind, SourceSpec  # noqa: E402
from oxpecker.ingest.opcua import OpcUaSource  # noqa: E402
from simulation.pressline.server import node_id_for  # noqa: E402

# metrics of press_op20 as mapped in config.sample.json
NODE_MAP = {
    "slide_vibration": node_id_for("OP20_DrawPress", "SlideVibration"),
    "oil_temp": node_id_for("OP20_DrawPress", "OilTemp"),
    "motor_current_a": node_id_for("OP20_DrawPress", "MotorCurrent"),
    "cycle_time_s": node_id_for("OP20_DrawPress", "CycleTime"),
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_port(port: int, proc: subprocess.Popen, timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"simulator exited early (code {proc.returncode})")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.5)
    raise SystemExit(f"simulator did not listen on port {port} within {timeout_s}s")


async def _pull_window(endpoint: str) -> None:
    spec = SourceSpec(
        kind=SourceKind.OPCUA,
        asset_id="press_op20",
        url=endpoint,
        poll_interval_s=1.0,
        params={"node_map": dict(NODE_MAP)},
    )
    src = OpcUaSource(spec)
    try:
        # warm-up: first pull starts the background poll loop
        now = datetime.now(UTC)
        await src.pull(now - timedelta(seconds=1), now)
        await asyncio.sleep(12)
        end = datetime.now(UTC)
        samples = await src.pull(end - timedelta(seconds=10), end)
    finally:
        await src.aclose()

    assert len(samples) >= 6, f"expected >=6 samples in 10 s @1 Hz, got {len(samples)}"
    for metric in NODE_MAP:
        present = [s for s in samples if metric in s]
        assert len(present) >= 5, f"metric {metric}: only {len(present)} samples"
        for s in present:
            assert isinstance(s[metric], (int, float)), f"{metric} not numeric: {s}"
    # SourceTimestamp semantics: samples must be recent, not epoch defaults
    newest = max(datetime.fromisoformat(s["ts"]) for s in samples)
    age = (datetime.now(UTC) - newest).total_seconds()
    assert age < 10, f"newest sample too old: {age:.1f}s"
    print(f"[sim-smoke] OK: {len(samples)} samples, 4/4 metrics, newest {age:.1f}s old")


def main() -> None:
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "simulation.pressline",
         "--bind", "127.0.0.1", "--port", str(port), "--scenario", "story"],
        cwd=REPO_ROOT,
    )
    try:
        _wait_port(port, proc)
        asyncio.run(_pull_window(f"opc.tcp://127.0.0.1:{port}"))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()