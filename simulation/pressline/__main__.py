"""Run the press-line simulator: python -m simulation.pressline [options].

Four protocol interfaces expose the SAME deterministic physics:

    --protocol opcua   (default) OPC UA server, port 4840
    --protocol modbus  Modbus TCP server, port 5020 (registers.py layout)
    --protocol mqtt    publisher to an external broker (port 1883);
                       --with-broker embeds a pure-Python amqtt broker
    --protocol rest    REST/historians server, port 8090
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from .model import DEVICES, SCENARIOS, PressLineModel
from .server import PressLineServer, node_id_for

_DEFAULT_PORTS = {"opcua": 4840, "modbus": 5020, "mqtt": 1883, "rest": 8090}


def _print_devices() -> None:
    for dev in DEVICES:
        print(f"[pressline] {dev.asset_id:12s} tick={dev.tick_s}s  {dev.display_name}",
              flush=True)


async def _run_opcua(args: argparse.Namespace, model: PressLineModel) -> None:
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


async def _run_modbus(args: argparse.Namespace, model: PressLineModel) -> None:
    from . import registers
    from .modbus_server import PressLineModbusServer

    srv = PressLineModbusServer(model=model, bind=args.bind, port=args.port)
    await srv.start()
    print(f"[pressline] listening  {srv.url}  scenario={args.scenario} "
          f"seed={args.seed}", flush=True)
    for dev in DEVICES:
        print(f"[pressline] {dev.asset_id:12s} unit_id={registers.UNIT_IDS[dev.asset_id]}"
              f"  tick={dev.tick_s}s  {dev.display_name}", flush=True)
        for key, spec in registers.REGISTER_MAP[dev.asset_id].items():
            kind = spec.data_type + (f" x{spec.scale:g}" if spec.scale != 1.0 else "")
            print(f"    hr[{spec.address:4d}] {key:18s} {kind}", flush=True)
        print(f"    co[{registers.STATUS_COILS[dev.asset_id]:4d}] running"
              "            bool", flush=True)
    print("[pressline] Ctrl+C to stop", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await srv.stop()


async def _run_mqtt(args: argparse.Namespace, model: PressLineModel) -> None:
    from .mqtt_publisher import PressLineMqttPublisher, topic_for

    broker = None
    broker_url = args.broker
    if args.with_broker:
        from amqtt.broker import Broker

        broker = Broker({
            "listeners": {"default": {
                "type": "tcp", "bind": f"{args.bind}:{args.port}",
            }},
            # 'plugins' config style — 'topic-check' is deprecated in amqtt.
            # Anonymous auth, no topic plugin (all topics allowed), no
            # BrokerSysPlugin ($SYS stats unused by the demo).
            "plugins": {
                "amqtt.plugins.authentication.AnonymousAuthPlugin": {
                    "allow_anonymous": True,
                },
            },
        })
        await broker.start()
        broker_url = f"mqtt://{args.bind}:{args.port}"
        print(f"[pressline] embedded amqtt broker  {broker_url}"
              "  (demo/tests only — production: mosquitto/EMQX)", flush=True)
    pub = PressLineMqttPublisher(model=model, broker_url=broker_url)
    await pub.start()
    print(f"[pressline] publishing  {broker_url}  scenario={args.scenario} "
          f"seed={args.seed}", flush=True)
    _print_devices()
    for dev in DEVICES:
        print(f"    topic {topic_for(dev.asset_id)}"
              '  {"timestamp": <epoch_s>, "payload": {metrics, mode, fault_code}}',
              flush=True)
    print("[pressline] Ctrl+C to stop", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await pub.stop()
        if broker is not None:
            await broker.shutdown()


async def _run_rest(args: argparse.Namespace, model: PressLineModel) -> None:
    from .rest_server import PressLineRestServer

    srv = PressLineRestServer(model=model, bind=args.bind, port=args.port,
                              api_key=args.api_key)
    await srv.start()
    auth = "  X-API-Key required" if args.api_key else ""
    print(f"[pressline] listening  {srv.base_url}  scenario={args.scenario} "
          f"seed={args.seed}{auth}", flush=True)
    print(f"[pressline] GET {srv.base_url}/api/assets", flush=True)
    _print_devices()
    for dev in DEVICES:
        print(f"    GET {srv.samples_url(dev.asset_id)}?start=<iso>&end=<iso>",
              flush=True)
    print("[pressline] Ctrl+C to stop", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await srv.stop()


_RUNNERS = {
    "opcua": _run_opcua,
    "modbus": _run_modbus,
    "mqtt": _run_mqtt,
    "rest": _run_rest,
}


async def _run(args: argparse.Namespace) -> None:
    model = PressLineModel(scenario=args.scenario, seed=args.seed)
    await _RUNNERS[args.protocol](args, model)


def main() -> None:
    parser = argparse.ArgumentParser(prog="simulation.pressline")
    parser.add_argument("--protocol", choices=tuple(_DEFAULT_PORTS), default="opcua")
    parser.add_argument("--port", type=int, default=None,
                        help="default per protocol: 4840/5020/1883/8090")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--scenario", choices=SCENARIOS, default="story")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--broker", default="mqtt://127.0.0.1:1883",
                        help="mqtt: external broker url")
    parser.add_argument("--with-broker", action="store_true",
                        help="mqtt: embed an amqtt broker at --bind:--port")
    parser.add_argument("--api-key", default="",
                        help="rest: require this X-API-Key header")
    args = parser.parse_args()
    if args.port is None:
        args.port = _DEFAULT_PORTS[args.protocol]
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()