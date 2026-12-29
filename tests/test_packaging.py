"""Packaging invariants that must not drift between release points.

These tests read files directly (no venv install, no importlib.metadata) so
they are deterministic and never stale: a wheel installed long ago cannot
shadow the source tree. They are the "release gate" that guarantees the
version a user sees is the version the repo ships.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from oxpecker import __version__

ROOT = Path(__file__).resolve().parents[1]


def _pyproject_version() -> str:
    m = re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    assert m, "pyproject.toml has no version line"
    return m.group(1)


def _changelog_head() -> str:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(r"^## (\S+)", text, re.M)
    assert m, "CHANGELOG has no leading version heading"
    return m.group(1)


def test_source_pyproject_changelog_versions_agree() -> None:
    """The three release markers must say the same thing."""
    assert __version__ == _pyproject_version()
    assert __version__ == _changelog_head()


def test_version_is_literal_semver() -> None:
    """A bare MAJOR.MINOR.PATCH (no prerelease/build metadata) — release CI
    tags `v${version}` and only that shape gets a `:latest` Docker tag."""
    assert re.match(r"^\d+\.\d+\.\d+$", __version__), \
        f"__version__ {__version__!r} is not bare MAJOR.MINOR.PATCH; " \
        "release tagging expects that form"


def test_quick_start_uses_repo_configs() -> None:
    """The README quick-start references configs that must exist at the root.
    This is the '60-second offline try' contract — breaking it breaks new users
    before they configure anything."""
    for name in ("config.sample.json", "config.demo.json", "nanobot.runtime.json"):
        assert (ROOT / name).exists(), f"README quick start references {name}, but it is missing at the repo root"


def test_shipped_configs_use_watermark_assembly() -> None:
    """Live zero-config smoke regression: config.demo.json omitted
    window_assembly, so the legacy full-window pull drained the OPC UA buffer
    every tick and the next 60 s window only saw the samples of the last
    monitor interval — coverage pinned at 0.5, every demo card stuck partial.
    Buffered connectors (OPC UA/MQTT) REQUIRE watermark assembly; both shipped
    configs must declare it."""
    for name in ("config.demo.json", "config.sample.json"):
        cfg = json.loads((ROOT / name).read_text(encoding="utf-8"))
        assert cfg.get("window_assembly") == "watermark", (
            f"{name} must use watermark assembly for its OPC UA sources")


def test_deploy_files_present() -> None:
    """The badges/README promise Docker + systemd; keep those artifacts real."""
    for rel in ("Dockerfile", "deploy/docker-compose.yml", "deploy/oxpecker.service", "deploy/README.md"):
        assert (ROOT / rel).exists(), f"deployment artifact missing: {rel}"

def test_dockerfile_boot_chain() -> None:
    """The container boot chain must survive argparse AND serve the SPA.

    Regression guards for image-only failures CI's build-only job let through:
    (1) the boot command used `serve --host/--port` flags that only `web`
    accepts — argparse exited on boot; (2) the HMI bundle was COPYed but
    never findable (no OXPECKER_HMI_DIST); (3) nanobot.runtime.json (the
    default defaults.config_path target) was absent from the image.
    Since 0.10.0 CMD runs docker/entrypoint.py, which spawns the demo
    press-line simulator then starts `oxpecker web` — the guards follow the
    chain into that file.
    """
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "entrypoint.py" in dockerfile, "CMD must run the demo-aware entrypoint"
    assert "COPY simulation ./simulation" in dockerfile, (
        "the zero-config demo needs the press-line simulator in the image")
    entry = (ROOT / "docker" / "entrypoint.py").read_text(encoding="utf-8")
    assert '"oxpecker", "web"' in entry, f"entrypoint must run `web`: {entry[:200]}"
    assert '"serve"' not in entry
    assert "simulation.pressline" in entry, "demo configs must start the simulator"
    assert "OXPECKER_HMI_DIST" in dockerfile, "HMI dist must be resolvable in-image"
    assert "COPY nanobot.runtime.json" in dockerfile, (
        "default runtime config must be in the image or the LLM gateway fails"
    )
    assert "USER oxpecker" in dockerfile, "runtime must not run as root"


def test_resolve_hmi_dist_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OXPECKER_HMI_DIST wins when it exists; falls back to repo layout."""
    from oxpecker.server import app as server_app

    # fake dist wins
    fake = tmp_path / "hmi" / "dist"
    fake.mkdir(parents=True)
    (fake / "index.html").write_text("<html></html>", encoding="utf-8")
    monkeypatch.setenv("OXPECKER_HMI_DIST", str(fake))
    assert server_app._resolve_hmi_dist() == fake

    # env pointing nowhere is ignored, repo checkout layout is used
    monkeypatch.setenv("OXPECKER_HMI_DIST", str(tmp_path / "missing"))
    assert server_app._resolve_hmi_dist().name == "dist"


