"""Token signing + persistent HMAC secret + PIN rate limiting for the HMI.

When ``hmi_pin`` is a non-"none" string, the browser must POST it to
``/api/auth/pin`` once; on success the server returns a short-lived HMAC-signed
token that the client supplies via ``Authorization: Bearer <token>`` on later
requests / SSE subscriptions.

The HMAC secret is persisted next to the workspace so tokens survive a server
restart — otherwise every deploy would silently invalidate all open sessions and
lock already-authenticated operators out (their clients retry forever instead of
re-prompting for the PIN).

Single-user B/S access by design (this is one shared-plant terminal, not a
multiuser system): one access PIN, a signed value with an expiry, no database.
Tokens carry a credential GENERATION counter: changing the PIN or logging out
bumps the generation, which revokes every issued token immediately (the
rotation endpoint hands the caller a fresh-generation token so their own
session survives). Use a real identity layer if you need per-user roles/audit
of who acted.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from pathlib import Path

_ALGO = "sha256"
_TTL_S = 12 * 3600  # a shareable token that lasts a work shift


def new_secret() -> str:
    """A random HMAC key so tokens are not forgeable without reading config."""
    return secrets.token_hex(32)


def load_or_create_secret(secret_file: Path) -> str:
    """Load the HMAC secret from disk, creating it on first use.

    Survives restarts: a persisted secret keeps issued tokens valid across
    process lifetimes. The file is written with restrictive permissions
    (best-effort on platforms without POSIX chmod semantics).
    """
    secret_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        existing = secret_file.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    except OSError:
        pass
    secret = new_secret()
    try:
        secret_file.write_text(secret, encoding="utf-8")
        try:
            secret_file.chmod(0o600)
        except OSError:
            pass
    except OSError:
        # fall back to an ephemeral secret rather than failing startup
        return new_secret()
    return secret


# --------------------------------------------------------------------------- #
# PIN rate limiting — a shared 4-6 digit PIN on 0.0.0.0 is otherwise brute-forceable
# --------------------------------------------------------------------------- #
class PinRateLimiter:
    """In-process failure tracking with lockout after repeated wrong PINs.

    Sliding window: after ``max_failures`` wrong attempts within ``window_s``,
    exchanges are refused for ``lockout_s``. State is per-process (an attacker
    who can trigger a restart gains little — the token TTL is the real bound).
    """

    def __init__(self, max_failures: int = 5, window_s: float = 300.0,
                 lockout_s: float = 300.0) -> None:
        self.max_failures = max_failures
        self.window_s = window_s
        self.lockout_s = lockout_s
        self._failures: list[float] = []
        self._locked_until = 0.0
        # process-lifetime total — the sliding window clears and the lockout
        # expires, but the brute-force evidence stays visible in /api/version
        self.total_failures = 0

    def locked(self, now: float | None = None) -> float:
        """Seconds remaining in lockout, 0 if not locked."""
        now = now if now is not None else time.time()
        return max(0.0, self._locked_until - now)

    def record_failure(self, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        self.total_failures += 1
        cutoff = now - self.window_s
        self._failures = [t for t in self._failures if t >= cutoff]
        self._failures.append(now)
        if len(self._failures) >= self.max_failures:
            self._locked_until = now + self.lockout_s
            self._failures.clear()

    def record_success(self) -> None:
        self._failures.clear()
        self._locked_until = 0.0

    def reset(self) -> None:
        self._failures.clear()
        self._locked_until = 0.0


def token_for(secret: str, *, ttl: int = _TTL_S,
              gen: int = 0, now: float | None = None) -> str:
    """Sign expiry+generation into a bearer token: ``<exp>.<gen>.<sig>``.

    ``gen`` is the credential generation held by AppState; bumping it (PIN
    change / logout) invalidates every previously issued token without
    touching the persisted HMAC secret (which must survive restarts).

    The PIN is deliberately NOT part of the signature: a rotated token must
    stay *cryptographically valid* so the gate can tell it apart ("stale",
    403) from a forged/expired one ("invalid", 401) — otherwise the SPA's
    global re-PIN flow hijacks sessions that merely raced a rotation.
    Possession of a signed token is the authorization — the PIN exchange is
    the only issuer, so holding one proves the PIN was known at issue time.
    """
    now = now if now is not None else time.time()
    exp = int(now + ttl)
    body = f"{exp}.{gen}."
    sig = _sig(body, secret)
    return f"{body}{sig}"


def token_status(token: str, secret: str, *, gen: int = 0,
                 now: float | None = None) -> str:
    """Classify a token: ``ok`` | ``stale`` | ``invalid``.

    ``stale`` = signature valid but the credential generation moved on (PIN
    rotated / logged out). The gate answers 403 for stale tokens so the SPA's
    global 401 re-PIN flow does not hijack a session that merely raced a
    rotation; ``invalid`` (bad signature / malformed / expired) is the 401
    path. Legacy tokens without a generation segment are ``invalid``.

    The signature covers ``<exp>.<gen>.`` only — never the PIN — so rotating
    the credential leaves old tokens verifiable and classifiable as stale.
    """
    if not token or "." not in token:
        return "invalid"
    body, sig = token.rsplit(".", 1)
    parts = body.split(".")
    if not body or not sig or len(parts) != 2:
        return "invalid"
    try:
        exp = int(parts[0])
        tok_gen = int(parts[1])
    except ValueError:
        return "invalid"
    # token_for signs "<exp>.<gen>." WITH the trailing dot — verify exact bytes.
    expected = _sig(f"{parts[0]}.{parts[1]}.", secret)
    if not hmac.compare_digest(sig, expected):
        return "invalid"
    if exp <= (now if now is not None else time.time()):
        return "invalid"
    return "ok" if tok_gen == gen else "stale"


def verify_token(token: str, secret: str, *, gen: int = 0,
                 now: float | None = None) -> bool:
    """True iff well-formed, unexpired AND carries the current `gen`."""
    return token_status(token, secret, gen=gen, now=now) == "ok"


def _sig(body: str, secret: str) -> str:
    return hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
