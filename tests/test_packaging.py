"""Packaging invariants that must not drift between release points.

These tests read files directly (no venv install, no importlib.metadata) so
they are deterministic and never stale: a wheel installed long ago cannot
shadow the source tree. They are the "release gate" that guarantees the
version a user sees is the version the repo ships.
"""
from __future__ import annotations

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


def test_deploy_files_present() -> None:
    """The badges/README promise Docker + systemd; keep those artifacts real."""
    for rel in ("Dockerfile", "deploy/docker-compose.yml", "deploy/oxpecker.service", "deploy/README.md"):
        assert (ROOT / rel).exists(), f"deployment artifact missing: {rel}"