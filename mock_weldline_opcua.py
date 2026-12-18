"""Robotic welding-assembly line mock OPC UA source for Oxpecker user testing.

NOT for production — emulates a shop-floor OPC UA server exposing a 5-robot
weld/assembly line, each arm carrying a distinct fault or characteristic so
Oxpecker's analytics land on distinct verdicts:

  arm1   healthy    weld-assembly robot #1 — all metrics in nominal bands
  arm2   warn       weld robot #2 — gearbox wear, vibration above warn_max
  arm3   critical   weld robot #3 — servo motor overheating above crit_max
  arm4   partial    transfer robot #4 — slow PLC, ~1.5 s tick vs 1.0 s sampling
                    -> coverage ~0.67 (below the 0.8 threshold)
  arm5   trend      weld robot #5 — temperature creeping up through warn_max
                    -> change point / trend verdict

Node layout: one namespace "urn:oxpecker:mock" (idx=2), one object per robot,
one Double variable per metric with a deterministic uint32 NodeId.

Run:  python mock_weldline_opcua.py [--port 4841]
"""

from __future__ import annotations

import argparse
import asyncio
import math
import random

from asyncua import Server, ua

NAMESPACE_URI = "urn:oxpecker:mock"
BIND_HOST = "127.0.0.1"

DEVICE_ORDER = ["arm1", "arm2", "arm3", "arm4", "arm5"]


def _gen(base, amp=0.0, period_s=0.0, drift_per_s=0.0, noise=0.0):
    """Return a value(t) = base + amp*sin(2π t/period) + drift*t ± noise."""

    def f(t):
        v = base
        if amp and period_s:
            v += amp * math.sin(2.0 * math.pi * t / period_s)
        v += drift_per_s * t
        v += random.uniform(-noise, noise)
        return round(v, 3)

    return f


DEVICES: dict[str, dict] = {
    # healthy: temp ~62 (norm_max 68), vibration ~2.2 (norm_max 3.0),
    # torque ~148 Nm in-band, hold current nominal
    "arm1": {
        "tick_s": 1.0,
        "metrics": {
            "temp": _gen(62.0, amp=1.0, period_s=30.0, noise=0.4),
            "vibration": _gen(2.2, amp=0.3, period_s=50.0, noise=0.15),
            "servo_current_a": _gen(6.5, amp=0.5, period_s=45.0, noise=0.2),
        },
    },
    # warn: vibration ~3.6 sits between warn_max 3.4 and crit_max 4.6
    "arm2": {
        "tick_s": 1.0,
        "metrics": {
            "temp": _gen(63.0, amp=1.0, period_s=32.0, noise=0.4),
            "vibration": _gen(3.7, amp=0.4, period_s=40.0, noise=0.2),
            "servo_current_a": _gen(7.0, amp=0.5, period_s=45.0, noise=0.2),
        },
    },
    # critical: temp ~93 sits above crit_max 88
    "arm3": {
        "tick_s": 1.0,
        "metrics": {
            "temp": _gen(93.0, amp=1.5, period_s=28.0, noise=0.5),
            "vibration": _gen(3.0, amp=0.4, period_s=50.0, noise=0.2),
            "servo_current_a": _gen(9.0, amp=0.6, period_s=42.0, noise=0.3),
        },
    },
    # partial coverage: ticks slower than sampling (1.5 s vs 1.0 s)
    "arm4": {
        "tick_s": 1.5,
        "metrics": {
            "temp": _gen(60.0, amp=1.0, period_s=30.0, noise=0.4),
            "vibration": _gen(2.0, amp=0.3, period_s=50.0, noise=0.15),
        },
    },
    # trend / change point: temp drifts from 60 upward ~0.1 °C/s -> crosses
    # warn_max 65 within ~1-2 windows and keeps climbing
    "arm5": {
        "tick_s": 1.0,
        "metrics": {
            "temp": _gen(60.0, drift_per_s=0.10, amp=0.8, period_s=40.0, noise=0.4),
            "vibration": _gen(2.5, amp=0.3, period_s=55.0, noise=0.2),
        },
    },
}


async def _update_device(device_id: str, nodes: dict[str, "ua.Node"],
                         delay: float) -> None:
    """Periodically re-stamp every metric node (SourceTimestamp = now)."""
    t0 = asyncio.get_event_loop().time()
    while True:
        t = asyncio.get_event_loop().time() - t0
        for key, node in nodes.items():
            fn = DEVICES[device_id]["metrics"][key]
            await node.set_value(fn(t))
        await asyncio.sleep(delay)


async def main(port: int) -> None:
    srv = Server()
    srv.set_endpoint(f"opc.tcp://{BIND_HOST}:{port}")
    srv.set_server_name("oxpecker-mock-weldline")
    srv.set_security_IDs(["Anonymous"])
    await srv.init()
    idx = await srv.register_namespace(NAMESPACE_URI)

    tasks: list[asyncio.Task] = []
    created: list[str] = []

    for di, device_id in enumerate(DEVICE_ORDER):
        base = 20000 + di * 100
        obj = await srv.nodes.objects.add_object(idx, device_id)
        nodes: dict[str, "ua.Node"] = {}
        for slot, key in enumerate(DEVICES[device_id]["metrics"], start=1):
            nodeid = ua.NodeId(base + slot, idx)
            node = await obj.add_variable(nodeid, key, 0.0)
            await node.set_writable()
            nodes[key] = node
            created.append(f"  {device_id}.{key:16s} -> ns={idx};i={base + slot}")
        tasks.append(asyncio.create_task(
            _update_device(device_id, nodes, DEVICES[device_id]["tick_s"])))

    await srv.start()
    print(f"[mock-weldline] listening  opc.tcp://{BIND_HOST}:{port}"
          f"  namespace='{NAMESPACE_URI}' (ns={idx})", flush=True)
    print(f"[mock-weldline] robots  ({len(DEVICES)}):", flush=True)
    for line in created:
        print(line, flush=True)
    print("[mock-weldline] Ctrl+C to stop", flush=True)

    try:
        await asyncio.Event().wait()
    finally:
        for task in tasks:
            task.cancel()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=4841)
    args = parser.parse_args()
    asyncio.run(main(args.port))
