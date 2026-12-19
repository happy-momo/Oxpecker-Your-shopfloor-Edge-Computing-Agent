"""Open-source onboarding batch: the SPA-missing guidance page.

A first-time user who runs `oxpecker web` without building the HMI must get
an actionable HTML page at `/` (build command / Docker image / API links),
not a bare JSON hint. The built-SPA path is covered by test_fixes.py.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient


def _write_config(tmp: Path) -> Path:
    cfg = {
        "workspace": str(tmp / "ws"),
        "hmi_host": "127.0.0.1",
        "hmi_pin": "none",
        "assets": [{"asset_id": "pump1", "name": "test pump", "window_s": 60,
                    "sample_freq_s": 1.0,
                    "metrics": [{"key": "temp", "unit": "degC", "norm_max": 68,
                                 "warn_max": 90, "crit_max": 95,
                                 "persist": 5, "min_samples": 30}]}],
        "sources": [{"kind": "opcua", "asset_id": "pump1",
                     "url": "opc.tcp://127.0.0.1:48400",
                     "params": {"node_map": {"temp": "ns=2;s=T"}}}],
        "data_freshness_s": 1800,
    }
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def test_root_serves_guidance_html_when_hmi_not_built(
        tmp_path: Path, monkeypatch) -> None:
    import oxpecker.server.app as app_module

    class NullGateway:
        async def astart(self): pass

        async def aclose(self): pass

    missing = tmp_path / "no-such-dist"
    monkeypatch.setattr(app_module, "_DIST", missing)

    app = app_module.create_app(_write_config(tmp_path), gateway=NullGateway())
    c = TestClient(app)
    r = c.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    body = r.text
    # actionable content: build command, image alternative, API links, path
    assert "npm ci &amp;&amp; npm run build" in body
    assert "ghcr.io/happy-momo/oxpecker" in body
    assert "/docs" in body and "/api/health" in body
    assert str(missing) in body
    # the API surface is unaffected by the missing bundle
    assert c.get("/api/health").status_code == 200