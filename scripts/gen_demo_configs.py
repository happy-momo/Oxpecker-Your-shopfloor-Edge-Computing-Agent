"""Regenerate config.demo.mixed.json from config.demo.json + registers.py.

The mixed demo keeps the demo assets VERBATIM (metrics, thresholds,
scenario notes) and only rewrites the sources section:

    press_op20 / press_op30 -> Modbus TCP   (register_map from registers.py)
    robot_out / hydraulic   -> MQTT         (Sparkplug-B-style envelope)
    destacker / shuttle     -> REST         (historians, response_path=data)
    press_op40 / press_op50 -> OPC UA       (unchanged reference pair)

The Modbus register maps are GENERATED, never hand-copied — rerun this
script after touching registers.py and diff the result.

Run:  python scripts/gen_demo_configs.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from simulation.pressline import registers  # noqa: E402
from simulation.pressline.mqtt_publisher import topic_for  # noqa: E402
from simulation.pressline.server import node_id_for  # noqa: E402
from simulation.pressline.model import DEVICE_BY_ID  # noqa: E402

_PROTOCOLS = {
    "press_op20": "modbus",
    "press_op30": "modbus",
    "robot_out": "mqtt",
    "hydraulic": "mqtt",
    "destacker": "rest",
    "shuttle": "rest",
    "press_op40": "opcua",
    "press_op50": "opcua",
}


def _source(asset_id: str) -> dict:
    protocol = _PROTOCOLS[asset_id]
    if protocol == "modbus":
        return {
            "kind": "modbus",
            "asset_id": asset_id,
            "url": "modbus://127.0.0.1:5020",
            "poll_interval_s": 1.0,
            "params": {
                "unit_id": registers.UNIT_IDS[asset_id],
                "register_map": registers.register_map_params(asset_id),
            },
        }
    if protocol == "mqtt":
        return {
            "kind": "mqtt",
            "asset_id": asset_id,
            "url": "mqtt://127.0.0.1:1883",
            "topic": topic_for(asset_id),
            "params": {
                "qos": 0,
                "timestamp_field": "timestamp",
                "response_path": "payload",
            },
        }
    if protocol == "rest":
        return {
            "kind": "rest",
            "asset_id": asset_id,
            "url": f"http://127.0.0.1:8090/api/assets/{asset_id}/samples",
            "poll_interval_s": 1.0,
            "params": {"response_path": "data"},
        }
    dev = DEVICE_BY_ID[asset_id]
    return {
        "kind": "opcua",
        "asset_id": asset_id,
        "url": "opc.tcp://127.0.0.1:4840",
        "poll_interval_s": 1.0,
        "params": {
            "node_map": {
                m.key: node_id_for(dev.station, m.browse_name)
                for m in dev.metrics
            },
        },
    }


def main() -> None:
    demo = json.loads((REPO_ROOT / "config.demo.json").read_text(encoding="utf-8"))
    asset_ids = [asset["asset_id"] for asset in demo["assets"]]
    if set(asset_ids) != set(_PROTOCOLS):
        raise SystemExit(f"demo assets changed: {asset_ids}")
    mixed = dict(demo)
    mixed["workspace"] = "workspace-demo-mixed"
    mixed["sources"] = [_source(asset_id) for asset_id in asset_ids]
    out = REPO_ROOT / "config.demo.mixed.json"
    out.write_text(json.dumps(mixed, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(f"[gen-demo] wrote {out.name}: "
          + ", ".join(f"{a}={_PROTOCOLS[a]}" for a in asset_ids))


if __name__ == "__main__":
    main()