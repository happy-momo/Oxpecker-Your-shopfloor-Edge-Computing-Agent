// Thin typed HTTP client against the FastAPI backend.
//
// The backend returns a uniform envelope {ok, data?, error?}. Helpers here unwrap
// it so views get `data` directly or throw a readable error (English text +
// optional machine code; see i18n/apiMsg.ts for localization). The auth
// token (optional shared PIN) is attached automatically from sessionStorage.

import { i18n } from '../i18n'

// The SPA is served from "/" (FastAPI FileResponse at root) and assets under
// /dist, but the API and SSE always live at the absolute paths "/api/*" and
// "/stream/*" — independent of the Vite base. So the request BASE is empty in
// both dev and production: a fetch("/api/...") hits the backend directly.
// (Using the Vite base here would turn the API path into "/dist/api/..." and 404.)
const BASE = ''

export interface Envelope<T = unknown> {
  ok: boolean
  data: T | null
  error: string | null
  // stable machine identifier (oxpecker/errors.py); present only on failures
  // that carry one — lets the UI localize by code (i18n/apiMsg.ts)
  code?: string | null
}

let _token = ''

export function setToken(t: string) {
  _token = t
  if (t) sessionStorage.setItem('ea_token', t)
  else sessionStorage.removeItem('ea_token')
}

export function initToken() {
  _token = sessionStorage.getItem('ea_token') || ''
}

export function getToken() {
  return _token
}

function headers(): Record<string, string> {
  const h: Record<string, string> = { 'Content-Type': 'application/json' }
  if (_token) h['Authorization'] = `Bearer ${_token}`
  return h
}

// Invoked when an authenticated session suddenly receives 401 (e.g. the server
// restarted without its persisted secret, or the token expired mid-shift).
// App.vue registers a re-PIN flow here; without it the client would retry 401s
// forever instead of prompting for the PIN again. Endpoint-local auth
// failures (change-pin's wrong current PIN) simply never call the handler —
// the caller's session is still perfectly valid, so the shell must not react.
let _onUnauthorized: (() => void) | null = null
export function setUnauthorizedHandler(cb: (() => void) | null) {
  _onUnauthorized = cb
}

// Invoked on 403 http_session_revoked — the credential generation moved on
// (PIN rotated / signed out elsewhere). Same re-PIN shape as 401, but kept a
// separate code so unrelated 403s (write guards) never trigger a PIN prompt.
// Guarded by the token captured at SEND time: change-pin rotates the token
// mid-flight, so an in-flight request that raced the rotation must not wipe
// the fresh token the caller just installed.
function handleRevoked(sentToken: string): void {
  if (_token && _token === sentToken && _onUnauthorized) {
    setToken('')
    const cb = _onUnauthorized
    cb()
  }
}

function isRevoked(res: Response, env: Envelope<unknown>): boolean {
  return res.status === 403 && env.code === 'http_session_revoked'
}

