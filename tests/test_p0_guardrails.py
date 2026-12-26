"""P0 config-PATCH guardrails: backup + int type preservation.

The threshold PATCH is the only endpoint that writes the live config file; a
bad band edited at midnight must be one `cp` away from recovery, and an int
input (68) must not drift to 68.0 in the JSON (a walkthrough regression that
rewrote every future diff as a type change).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from oxpecker.server.router_assets import _backup_config  # noqa: E402


def test_backup_creates_timestamped_copy(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text('{"assets": []}', encoding="utf-8")
    bak = _backup_config(cfg)
    assert bak is not None and bak.exists()
    assert bak.name.startswith("config.json.bak-")
    assert json.loads(bak.read_text(encoding="utf-8")) == {"assets": []}


def test_backup_keeps_only_five(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    for _ in range(7):
        _backup_config(cfg)
    baks = sorted(tmp_path.glob("config.json.bak-*"))
    assert len(baks) == 5


def test_backup_returns_none_when_missing(tmp_path: Path) -> None:
    assert _backup_config(tmp_path / "nope.json") is None


class _Stub:
    """Minimal gateway stub (same shape test_server.py uses)."""
    async def astart(self): pass
    async def aclose(self): pass
    async def run(self, prompt, **kw): return {}


def _thresholds_config(tmp: Path) -> Path:
    metric = {"key": "temp", "unit": "degC", "norm_max": 68,
              "warn_max": 90, "crit_max": 95, "persist": 5, "min_samples": 30}
    cfg = {"workspace": str(tmp / "ws"), "hmi_host": "127.0.0.1",
           "hmi_pin": "none",
           "assets": [{"asset_id": "pump1", "name": "p", "window_s": 60,
                       "sample_freq_s": 1.0, "metrics": [metric]}],
           "sources": [{"kind": "opcua", "asset_id": "pump1",
                        "url": "opc.tcp://127.0.0.1:48400",
                        "params": {"node_map": {"temp": "ns=2;s=T"}}}]}
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def test_patch_preserves_int_type(tmp_path: Path) -> None:
    """68 → 68.0 drifted int to float in the demo walkthrough; the PATCH must
    write back the same JSON type the operator's value implies."""
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    cfg = _thresholds_config(tmp_path)
    client = TestClient(create_app(cfg, gateway=_Stub()))
    r = client.patch("/api/assets/pump1/metrics/temp/thresholds",
                     json={"warn_max": 68})
    assert r.status_code == 200, r.text
    raw = json.loads(cfg.read_text(encoding="utf-8"))
    m = raw["assets"][0]["metrics"][0]
    assert m["warn_max"] == 68
    assert isinstance(m["warn_max"], int), f"int drifted to {type(m['warn_max'])}"
    # and a real fractional value still lands as float
    r2 = client.patch("/api/assets/pump1/metrics/temp/thresholds",
                      json={"warn_max": 68.5})
    assert r2.status_code == 200
    m2 = json.loads(cfg.read_text(encoding="utf-8"))["assets"][0]["metrics"][0]
    assert m2["warn_max"] == 68.5 and isinstance(m2["warn_max"], float)


