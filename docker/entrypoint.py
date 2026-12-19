"""Container entrypoint — start the press-line simulator for the demo config.

A bare `docker run` (no config bind-mount) boots the built-in demo fleet. Since
0.10.0 the demo is fed by the EXTERNAL press-line OPC UA simulator over the
real ingest path, so the entrypoint spawns it as a child process bound to
loopback INSIDE the container before exec'ing the web server. A user-supplied
config without ``"demo": true`` never starts the simulator. The compose `sim`
profile does NOT use this file — it overrides the entrypoint with
`python -m simulation.pressline` directly.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
from pathlib import Path

CONFIG = Path("/app/config.json")
SIM_PORT = 4840


def _demo_config() -> bool:
    try:
        return bool(json.loads(CONFIG.read_text(encoding="utf-8")).get("demo"))
    except (OSError, ValueError):
        return False


def main() -> None:
    sim: subprocess.Popen | None = None
    if _demo_config():
        sim = subprocess.Popen(
            [sys.executable, "-m", "simulation.pressline",
             "--bind", "127.0.0.1", "--port", str(SIM_PORT)],
            cwd="/app",
        )
        print(f"[entrypoint] demo config detected — press-line simulator "
              f"started (pid {sim.pid}, opc.tcp://127.0.0.1:{SIM_PORT})",
              flush=True)

    cmd = ["oxpecker", "web", str(CONFIG), "--host", "0.0.0.0", "--port", "8000"]
    proc = subprocess.Popen(cmd, cwd="/app")

    def _forward(signum: int, _frame: object) -> None:
        proc.send_signal(signum)

    signal.signal(signal.SIGTERM, _forward)
    signal.signal(signal.SIGINT, _forward)
    try:
        code = proc.wait()
    finally:
        if sim is not None:
            sim.terminate()
            try:
                sim.wait(timeout=5)
            except subprocess.TimeoutExpired:
                sim.kill()
    sys.exit(code)


if __name__ == "__main__":
    main()