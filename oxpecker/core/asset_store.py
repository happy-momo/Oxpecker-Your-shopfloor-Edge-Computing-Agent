"""Asset registry / file layout on the workspace.

Each asset owns a directory:

    <workspace>/assets/<asset_id>/
        ASSET.md         scene metadata / background knowledge (from profile)
        MEMORY.md        domain knowledge consolidated by the learn loop
        snapshots/<ts>.json      per-analysis analytics snapshots
        reports/<date>/report.md, snapshot.json   archived reports

The learn loop and QA both read `MEMORY.md` for the asset's accumulated
knowledge. This store also keeps simple append-only feedback in
`feedback.jsonl` so the learner can incorporate operator corrections.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import threading
import time
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from ..config.model import AssetSpec
from ..config.loader import asset_to_asset_md


def _atomic_write(path: Path, data: str) -> None:
    """Write ``data`` to ``path`` atomically (tmp file + os.replace).

    A crash mid-write on a plain open(..., "w") leaves a truncated file; the
    snapshot gates then treat the newest record as missing data and MEMORY.md
    could lose accumulated knowledge. Same pattern as truncate_jsonl below.
    """
    tmp = path.with_suffix(path.suffix + ".tmp")
    # Keep serialized bytes stable on Windows: Path.write_text translates LF
    # to CRLF, which otherwise makes no-op profile checks and byte-for-byte
    # configuration rollbacks needlessly diverge.
    with open(tmp, "w", encoding="utf-8", newline="") as stream:
        stream.write(data)
    _replace_retry(tmp, path)


def _replace_retry(tmp: Path, target: Path, *, attempts: int = 10,
                   delay_s: float = 0.02) -> None:
    """os.replace with a bounded retry for Windows sharing violations.

    On Windows, replacing a file another thread has OPEN for reading fails
    with PermissionError (WinError 5/32) — POSIX allows it, Windows does not.
    The store lock serializes writers, but a reader may hold the target open
    inside its own critical section; the violation window is milliseconds, so
    a short backoff retries instead of dropping the write (a lost ack rewrite
    or a silently un-truncated ledger). POSIX never raises here — zero cost.
    """
    for i in range(attempts):
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(delay_s * (i + 1))


_CONFIG_MOUNT_HINT = (
    "config file is a single-file bind mount: atomic replace cannot swap a "
    "mountpoint — mount the config DIRECTORY instead "
    "(-v ./config:/app/config, config at /app/config/config.json)"
)


def persist_config_json(path: Path, payload: str) -> str:
    """Persist an edited config, with a bind-mount-safe fallback.

    Preferred path is the atomic tmp+replace. But the documented deployment
    mounts ONE file (`-v ./config.json:/app/config.json`); os.replace onto a
    mountpoint fails (EBUSY) and the root-owned /app refuses the tmp file
    (EACCES for the non-root runtime user). In that shape the mount inode
    itself is writable, so truncate-and-write in place is the only route —
    callers hold configuration_lock and keep a .bak copy, bounding the crash
    window. Returns "atomic" or "inplace" so callers can log the mode.
    """
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        try:
            _replace_retry(tmp, path)
            return "atomic"
        except OSError as exc:
            # only a mountpoint-style failure earns the inplace fallback;
            # anything else (e.g. a read-only mount) must surface as-is
            if getattr(exc, "errno", None) not in (errno.EBUSY, errno.EXDEV):
                raise
        finally:
            if tmp.exists():
                tmp.unlink()
    except OSError as exc:
        if getattr(exc, "errno", None) not in (
                errno.EACCES, errno.EPERM, errno.EROFS, errno.EBUSY, errno.EXDEV):
            raise
    try:
        with open(path, "w", encoding="utf-8", newline="") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as exc:
        raise RuntimeError(
            f"cannot persist config ({exc}); {_CONFIG_MOUNT_HINT}") from exc
    return "inplace"


class AssetStore:
    def __init__(self, workspace: Path):
        self.workspace = Path(workspace)
        self.assets_root = self.workspace / "assets"
        # P4 (scale-out): approximate row count per jsonl ledger, keyed by
        # resolved path. truncate_jsonl used to re-READ and re-WRITE the whole
        # ledger on EVERY scheduler tick (and publish_alert re-read it on top);
        # with N assets that is N full-file passes per tick for files that are
        # almost never over the cap. The counter is maintained by append_row /
        # rewrite_rows / truncate_jsonl itself (the single write paths for
        # ledgers routed through this store). It is a heuristic, NOT a guarantee:
        # writes that bypass the store do NOT invalidate it — such a ledger can
        # over- or under-truncate until the next store-routed rewrite. All
        # in-repo writers route through the store (single-writer discipline).
        self._jsonl_rows: dict[Path, int] = {}
        # Hot-path read cache keyed by (path, mtime): snapshots/ASSET.md are
        # immutable once written, so a mtime-keyed parse cache is safe without
        # TTL. A file replaced via os.replace gets a new mtime -> auto invalidation;
        # same-mtime-same-second rewrites are disambiguated by comparing size too.
        # Values are the PARSED payloads (dict for snapshots, str for markdown,
        # list[dict] for jsonl ledgers routed through _cached_jsonl).
        self._file_cache: dict[Path, tuple[float, int, Any]] = {}
        # v0.8.6: throttled dir-size cache for /stats (path -> (monotonic, bytes))
        self._dir_sizes: dict[Path, tuple[float, int]] = {}
        # (mtime_ns, entry count)-keyed snapshot LISTING cache. /stats and
        # /metrics count snapshots per poll; glob+sort over a full retention dir
        # (tens of thousands of files) took seconds ON the event loop, stalling
        # every other request. The dir's st_size is NOT part of the key: NTFS
        # defers directory-size updates, so a delete could leave (mtime, size)
        # unchanged and hide the truth (flaky under load). st_mtime_ns gives
        # 100 ns resolution; the cheap entry count (scandir, no sort/parse)
        # catches same-tick create+delete pairs. Content edits don't affect names.
        self._snap_lists: dict[Path, tuple[int, int, list[Path]]] = {}
        # M-2 (0.8.8): master switch for the audit ledger. The config flag
        # used to gate only PRUNING — operators setting runlog_enabled=false
        # to save disk/IO kept writing every row anyway. Flipped by
        # graph.build_service_graph from the loaded config; direct store
        # users default to True (audit on).
        self.runlog_enabled = True
        # M-1 (0.8.8): feedback.jsonl was append-forever; capped like the
        # other ledgers. Overridden from config by the service graph.
        self.max_feedback_rows = 2000
        # v0.8.9: cross-thread guard. Since the scheduler offloads blocking
        # work via asyncio.to_thread (analyze / _save_and_prune), the three
        # caches above AND the ledger read-modify-write sequences are touched
        # by worker threads and the event loop concurrently. This RLock is
        # the structural guarantee behind the single-writer discipline —
        # per-asset asyncio locks (alerts ack vs ingest) still serialize the
        # business sequences on the loop; this lock guards the store itself.
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ #
    # layout helpers
    # ------------------------------------------------------------------ #
    def asset_dir(self, asset_id: str) -> Path:
        d = self.assets_root / asset_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def asset_md(self, asset_id: str) -> Path:
        return self.asset_dir(asset_id) / "ASSET.md"

    def memory_md(self, asset_id: str) -> Path:
        return self.asset_dir(asset_id) / "MEMORY.md"

    def snapshots_dir(self, asset_id: str) -> Path:
        d = self.asset_dir(asset_id) / "snapshots"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def reports_dir(self, asset_id: str) -> Path:
        d = self.asset_dir(asset_id) / "reports"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def feedback_path(self, asset_id: str) -> Path:
        return self.asset_dir(asset_id) / "feedback.jsonl"

    def runlog_path(self, asset_id: str) -> Path:
        """Path to the append-only audit ledger for an asset (sibling of reports/)."""
        return self.asset_dir(asset_id) / "runlog.jsonl"

    def alerts_path(self, asset_id: str) -> Path:
        """Append-only alert ledger (written by the alert emitter / web loop)."""
        return self.asset_dir(asset_id) / "alerts.jsonl"

    def learn_state_path(self, asset_id: str) -> Path:
        """Small per-asset learning state (e.g. feedback consumption cursor)."""
        return self.asset_dir(asset_id) / "learn_state.json"

    def read_learn_state(self, asset_id: str) -> dict[str, Any]:
        p = self.learn_state_path(asset_id)
        if not p.exists():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}  # corrupt state = epoch: re-include, never crash

    def write_learn_state(self, asset_id: str, state: dict[str, Any]) -> None:
        _atomic_write(self.learn_state_path(asset_id),
                      json.dumps(state, ensure_ascii=False, indent=2))

    def read_alerts(self, asset_id: str) -> list[dict[str, Any]]:
        """All alert records for an asset, oldest first (acked flag included).

        v0.8.6: parsed through the (mtime, size)-keyed cache — the HMI
        overview/stats poll this per page load. The returned list is a copy;
        callers may mutate it freely.
        """
        return list(self._cached_jsonl(self.alerts_path(asset_id)))

    # ------------------------------------------------------------------ #
    # asset metadata
    # ------------------------------------------------------------------ #
    def ensure_asset(self, asset: AssetSpec) -> Path:
        """Synchronize the generated profile with the current configuration.

        ASSET.md is a rebuildable view, not an independently edited fact source.
        A changed legacy/manual profile is backed up before it is replaced;
        MEMORY.md and the operational ledgers are deliberately untouched.
        """
        path = self.asset_md(asset.asset_id)
        rendered = asset_to_asset_md(asset)
        with self._lock:
            previous = path.read_bytes() if path.exists() else None
            if previous is not None and previous == rendered.encode("utf-8"):
                return path
            if previous is not None:
                self._backup_asset_profile(path)
            try:
                _atomic_write(path, rendered)
            except OSError as exc:
                raise RuntimeError(
                    f"cannot synchronize ASSET.md for {asset.asset_id}: {exc}") from exc
        return path

    @staticmethod
    def _backup_asset_profile(path: Path, keep: int = 5) -> Path:
        from uuid import uuid4
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_name(
            f"{path.name}.bak-{stamp}-{uuid4().hex[:6]}")
        shutil.copy2(path, backup)
        backups = sorted(path.parent.glob(f"{path.name}.bak-*"))
        for old in backups[:-keep]:
            try:
                old.unlink()
            except OSError:
                pass
        return backup

    def persist_configuration(self, config_path: Path, payload: str,
                              asset: AssetSpec | None = None) -> None:
        """Commit configuration and its generated profile, or restore both.

        Callers hold ``configuration_lock``. The old bytes are captured before
        either write, so a profile failure cannot leave a newer config.json
        beside an older ASSET.md. Backup copies remain available for recovery
        even if the best-effort rollback itself encounters an I/O error.
        """
        old_config = config_path.read_bytes()
        profile = self.asset_md(asset.asset_id) if asset is not None else None
        old_profile = profile.read_bytes() if profile is not None and profile.exists() else None
        from ..server.router_assets import _backup_config
        _backup_config(config_path)
        try:
            persist_config_json(config_path, payload)
            if asset is not None:
                self.ensure_asset(asset)
        except (OSError, RuntimeError) as exc:
            rollback_errors: list[str] = []
            try:
                config_path.write_bytes(old_config)
            except OSError as restore_exc:
                rollback_errors.append(f"config: {restore_exc}")
            if profile is not None:
                try:
                    if old_profile is None:
                        profile.unlink(missing_ok=True)
                    else:
                        _atomic_write(profile, old_profile.decode("utf-8"))
                except (OSError, UnicodeDecodeError) as restore_exc:
                    rollback_errors.append(f"ASSET.md: {restore_exc}")
            suffix = ("; rollback also failed (" + "; ".join(rollback_errors) + ")"
                      if rollback_errors else "; previous files restored")
            raise RuntimeError(f"configuration update failed: {exc}{suffix}") from exc

    def read_asset_md(self, asset_id: str) -> str:
        p = self.asset_md(asset_id)
        if not p.exists():
            return ""
        cached = self._cached_read(p)
        return cached if isinstance(cached, str) else ""

    def read_memory_md(self, asset_id: str) -> str:
        p = self.memory_md(asset_id)
        if not p.exists():
            return ""
        cached = self._cached_read(p)
        return cached if isinstance(cached, str) else ""

    def write_memory_md(self, asset_id: str, content: str) -> Path:
        p = self.memory_md(asset_id)
        _atomic_write(p, content)
        return p

    # ------------------------------------------------------------------ #
    # snapshots
    # ------------------------------------------------------------------ #
    def save_snapshot(self, asset_id: str, snapshot: dict[str, Any],
                      keep: int = 0) -> Path:
        # Filename derives from the window end so snapshots are naturally
        # time-ordered (sorted listing = chronological history) and JSON-safe.
        ts = snapshot.get("window_end") or datetime.now(UTC).isoformat(timespec="seconds")
        safe = ts.replace(":", "-").replace("/", "-")
        p = self.snapshots_dir(asset_id) / f"{safe}.json"
        if p.exists():
            # Same-second collisions (run-now racing the scheduler tick) must not
            # silently overwrite the earlier record — disambiguate instead.
            # The disambiguated name must sort STRICTLY AFTER the base name, or
            # the reverse-name-ordered listing in list_snapshots returns the
            # EARLIER record as "latest" (the exact race this code exists for).
            # Scrub '.' (ASCII 46) to '_' (95): the first differing character
            # then compares greater, so "<safe>_<suffix>.json" always beats
            # "<safe>.json" regardless of the suffix digits.
            suffix = datetime.now(UTC).strftime("%H%M%S%f")
            disambiguated = safe.replace(".", "_")
            p = self.snapshots_dir(asset_id) / f"{disambiguated}-{suffix}.json"
        _atomic_write(p, json.dumps(snapshot, ensure_ascii=False, indent=2))
        if keep > 0:
            self.prune_snapshots(asset_id, keep)
        return p

    def prune_snapshots(self, asset_id: str, keep: int) -> int:
        """Delete the oldest snapshot files beyond the newest ``keep``.

        Called after each save so a long-running deployment cannot accumulate
        files unboundedly. Returns the number of files removed.
        """
        if keep <= 0:
            return 0
        files = sorted(self.snapshots_dir(asset_id).glob("*.json"), reverse=True)
        removed = 0
        for old in files[keep:]:
            try:
                old.unlink()
                removed += 1
            except OSError:
                pass
        return removed

    def truncate_jsonl(self, path: Path, keep: int) -> int:
        """Rewrite a .jsonl ledger keeping only its newest ``keep`` rows.

        Used for runlog/alerts ledgers that would otherwise grow without bound.
        Returns the number of rows dropped.

        P4: cheap-path via the row counter — the file is only re-read and
        re-written when the counter says the cap is exceeded. The counter is
        maintained by append_row / rewrite_rows (the single write paths for
        ledgers routed through this store) and reset on truncation. Writes that
        bypass the store are NOT detected: a ledger must be either routed
        through the store entirely or rewritten via rewrite_rows to reset the
        counter (see the single-writer discipline note in __init__).

        v0.8.9: the whole count→read→rewrite→counter sequence holds the
        store lock — a worker-thread prune must not interleave with a loop
        append on the same ledger (lost row / desynced counter).
        """
        with self._lock:
            if keep <= 0 or not path.exists():
                return 0
            cached = self._jsonl_rows.get(path)
            if cached is None:
                # first touch this process (or the drift check fired): count once
                try:
                    cached = sum(1 for ln in path.read_text(
                        encoding="utf-8").splitlines() if ln.strip())
                except OSError:
                    return 0
                self._jsonl_rows[path] = cached
            if cached <= keep:
                return 0
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return 0
            data = [ln for ln in lines if ln.strip()]
            dropped = len(data) - keep
            tmp = path.with_suffix(".jsonl.tmp")
            try:
                tmp.write_text("\n".join(data[-keep:]) + "\n", encoding="utf-8")
                _replace_retry(tmp, path)
            except OSError:
                # best-effort: a failed truncation must not break the caller
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return dropped
            # success: the ledger now holds exactly ``keep`` rows
            self._jsonl_rows[path] = keep
            return dropped

    def append_row(self, path: Path, row: dict[str, Any]) -> None:
        """Append ONE row to a .jsonl ledger (mkdir + counter maintenance).

        P4: the single append path for ledgers written through this store —
        it keeps the truncate_jsonl row counter honest without re-reading
        the file. Bypassing it (raw open("a")) silently desyncs the counter.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            self._jsonl_rows[path] = self._jsonl_rows.get(path, 0) + 1

    def rewrite_rows(self, path: Path, rows: list[dict[str, Any]]) -> None:
        """Atomically replace a .jsonl ledger's full content with ``rows``.

        The full-rewrite counterpart of append_row (the "modify all rows" path
        — alert acknowledgment rewrites the ledger in place). Atomic via
        tmp + os.replace: a crash mid-write on a plain open("w") truncates the
        ledger, silently losing every row (the same hazard _atomic_write guards
        the snapshots/MEMORY.md against). Afterwards the row counter equals
        len(rows), keeping the truncate cheap-path honest.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        data = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
        tmp = path.with_suffix(".jsonl.tmp")
        with self._lock:
            tmp.write_text(data, encoding="utf-8")
            _replace_retry(tmp, path)
            self._jsonl_rows[path] = len(rows)

    # ------------------------------------------------------------------ #
    # hot-path read cache (mtime-keyed, immutable-after-write files)
    # ------------------------------------------------------------------ #
    def _cached_read(self, path: Path) -> Any:
        """Parse-once read cache keyed by (mtime, size).

        Valid for immutable-after-write artifacts (snapshots, ASSET.md,
        MEMORY.md). A rewritten file gets a new mtime or size and reparses.
        Lock-guarded (v0.8.9): worker threads and the event loop share the
        cache; the check→parse→store sequence must be atomic.
        """
        with self._lock:
            try:
                st = path.stat()
            except OSError:
                return None
            key = (st.st_mtime, st.st_size)
            cached = self._file_cache.get(path)
            if cached is not None and (cached[0], cached[1]) == key:
                return cached[2]
            if path.suffix == ".json":
                try:
                    value = json.loads(path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    return None
            else:
                try:
                    value = path.read_text(encoding="utf-8")
                except OSError:
                    return None
            self._file_cache[path] = (key[0], key[1], value)
            return value

    def _cached_jsonl(self, path: Path) -> list[dict[str, Any]]:
        """Parse-once list cache for append-only .jsonl ledgers (v0.8.6).

        /stats and /metrics re-read runlog/alerts in full on every poll;
        with N assets that is N full-file parses per scrape. The cache is
        keyed by (mtime, size): an append changes the size, a truncation or
        rewrite_rows swap changes mtime (or size) — both invalidate. Safe
        under the 0.8.4 single-writer discipline (every jsonl writer routes
        through append_row/rewrite_rows/truncate_jsonl).

        Returns a SHARED list — callers must not mutate it in place (they
        read/aggregate; the existing read_runlog callers already treat the
        returned rows as read-only). Lock-guarded (v0.8.9) like _cached_read.
        """
        with self._lock:
            try:
                st = path.stat()
            except OSError:
                return []
            key = (st.st_mtime, st.st_size)
            cached = self._file_cache.get(path)
            if cached is not None and (cached[0], cached[1]) == key \
                    and isinstance(cached[2], list):
                return cached[2]
            out: list[dict[str, Any]] = []
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line:
                        try:
                            out.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
            except OSError:
                return []
            self._file_cache[path] = (key[0], key[1], out)
            return out

    def dir_size(self, path: Path, *, ttl_s: float = 5.0) -> int:
        """Total size of files under ``path`` (throttled cache, v0.8.6).

        /stats walks the whole asset tree per poll; the numbers move only
        when a file is written, so a short TTL keeps the Settings page cheap
        without a background thread.
        """
        import time as _t
        with self._lock:
            clock = _t.monotonic()
            cached = self._dir_sizes.get(path)
            if cached is not None and clock - cached[0] < ttl_s:
                return cached[1]
            total = 0
            try:
                for p in path.rglob("*"):
                    if p.is_file():
                        total += p.stat().st_size
            except OSError:
                pass
            self._dir_sizes[path] = (clock, total)
            return total

    def latest_snapshot(self, asset_id: str) -> dict[str, Any] | None:
        """The newest archived snapshot, parsed (read-through cache).

        The QA read gate / scheduler ask for the newest snapshot on every
        request; re-reading + re-parsing the (growing) file each time is pure
        IO amplification on the interactive path. Cached by (mtime, size):
        a new snapshot is a new file, so the cache invalidates naturally.

        The returned dict is a SHARED CACHED OBJECT — callers must treat it as
        read-only (no in-place mutation) or they poison every later reader.
        """
        files = self.list_snapshots(asset_id, limit=1)
        if not files:
            return None
        snap = self._cached_read(files[0])
        return snap if isinstance(snap, dict) else None

    def list_snapshots(self, asset_id: str, limit: int = 50) -> list[Path]:
        """Newest-first snapshot files, cached by (dir mtime_ns, entry count).

        The listing only changes when a file is created or deleted, which
        bumps the directory's mtime — content rewrites don't affect names.
        The entry count is a second guard for coarse/deferred filesystem
        metadata (NTFS under load); counting dirents skips the glob+sort+stat
        work this cache exists to avoid.
        Lock-guarded like the other caches (worker threads share them).
        The returned list is a fresh slice; callers may mutate it freely.
        """
        d = self.snapshots_dir(asset_id)
        with self._lock:
            try:
                st = d.stat()
                count = sum(1 for _ in os.scandir(d))
                key = (st.st_mtime_ns, count)
            except OSError:
                return []
            cached = self._snap_lists.get(d)
            if cached is None or (cached[0], cached[1]) != key:
                files = sorted(d.glob("*.json"), reverse=True)
                self._snap_lists[d] = (key[0], key[1], files)
            else:
                files = cached[2]
            return files[:limit]

    def read_persisted_snapshot(self, asset_id: str, filename: str) -> dict[str, Any] | None:
        """Read one saved snapshot by its (sanitized-window-end) filename.

        SECURITY (0.8.8, P0-1): `filename` is operator-controlled via the
        snapshot-detail API. Only the basename is ever used and it is always
        resolved INSIDE this asset's snapshots dir — an absolute path used
        to be passed through verbatim, letting a single unauthenticated GET
        read any JSON file the process could open (config.json included,
        hmi_pin and all). Full paths as returned by ``list_snapshots`` keep
        working because only the basename is taken.
        """
        p = self.snapshots_dir(asset_id) / Path(filename).name
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    # ------------------------------------------------------------------ #
    # archived reports (<date>/report.md + snapshot.json)
    # ------------------------------------------------------------------ #
    def list_reports(self, asset_id: str) -> list[dict[str, Any]]:
        """Return archived report summaries (newest first) for an asset.

        Each entry: {date, report_md, meta, degraded, provider, count}.
        """
        out: list[dict[str, Any]] = []
        rd = self.reports_dir(asset_id)
        for day in sorted(rd.iterdir(), reverse=True):
            if not day.is_dir() or not day.name[:4].isdigit():
                continue
            day_md = day / "report.md"
            day_json = day / "snapshot.json"
            entry: dict[str, Any] = {
                "date": day.name,
                "report_md": None,
                "meta": {},
                "snapshot": None,
                "degraded": False,
                "provider": "",
                "conclusion": "",
                "numbers_verified": True,
                "conclusion_verified": True,
                "structure_warnings": [],
            }
            if day_md.exists():
                entry["report_md"] = day_md.read_text(encoding="utf-8")
            if day_json.exists():
                try:
                    doc = json.loads(day_json.read_text(encoding="utf-8"))
                    entry["meta"] = doc.get("meta") or {}
                    entry["snapshot"] = doc.get("snapshot")
                    entry["degraded"] = bool(doc.get("degraded"))
                    entry["provider"] = doc.get("provider", "")
                    entry["conclusion"] = str(doc.get("conclusion", "") or "")
                    if "numbers_verified" in doc:
                        entry["numbers_verified"] = bool(doc["numbers_verified"])
                    if "conclusion_verified" in doc:
                        entry["conclusion_verified"] = bool(doc["conclusion_verified"])
                    # B5: structural-discipline warnings ride with the summary
                    # so the HMI/API can surface drift without re-parsing md
                    entry["structure_warnings"] = list(doc.get("structure_warnings") or [])
                except json.JSONDecodeError:
                    pass
            out.append(entry)
        return out

    def read_report(self, asset_id: str, date: str) -> dict[str, Any] | None:
        """Read one archived report day. Returns list_reports-style dict or None."""
        day = self.reports_dir(asset_id) / date
        if not day.is_dir():
            return None
        matches = [r for r in self.list_reports(asset_id) if r["date"] == date]
        return matches[0] if matches else None

    def prune_reports(self, asset_id: str, keep: int) -> int:
        """Delete archived report day-directories beyond the newest ``keep``.

        M-1 (0.8.8): reports/<date>/ used to accumulate forever — the one
        retention gap the "retention-capped storage" claim missed. Sorted
        newest-first by day name (ISO dates sort chronologically); non-date
        directories are ignored exactly like list_reports does.
        """
        if keep <= 0:
            return 0
        rd = self.reports_dir(asset_id)
        days = sorted(
            (d for d in rd.iterdir()
             if d.is_dir() and d.name[:4].isdigit()),
            reverse=True,
        )
        removed = 0
        for old in days[keep:]:
            try:
                shutil.rmtree(old)
                removed += 1
            except OSError:
                pass
        return removed

    # ------------------------------------------------------------------ #
    # feedback (operator corrections → learn loop)
    # ------------------------------------------------------------------ #
    def append_feedback(self, asset_id: str, note: str, **extra: Any) -> None:
        rec = {
            "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
            "note": note,
            **extra,
        }
        # M-1 (0.8.8): ride append_row (counter discipline) + cap like the
        # other ledgers — feedback.jsonl used to grow without bound.
        p = self.feedback_path(asset_id)
        self.append_row(p, rec)
        if self.max_feedback_rows > 0:
            try:
                self.truncate_jsonl(p, self.max_feedback_rows)
            except Exception:  # noqa: BLE001 — pruning must never break a write
                pass

    def read_feedback(self, asset_id: str) -> list[dict[str, Any]]:
        p = self.feedback_path(asset_id)
        if not p.exists():
            return []
        out: list[dict[str, Any]] = []
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return out

    # ------------------------------------------------------------------ #
    # runlog (audit ledger, P2) — append-only JSON lines
    # ------------------------------------------------------------------ #
    def append_runlog(self, asset_id: str, record: dict[str, Any]) -> None:
        # M-2 (0.8.8): runlog_enabled=false stops the ledger entirely (it
        # used to gate only pruning — operators turning the ledger off to
        # save disk/IO kept writing every row anyway). Reads stay available;
        # only writes are gated. Flipped from config by the service graph.
        if not self.runlog_enabled:
            return
        # P4: rides append_row so the truncate counter stays honest
        self.append_row(self.runlog_path(asset_id), record)

    def read_runlog(self, asset_id: str, limit: int = 100) -> list[dict[str, Any]]:
        """Newest-last audit rows (bounded by retention); ``limit=0`` = all rows.

        Retention already caps the file (max_runlog_rows), so limit=0 reads a
        bounded file — used by the CSV export and cursor pagination.
        v0.8.6: parsed through the (mtime, size)-keyed cache; the returned
        list is a copy, callers may mutate it.
        """
        rows = self._cached_jsonl(self.runlog_path(asset_id))
        return list(rows[-limit:]) if limit > 0 else list(rows)


def create_asset_memory_store(asset: AssetSpec, workspace: Path):
    """A nanobot MemoryStore scoped to the asset directory.

    Reuses nanobot's durable memory + GitStore bookkeeping (SOUL.md/USER.md /
    MEMORY.md tracked, versioned commits, audit) — the same machinery Dream
    uses — so the asset's knowledge base becomes a revisable, auditable
    knowledge asset.

    nanobot exposes MemoryStore only as an internal module path (its public
    surface is ``bot.memory`` on a full Nanobot instance, which we do not
    construct here). Import it defensively: if a future nanobot release moves
    or drops the class, fall back to a minimal local implementation with the
    same read_memory()/write_memory() contract.
    """
    asset_dir = workspace / "assets" / asset.asset_id
    asset_dir.mkdir(parents=True, exist_ok=True)
    try:
        from nanobot.agent.memory import MemoryStore as NanobotMemoryStore
    except ImportError:
        return _LocalMemoryStore(asset_dir)
    return NanobotMemoryStore(workspace=asset_dir)


class _LocalMemoryStore:
    """Fallback memory store when nanobot's MemoryStore is unavailable.

    Keeps the same read_memory()/write_memory() contract backed by plain
    files under <asset_dir>/memory/, trading git versioning for portability.
    """

    def __init__(self, asset_dir: Path) -> None:
        self._memory_dir = asset_dir / "memory"
        self._memory_dir.mkdir(parents=True, exist_ok=True)

    def read_memory(self) -> str:
        path = self._memory_dir / "MEMORY.md"
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    def write_memory(self, content: str) -> None:
        self._memory_dir.mkdir(parents=True, exist_ok=True)
        (self._memory_dir / "MEMORY.md").write_text(content, encoding="utf-8")