"""Workspace knowledge export / restore (W3).

The product's most valuable asset is the LEARNED KNOWLEDGE — MEMORY.md, the
claim/conflict ledgers, operator feedback and the learn cursor. Snapshots and
reports are regenerable facts; knowledge is not. A dead edge box must not take
months of learned maintenance knowledge with it.

Bundle contract (``oxpecker-knowledge-backup`` v1):
  * plain JSON, human-inspectable, portable across machines and versions;
  * per-asset: memory_md (root sync copy), memory_authoritative
    (memory/MEMORY.md — the nanobot-versioned file), claims/conflicts rows
    normalized to the v2 spelling (ledger_migrate), feedback rows,
    learn_state, ASSET.md;
  * NO credentials, NO connector secrets, NO config — the per-asset
    backup.json route already owns configuration export;
  * NO snapshots/reports/runlog — regenerable or audit-only, and huge.

Restore contract:
  * validate the WHOLE bundle before touching a single file (all-or-nothing
    per asset); asset ids must match the identifier rules — a malicious
    bundle cannot path-traverse out of assets/;
  * ``mode="replace"`` (default) overwrites the knowledge files with the
    bundle's content — the disaster-recovery / rollback path;
  * ``mode="merge"`` keeps the current MEMORY.md and appends only feedback
    rows not already present (dedup on the full row) — the "combine two
    boxes" path;
  * restored ledgers are written in v2 and re-migrated defensively, so a
    bundle exported from an OLD version lands clean on a NEW one (and the
    read path normalizes anyway if an old binary reads a new file's subset).
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from .. import __version__
from ..errors import OxError
from .asset_store import AssetStore, _atomic_write
from .ledger_migrate import migrate_file, normalize_claim, normalize_conflict

FORMAT = "oxpecker-knowledge-backup"
BUNDLE_VERSION = 1

# same identifier discipline as config asset ids (loader rules): the restore
# path joins this onto assets/ — anything else is a traversal attempt.
_ASSET_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")

# per-field bound: knowledge files are small by design (MEMORY.md caps at a
# few hundred sections, feedback at max_feedback_rows). A 10MB "memory_md"
# is not knowledge — it is a memory/disk lever on the import endpoint.
_MAX_TEXT_CHARS = 2_000_000
_MAX_ROWS = 20_000


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def export_workspace(store: AssetStore, asset_ids: list[str]) -> dict[str, Any]:
    """Assemble the knowledge bundle for the given assets (read-only)."""
    assets: dict[str, Any] = {}
    for asset_id in asset_ids:
        d = store.asset_dir(asset_id)
        learn_state: dict[str, Any] = {}
        ls_path = store.learn_state_path(asset_id)
        if ls_path.exists():
            try:
                raw = json.loads(ls_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    learn_state = raw
            except (json.JSONDecodeError, OSError):
                pass
        assets[asset_id] = {
            "memory_md": _read_text(d / "MEMORY.md"),
            "memory_authoritative": _read_text(d / "memory" / "MEMORY.md"),
            "claims": [normalize_claim(r) for r in
                       _read_jsonl(d / "memory_claims.jsonl")],
            "conflicts": [normalize_conflict(r) for r in
                          _read_jsonl(d / "memory_conflicts.jsonl")],
            "feedback": _read_jsonl(d / "feedback.jsonl"),
            "learn_state": learn_state,
            "asset_md": _read_text(d / "ASSET.md"),
        }
    return {
        "format": FORMAT,
        "version": BUNDLE_VERSION,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "app_version": __version__,
        "assets": assets,
    }


def _validate_bundle(bundle: Any, known_ids: set[str]) -> dict[str, Any]:
    """Structural validation — raises OxError with a stable code."""
    if not isinstance(bundle, dict) or bundle.get("format") != FORMAT:
        raise OxError("knowledge_format_invalid")
    if bundle.get("version") != BUNDLE_VERSION:
        raise OxError("knowledge_version_unsupported")
    assets = bundle.get("assets")
    if not isinstance(assets, dict) or not assets:
        raise OxError("knowledge_assets_empty")
    for asset_id, rec in assets.items():
        if not isinstance(asset_id, str) or not _ASSET_ID_RE.fullmatch(asset_id):
            raise OxError("knowledge_asset_id_invalid", ids=str(asset_id)[:80])
        if asset_id not in known_ids:
            raise OxError("knowledge_asset_unknown", ids=asset_id)
        if not isinstance(rec, dict):
            raise OxError("knowledge_asset_invalid", ids=asset_id)
        for field in ("memory_md", "memory_authoritative", "asset_md"):
            v = rec.get(field, "")
            if not isinstance(v, str) or len(v) > _MAX_TEXT_CHARS:
                raise OxError("knowledge_field_invalid", ids=f"{asset_id}.{field}")
        for field in ("claims", "conflicts", "feedback"):
            rows = rec.get(field, [])
            if (not isinstance(rows, list) or len(rows) > _MAX_ROWS
                    or any(not isinstance(r, dict) for r in rows)):
                raise OxError("knowledge_field_invalid", ids=f"{asset_id}.{field}")
        if not isinstance(rec.get("learn_state", {}), dict):
            raise OxError("knowledge_field_invalid", ids=f"{asset_id}.learn_state")
    return assets


def restore_workspace(store: AssetStore, bundle: Any, known_ids: list[str],
                      *, mode: str = "replace") -> dict[str, Any]:
    """Validate then restore knowledge files. Returns a per-asset summary.

    Validation covers every asset BEFORE the first write — a bad row in the
    last asset must not leave the first asset half-restored.
    """
    if mode not in ("replace", "merge"):
        raise OxError("knowledge_mode_invalid")
    assets = _validate_bundle(bundle, set(known_ids))
    restored: dict[str, Any] = {}
    for asset_id, rec in assets.items():
        d = store.asset_dir(asset_id)
        summary: dict[str, Any] = {}
        # knowledge text: authoritative wins; fall back to the root copy for
        # bundles from versions that only had the root file.
        content = rec.get("memory_authoritative") or rec.get("memory_md") or ""
        current = _read_text(d / "memory" / "MEMORY.md") or _read_text(d / "MEMORY.md")
        if content and (mode == "replace" or not current):
            (d / "memory").mkdir(parents=True, exist_ok=True)
            _atomic_write(d / "memory" / "MEMORY.md", content)
            # keep the legacy root copy in sync (same rule as MemoryService.write)
            _atomic_write(d / "MEMORY.md", content)
            summary["memory_restored"] = True
        else:
            summary["memory_restored"] = False
        if mode == "replace":
            claims = [normalize_claim(r) for r in rec.get("claims", [])]
            conflicts = [normalize_conflict(r) for r in rec.get("conflicts", [])]
            store.rewrite_rows(d / "memory_claims.jsonl", claims)
            store.rewrite_rows(d / "memory_conflicts.jsonl", conflicts)
            # defensive re-migration: mixed v1/v2 rows inside one bundle land
            # as one v2 spelling on disk (the upgrade-drill contract)
            migrate_file(d / "memory_claims.jsonl")
            migrate_file(d / "memory_conflicts.jsonl")
            summary["claims"] = len(claims)
            summary["conflicts"] = len(conflicts)
            store.rewrite_rows(d / "feedback.jsonl", rec.get("feedback", []))
            summary["feedback"] = len(rec.get("feedback", []))
        else:
            # merge: append only feedback rows not already present (full-row
            # dedup) — MEMORY/claims stay untouched, the live box keeps its
            # newer knowledge and gains the imported operator notes.
            existing = _read_jsonl(d / "feedback.jsonl")
            seen = {json.dumps(r, sort_keys=True, ensure_ascii=False) for r in existing}
            added = 0
            for row in rec.get("feedback", []):
                key = json.dumps(row, sort_keys=True, ensure_ascii=False)
                if key not in seen:
                    store.append_row(d / "feedback.jsonl", row)
                    seen.add(key)
                    added += 1
            summary["feedback_added"] = added
        ls = rec.get("learn_state", {})
        if ls and mode == "replace":
            _atomic_write(store.learn_state_path(asset_id),
                          json.dumps(ls, ensure_ascii=False, indent=2))
            summary["learn_state_restored"] = True
        asset_md = rec.get("asset_md", "")
        if asset_md and (mode == "replace" or not (d / "ASSET.md").exists()):
            _atomic_write(d / "ASSET.md", asset_md)
            summary["asset_md_restored"] = True
        restored[asset_id] = summary
    return {"mode": mode, "restored": restored, "restored_at": time.time()}