def test_patch_creates_backup_before_write(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    cfg = _thresholds_config(tmp_path)
    client = TestClient(create_app(cfg, gateway=_Stub()))
    r = client.patch("/api/assets/pump1/metrics/temp/thresholds",
                     json={"warn_max": 85})
    assert r.status_code == 200
    baks = list(tmp_path.glob("config.json.bak-*"))
    assert len(baks) == 1, "PATCH must snapshot the config aside before writing"
    old = json.loads(baks[0].read_text(encoding="utf-8"))
    assert old["assets"][0]["metrics"][0]["warn_max"] == 90, \
        "backup holds the PRE-edit value"


def test_noop_patch_writes_no_backup(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    cfg = _thresholds_config(tmp_path)
    client = TestClient(create_app(cfg, gateway=_Stub()))
    r = client.patch("/api/assets/pump1/metrics/temp/thresholds",
                     json={"warn_max": 90})  # same as current → no changes
    assert r.status_code == 200
    assert not list(tmp_path.glob("config.json.bak-*")), \
        "a no-op edit must not churn backups"


# --------------------------------------------------------------------- #
# single-file bind mount: the documented `-v ./config.json:/app/config.json`
# deployment. /app is root-owned (tmp creation → EACCES for uid 10001) and
# os.replace onto a mountpoint → EBUSY; only the mount inode itself is
# writable. Live-journey regression: asset create died with
# "[Errno 13] Permission denied: '/app/config.json.tmp'".

def test_persist_falls_back_inplace_when_tmp_denied(
        tmp_path: Path, monkeypatch) -> None:
    import errno
    from oxpecker.core.asset_store import persist_config_json

    cfg = tmp_path / "config.json"
    cfg.write_text('{"assets": []}', encoding="utf-8")
    real_write = Path.write_text

    def deny_tmp(self: Path, *a, **kw):
        if self.name.endswith(".tmp"):
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_write(self, *a, **kw)

    monkeypatch.setattr(Path, "write_text", deny_tmp)
    mode = persist_config_json(cfg, '{"assets": [1]}')
    assert mode == "inplace"
    assert json.loads(cfg.read_text(encoding="utf-8")) == {"assets": [1]}


def test_persist_falls_back_inplace_when_replace_busy(
        tmp_path: Path, monkeypatch) -> None:
    import errno
    import oxpecker.core.asset_store as store

    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")

    def busy(tmp, target, **kw):
        raise OSError(errno.EBUSY, "Device or resource busy", str(target))

    monkeypatch.setattr(store, "_replace_retry", busy)
    mode = store.persist_config_json(cfg, '{"x": 2}')
    assert mode == "inplace"
    assert json.loads(cfg.read_text(encoding="utf-8")) == {"x": 2}
    assert not list(tmp_path.glob("*.tmp")), "tmp must not leak on fallback"


def test_persist_inplace_failure_gives_mount_hint(
        tmp_path: Path, monkeypatch) -> None:
    import errno
    from oxpecker.core.asset_store import persist_config_json

    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    real_write = Path.write_text
    real_open = open

    def deny_tmp(self: Path, *a, **kw):
        if self.name.endswith(".tmp"):
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_write(self, *a, **kw)

    def ro_open(file, mode="r", *a, **kw):
        if str(file) == str(cfg) and "w" in mode:
            raise OSError(errno.EROFS, "Read-only file system", str(file))
        return real_open(file, mode, *a, **kw)

    monkeypatch.setattr(Path, "write_text", deny_tmp)
    monkeypatch.setattr("builtins.open", ro_open)
    try:
        persist_config_json(cfg, "{}")
        raise AssertionError("expected RuntimeError")
    except RuntimeError as exc:
        assert "bind mount" in str(exc) and "DIRECTORY" in str(exc)


def test_patch_thresholds_survives_single_file_mount(
        tmp_path: Path, monkeypatch) -> None:
    """End-to-end: the threshold PATCH lands on disk even when the config
    behaves like a single-file bind mount (no tmp file, no replace)."""
    import errno
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    cfg = _thresholds_config(tmp_path)
    real_write = Path.write_text

    def deny_tmp(self: Path, *a, **kw):
        if self.name == "config.json.tmp":
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_write(self, *a, **kw)

    monkeypatch.setattr(Path, "write_text", deny_tmp)
    client = TestClient(create_app(cfg, gateway=_Stub()))
    r = client.patch("/api/assets/pump1/metrics/temp/thresholds",
                     json={"warn_max": 85})
    assert r.status_code == 200, r.text
    m = json.loads(cfg.read_text(encoding="utf-8"))["assets"][0]["metrics"][0]
    assert m["warn_max"] == 85