def test_dist_resolves_in_repo_checkout() -> None:
    """The module-level _DIST must point at a real bundle in this checkout."""
    from oxpecker.server import app as server_app

    assert server_app._DIST.name == "dist"
    # hmi/dist is gitignored (built locally), so existence is env-dependent;
    # assert only that the path is the repo's hmi/, not site-packages/
    assert (server_app._DIST.parent / "package.json").exists()


# --------------------------------------------------------------------------- #
# CLI surface: --version flag + subprocess smoke (the class of failure that
# shipped a broken Docker CMD) + serve loop testability
# --------------------------------------------------------------------------- #
def test_cli_version_flag_matches_package_version() -> None:
    import subprocess
    import sys
    r = subprocess.run(
        [sys.executable, "-m", "oxpecker.cli", "--version"],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, r.stderr
    assert __version__ in r.stdout


def test_cli_setup_subprocess_smoke(tmp_path: Path) -> None:
    """A real subprocess run of the CLI entry (argparse -> _build -> setup).
    This is the layer the Docker CMD bug escaped through: in-process tests
    never exercise argparse's argument grammar."""
    import json
    import subprocess
    import sys

    cfg = {
        "workspace": str(tmp_path / "ws"),
        "assets": [{"asset_id": "pump1", "name": "Pump", "kind": "pump",
                    "metrics": [{"key": "temp", "unit": "degC"}]}],
        "sources": [],
    }
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    r = subprocess.run(
        [sys.executable, "-m", "oxpecker.cli", "setup", str(cfg_path)],
        capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 0, f"setup failed: {r.stderr}"
    assert "pump1" in r.stdout
    assert (tmp_path / "ws" / "assets" / "pump1" / "ASSET.md").exists()


def test_cli_rejects_unknown_setup_flag() -> None:
    """--noop was a dead parameter documented in the README; it is removed —
    argparse must now REJECT it so a stale script fails loudly, not silently."""
    import subprocess
    import sys
    r = subprocess.run(
        [sys.executable, "-m", "oxpecker.cli", "setup", "--noop", "x.json"],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode != 0
    assert "noop" in (r.stderr + r.stdout).lower()


def test_unknown_config_key_warns(tmp_path: Path) -> None:
    """A typo'd top-level key (read_gte) previously fell through raw.get to
    the default silently — the protective gate disabled with zero signal."""
    import json
    from oxpecker.config.loader import load_config

    cfg = {
        "workspace": str(tmp_path),
        "read_gte": "strict",           # typo — must warn, config still loads
        "assets": [{"asset_id": "pump1", "name": "P", "metrics": []}],
    }
    p = tmp_path / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    import io
    import contextlib
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        c = load_config(p)
    assert c.read_gate == "strict"   # default value, typo did NOT apply
    out = err.getvalue()
    assert "read_gte" in out and "unknown" in out.lower()


def test_serve_loop_runs_bounded_ticks(tmp_path: Path) -> None:
    """The headless serve loop is now bounded-testable (max_ticks): a previous
    gap — the Docker CMD ran this exact loop with zero coverage."""
    import asyncio
    from oxpecker.config.model import AdviserConfig, AssetSpec
    from oxpecker.core.asset_store import AssetStore
    from oxpecker import cli as cli_mod

    asset = AssetSpec(asset_id="pump1", name="P", window_s=60, sample_freq_s=1.0)
    config = AdviserConfig(workspace=tmp_path, assets=[asset],
                           monitor_interval_s=0.05, sources=[])
    store = AssetStore(tmp_path)
    store.ensure_asset(asset)

    class _Ctx:
        pass

    ctx = _Ctx()
    ctx.config = config
    ctx.store = store
    # W2: the serve loop now wires the self-monitor — it reads the gateway's
    # queue_stats (absent here → 0 queued) and the optional notifier.
    ctx.gateway = None
    ctx.notifier = None

    ticks = {"n": 0}

    class _Sup:
        async def start(self):
            pass

        async def stop(self):
            pass

        async def run_tick(self, on_snapshot=None):
            ticks["n"] += 1

        async def run_due_jobs(self, asset, now):
            pass

    orig_supervisor = cli_mod._supervisor
    cli_mod._supervisor = lambda c: _Sup()
    try:
        asyncio.run(cli_mod._cmd_serve(ctx, max_ticks=3))
    finally:
        cli_mod._supervisor = orig_supervisor
    assert ticks["n"] == 3