// The ONE 401 reaction for every transport (request + both download helpers):
// drop the stale token and notify the shell's re-PIN flow exactly once per
// stale token. downloadFile used to skip this — an expired session could
// download nothing and never re-prompt (the JSON helper already did).
function handleUnauthorized(sentToken: string): void {
  if (_token && _token === sentToken && _onUnauthorized) {
    setToken('')
    const cb = _onUnauthorized
    cb()
  }
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const sentToken = _token
  let res: Response
  try {
    res = await fetch(`${BASE}${url}`, {
      method,
      // no-store: /api/config reflects LIVE credential state (hmi_pin_short);
      // a heuristically cached GET would keep the weak-PIN warning burning
      // after a successful rotation
      cache: 'no-store',
      headers: headers(),
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new ApiError('Cannot reach the server; check the network or whether the service is running')
  }
  let env: Envelope<T>
  try {
    env = (await res.json()) as Envelope<T>
  } catch {
    // non-JSON body (e.g. an HTML error page from a proxy) → readable error
    throw new ApiError(
      res.ok ? 'The server returned an unparseable response' : `Request failed (${res.status})`,
    )
  }
  if (env.ok) return env.data as T
  // treat unauth specially so the app can prompt for PIN
  if (res.status === 401) {
    // wrong-current-PIN on change-pin is a LOCAL form error: the bearer
    // session is valid, so never drop the token or open the global re-PIN
    const selfInflicted = env.code === 'auth_current_pin_wrong'
    if (!selfInflicted) handleUnauthorized(sentToken)
    throw new UnauthorizedError(env.error || 'unauthorized', env.code ?? undefined)
  }
  // a revoked session re-enters the same PIN flow (single-user model: the
  // operator just rotated the credential or signed out on another tab)
  if (isRevoked(res, env)) {
    handleRevoked(sentToken)
    throw new UnauthorizedError(env.error || 'session revoked', env.code ?? undefined)
  }
  throw new ApiError(env.error || `Request failed (${res.status})`, env.code ?? undefined)
}

export class ApiError extends Error {
  constructor(msg: string, public code?: string) {
    super(msg)
  }
}
export class UnauthorizedError extends Error {
  constructor(msg: string, public code?: string) {
    super(msg)
  }
}

export const api = {
  get: <T>(url: string) => request<T>('GET', url),
  post: <T>(url: string, body?: unknown) => request<T>('POST', url, body),
  put: <T>(url: string, body?: unknown) => request<T>('PUT', url, body),
  patch: <T>(url: string, body?: unknown) => request<T>('PATCH', url, body),
  delete: <T>(url: string, body?: unknown) => request<T>('DELETE', url, body),
}

// Authenticated download: window.open() cannot send the bearer token, so
// PIN-protected deployments would 401. Fetch → blob → object URL instead.
export async function downloadFile(url: string, filename: string): Promise<void> {
  const sentToken = _token
  const res = await fetch(`${BASE}${url}`, { headers: headers() })
  if (res.status === 401) {
    handleUnauthorized(sentToken)
    throw new UnauthorizedError('unauthorized')
  }
  if (!res.ok) throw new ApiError(`Download failed (${res.status})`)
  const blob = await res.blob()
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(a.href), 2000)
}

export async function downloadJsonFile<T>(url: string, filename: string): Promise<T> {
  const sentToken = _token
  const res = await fetch(`${BASE}${url}`, { headers: headers() })
  if (res.status === 401) {
    handleUnauthorized(sentToken)
    throw new UnauthorizedError('unauthorized')
  }
  if (!res.ok) throw new ApiError(`Download failed (${res.status})`)
  let data: T
  try {
    data = JSON.parse(await res.text()) as T
  } catch {
    throw new ApiError(i18n.global.t('common.invalidBackup'))
  }
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(a.href), 2000)
  return data
}

export type SSEStatus = 'connecting' | 'open' | 'error'

// SSE subscription: returns a close() handle. `onEvent` receives parsed payloads.
// `onStatus` reports connection health (EventSource auto-reconnects on error).
// The token rides as ?token= because EventSource cannot send headers; the
// backend PIN gate accepts the query fallback.
export function connectSSE(
  path: string,
  onEvent: (kind: string, data: any, id?: string) => void,
  onStatus?: (st: SSEStatus) => void,
): () => void {
  const sep = path.includes('?') ? '&' : '?'
  const url = `${BASE}${path}${sep}token=${encodeURIComponent(_token || '')}`
  onStatus?.('connecting')
  const es = new EventSource(url, { withCredentials: false })
  es.onopen = () => onStatus?.('open')
  es.onerror = () => onStatus?.('error')
  es.onmessage = (e) => {
    try {
      onEvent('message', JSON.parse(e.data), e.lastEventId)
    } catch {
      onEvent('message', e.data, e.lastEventId)
    }
  }
  // bus.stream uses named events; fall back to default for robustness
  for (const kind of ['snapshot', 'alert', 'task', 'ping']) {
    es.addEventListener(kind, (e: MessageEvent) => {
      if (kind === 'ping') return
      try {
        onEvent(kind, JSON.parse(e.data), e.lastEventId)
      } catch {
        onEvent(kind, e.data, e.lastEventId)
      }
    })
  }
  return () => es.close()
}
