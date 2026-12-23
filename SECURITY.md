# Security Policy

Oxpecker is an advisory and observability system — **not** a safety controller.
Report a security issue here when it affects the confidentiality, integrity, or
availability of the product itself (the HMI, the API, the scheduler, the
workspace, or the way it talks to the plant network).

## Supported versions

| Version | Supported |
|---|---|
| latest `0.12.x` release | ✅ fixes and advisories |
| older releases | ❌ please upgrade first, then re-test |

## Scope

Things we consider in-scope:

- **The shared HMI PIN / token layer** (`/api/auth/pin`, HMAC token signing,
  brute-force lockout, query-string token handling) — the primary auth boundary.
- **The HTTP surface** — SSRF in connector URLs/scan, CSRF / demo write
  protection, `Host` header handling (`trusted_hosts`), rate limiting.
- **The workspace** — path handling, workspace-dir permissions, credential
  vault (Fernet `OXPECKER_CREDENTIAL_KEY`), retention/truncation of audit
  runlogs and alert ledgers.
- **Injection** — the report/knowledge markdown rendering (DOMPurify),
  runlog CSV formula injection, config JSON parsing.

Things that are **out of scope** and will be closed as informational:

- Advice or robustness bugs already mitigated by the documented deployment
  model (LAN boundary, TLS via reverse proxy — these are responsibilities of
  the deployment, on purpose).
- Model-provider credential leakage that only happens after the operator
  commits `config.json` / `nanobot.runtime.json` (the docs already forbid it).
- Known product limits documented in `README.md` under "NOT for".

## Reporting a vulnerability

**Do NOT open a public GitHub issue for a confirmed security bug.**

- Open a private advisory instead:
  **[Report a vulnerability](https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/security/advisories/new)**
  (GitHub → Security → Report a vulnerability — private disclosure to the
  maintainers).
- If the issue is time-sensitive or the advisory flow is unavailable, email the
  maintainers (contact address in the repository metadata) with `[SECURITY]` in
  the subject.

Please include:
- The Oxpecker version (`oxpecker --version` / `pip show oxpecker`) and
  deployment mode (Docker / systemd / dev server).
- A minimal repro: the smallest `config.json`, the exact request or sequence,
  and the observed impact.
- Whether it reproduces offline in **demo mode** (`oxpecker web
  config.demo.json --demo`) — that tells us immediately whether a model
  provider or the plant network is involved.

## Response

- We aim to acknowledge a report within **3 business days**.
- You will receive updates as a fix is assessed; a coordinated patch and
  advisory release is preferred over early full disclosure.
- We do not maintain a bounty program.

## Safe-harbor note

Good-faith research, reproduction, and reporting under this policy is
appreciated. Do not attempt brute-force attacks against public production
instances, and do not exfiltrate operator or plant data beyond what is needed to
demonstrate the issue.