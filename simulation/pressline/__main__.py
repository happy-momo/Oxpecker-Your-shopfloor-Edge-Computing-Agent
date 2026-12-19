"""Run the press-line simulator: python -m simulation.pressline [options]."""

from __future__ import annotations

import argparse
import asyncio
import sys

from .model import DEVICES, SCENARIOS, PressLineModel
from .server import PressLineServer, node_id_for


async def _run(args: argparse.Namespace) -> None:
    model = PressLineModel(scenario=args.scenario, seed=args.seed)
    srv = PressLineServer(model=model, bind=args.bind, port=args.port)
    await srv.start()
    print(f"[pressline] listening  {srv.endpoint}  scenario={args.scenario} "
          f"seed={args.seed}", flush=True)
    for dev in DEVICES:
        print(f"[pressline] {dev.asset_id:12s} tick={dev.tick_s}s  {dev.display_name}",
              flush=True)
        for m in dev.metrics:
            print(f"    {m.key:18s} -> {node_id_for(dev.station, m.browse_name)}"
                  f"  [{m.unit}]", flush=True)
    print("[pressline] Ctrl+C to stop", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await srv.stop()


def main() -> None:
    parser = argparse.ArgumentParser(prog="simulation.pressline")
    parser.add_argument("--port", type=int, default=4840)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--scenario", choices=SCENARIOS, default="story")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()