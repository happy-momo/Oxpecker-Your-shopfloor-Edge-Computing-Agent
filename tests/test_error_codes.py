"""0.8.9 error-code contract — stable machine codes on the envelope.

The HMI localizes by ``code`` and falls back to the English ``error`` text
when a code is unknown (hmi/src/i18n/apiMsg.ts). These tests pin the
contract from both ends: the envelope shape and the OxError message table.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent.parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from oxpecker.errors import OxError, safe_error_params, safe_error_text  # noqa: E402


# --------------------------------------------------------------------- #
# envelope: `code` rides only when set — old clients see the exact shape
# --------------------------------------------------------------------- #
def _cfg_file(tmp: Path) -> Path:
    cfg = {
        "workspace": str(tmp / "ws"),
        "assets": [{
            "asset_id": "pump1", "name": "p", "window_s": 60,
            "sample_freq_s": 1.0,
            "metrics": [{"key": "temp", "unit": "degC", "norm_max": 68,
                         "persist": 5}],
        }],
        "sources": [{"kind": "opcua", "asset_id": "pump1",
                     "url": "opc.tcp://127.0.0.1:48400",
                     "params": {"node_map": {"temp": "ns=2;s=T"}}}],
    }
    p = tmp / "config.json"
    p.write_text(__import__("json").dumps(cfg), encoding="utf-8")
    return p


def test_fail_without_code_has_no_code_key(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    client = TestClient(create_app(_cfg_file(tmp_path)))
    # a failure with no machine code keeps the legacy envelope shape —
    # no "code" key at all (report download of a nonexistent date)
    r = client.get("/api/assets/pump1/reports/1900-01-01")
    body = r.json()
    assert body["ok"] is False
    assert body["error"]
    assert "code" not in body


def test_fail_with_code_rides_code(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    client = TestClient(create_app(_cfg_file(tmp_path)))
    # unknown asset on the read surface carries cfg_unknown_asset
    r = client.get("/api/assets/does-not-exist")
    body = r.json()
    assert body["ok"] is False
    assert body["code"] == "cfg_unknown_asset"


def test_ok_response_has_no_code_key(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    client = TestClient(create_app(_cfg_file(tmp_path)))
    r = client.get("/api/assets")
    assert r.json()["ok"] is True
    assert "code" not in r.json()


# --------------------------------------------------------------------- #
# write-guard 403s carry codes (loopback-bind topology from 0.8.8)
# --------------------------------------------------------------------- #
def test_write_guard_403_code(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    client = TestClient(create_app(_cfg_file(tmp_path)))  # default bind 0.0.0.0, no PIN
    r = client.post("/api/assets/pump1/feedback", json={"note": "x"})
    assert r.status_code == 403
    assert r.json()["code"] == "http_pin_required_write"


def test_config_guard_403_code(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    client = TestClient(create_app(_cfg_file(tmp_path)))
    r = client.post("/api/assets", json={})
    assert r.status_code == 403
    assert r.json()["code"] == "http_pin_required_configuration"


# --------------------------------------------------------------------- #
# OxError: English str(), .code attribute, unknown code fails loudly
# --------------------------------------------------------------------- #
def test_oxerror_renders_template_and_carries_code() -> None:
    err = OxError("cfg_metric_threshold_finite", metric="temp")
    assert err.code == "cfg_metric_threshold_finite"
    assert str(err) == "Metric temp threshold values must be finite numbers"
    # isinstance ValueError — existing except chains keep working
    with pytest.raises(ValueError, match="finite numbers"):
        raise err


def test_oxerror_plain_template() -> None:
    err = OxError("ingest_mqtt_metadata")
    assert err.code == "ingest_mqtt_metadata"
    assert str(err) == "MQTT URL must not point at a cloud metadata service"


def test_oxerror_unknown_code_raises_keyerror() -> None:
    with pytest.raises(KeyError, match="unknown OxError code"):
        OxError("definitely_not_a_code")


# --------------------------------------------------------------------- #
# every _MSG template renders: no dangling {placeholder} at runtime
# --------------------------------------------------------------------- #
def test_all_msg_templates_render() -> None:
    from oxpecker.errors import _MSG

    fmt_args = {
        "cls": "X", "metric": "m", "key": "k", "band": "warn", "kind": "REST",
        "params": "p", "prefix": "http://", "name": "scale", "area": "coils",
        "start": 0, "exc_type": "E", "cap": 120, "lo": 1.0, "hi": 2.0,
        "reason": "r", "limit": 600, "ids": "a1, a2", "status": 500,
    }
    for code, tpl in _MSG.items():
        try:
            rendered = tpl.format(**fmt_args)
        except (KeyError, IndexError, ValueError) as exc:
            pytest.fail(f"{code}: template {tpl!r} does not render: {exc}")
        assert rendered
        # a rendered message must not leak a bare {placeholder}
        assert "{" not in rendered or code in (
            # templates legitimately containing braces would go here
        ), f"{code}: rendered text still contains a brace: {rendered!r}"


# --------------------------------------------------------------------- #
# safe_error_params: Modbus area coordinates are operator input — a fixed
# enum plus a range-checked address; everything else stays empty
# --------------------------------------------------------------------- #
@pytest.mark.parametrize("code", [
    "disc_modbus_area_read", "disc_modbus_area_error", "disc_modbus_area_incomplete",
])
def test_safe_params_pass_valid_modbus_coordinates(code: str) -> None:
    err = OxError(code, area="holding_registers", start=120)
    assert safe_error_params(err) == {"area": "holding_registers", "start": 120}


@pytest.mark.parametrize("fmt", [
    {"area": "secret_registers", "start": 0},   # area outside the enum
    {"area": "coils", "start": -1},             # address below range
    {"area": "coils", "start": 65536},          # address above range
    {"area": "coils", "start": True},           # bool is not an address
    {"area": "coils", "start": "12"},           # string is not an address
])
def test_safe_params_reject_invalid_modbus_coordinates(fmt: dict) -> None:
    assert safe_error_params(OxError("disc_modbus_area_read", **fmt)) == {}


def test_safe_params_reject_missing_coordinate() -> None:
    err = OxError("disc_modbus_area_read", area="coils", start=0)
    err.fmt.pop("start")  # raise sites always pass both; guard the accessor anyway
    assert safe_error_params(err) == {}


def test_safe_params_empty_for_codes_without_allowlist() -> None:
    assert safe_error_params(OxError("disc_mqtt_auth")) == {}
    assert safe_error_params(OxError("disc_modbus_connect")) == {}
    assert safe_error_params(RuntimeError("secret detail")) == {}


# --------------------------------------------------------------------- #
# safe_error_text: OxError renders its curated template; any other
# exception reduces to its type name — raw provider text never echoes
# --------------------------------------------------------------------- #
def test_safe_error_text_renders_curated_template() -> None:
    err = OxError("disc_mqtt_auth")
    assert safe_error_text(err) == str(err)
    assert "username/password" in safe_error_text(err)


def test_safe_error_text_never_echoes_raw_exception_message() -> None:
    raw = RuntimeError("connect to mqtt://user:pass@broker.internal failed")
    text = safe_error_text(raw)
    assert text == "Connector raised RuntimeError"
    assert "broker.internal" not in text
    assert "pass" not in text

