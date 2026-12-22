// Regression for the mid-session 401 contract (reproduced live against a
// restarted backend with a rotated HMAC secret):
//  * EVERY authenticated transport (api.request, downloadFile,
//    downloadJsonFile) must drop the stale token and notify the shell's
//    re-PIN handler exactly once per stale token — downloadFile used to
//    throw without notifying, so an expired session never re-prompted.
//  * The 401 still rejects with UnauthorizedError so callers can surface it;
//    background callers own the catch (Overview's preload used to leak an
//    unhandled rejection — fixed at the call site, not by swallowing here).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  api, downloadFile, downloadJsonFile, getToken, setToken, setUnauthorizedHandler,
  UnauthorizedError,
} from './http'

const fetchMock = vi.fn()

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const unauthorized = () =>
  jsonResponse(401, { ok: false, data: null, error: 'unauthorized', code: 'http_unauthorized' })

beforeEach(() => {
  vi.stubGlobal('fetch', fetchMock)
  // node env has no sessionStorage — the token helpers write through it
  vi.stubGlobal('sessionStorage', {
    getItem: () => null, setItem: vi.fn(), removeItem: vi.fn(),
  })
  fetchMock.mockReset()
  setToken('stale-token')
})

afterEach(() => {
  setUnauthorizedHandler(null)
  setToken('')
  vi.unstubAllGlobals()
})

describe('mid-session 401 across transports', () => {
  it('api.get drops the token, notifies the handler once, and rejects UnauthorizedError', async () => {
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    fetchMock.mockResolvedValueOnce(unauthorized())

    await expect(api.get('/api/overview')).rejects.toBeInstanceOf(UnauthorizedError)

    expect(onUnauthorized).toHaveBeenCalledTimes(1)
    expect(getToken()).toBe('')
  })

  it('downloadFile notifies the re-PIN handler (previously silent)', async () => {
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    fetchMock.mockResolvedValueOnce(unauthorized())

    await expect(downloadFile('/api/assets/motor1/runlog.csv', 'motor1.csv'))
      .rejects.toBeInstanceOf(UnauthorizedError)

    expect(onUnauthorized).toHaveBeenCalledTimes(1)
    expect(getToken()).toBe('')
  })

  it('downloadJsonFile notifies the re-PIN handler', async () => {
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    fetchMock.mockResolvedValueOnce(unauthorized())

    await expect(downloadJsonFile('/api/assets/motor1/backup.json', 'motor1.json'))
      .rejects.toBeInstanceOf(UnauthorizedError)

    expect(onUnauthorized).toHaveBeenCalledTimes(1)
    expect(getToken()).toBe('')
  })

  it('notifies only once across concurrent 401s (single-flight re-PIN)', async () => {
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    fetchMock.mockImplementation(async () => unauthorized())

    const results = await Promise.allSettled([
      api.get('/api/overview'),
      downloadFile('/api/assets/motor1/runlog.csv', 'motor1.csv'),
      downloadJsonFile('/api/assets/motor1/backup.json', 'motor1.json'),
    ])

    expect(results.every((r) => r.status === 'rejected')).toBe(true)
    expect(onUnauthorized).toHaveBeenCalledTimes(1)
  })

  it('a cold 401 without a token does not open a competing re-PIN prompt', async () => {
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    setToken('')
    fetchMock.mockResolvedValueOnce(unauthorized())

    await expect(api.get('/api/overview')).rejects.toBeInstanceOf(UnauthorizedError)

    expect(onUnauthorized).not.toHaveBeenCalled()
  })
})

describe('credential rotation races (single-user B/S security panel)', () => {
  const revoked = () =>
    jsonResponse(403, { ok: false, data: null, error: 'revoked', code: 'http_session_revoked' })

  it('403 http_session_revoked re-enters the PIN flow like a 401', async () => {
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    fetchMock.mockResolvedValueOnce(revoked())

    await expect(api.get('/api/config')).rejects.toBeInstanceOf(UnauthorizedError)

    expect(onUnauthorized).toHaveBeenCalledTimes(1)
    expect(getToken()).toBe('')
  })

  it('an in-flight request that raced the rotation does not wipe the FRESH token', async () => {
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    // the response lands AFTER change-pin installed a new-generation token
    fetchMock.mockImplementation(async () => {
      setToken('fresh-token')
      return revoked()
    })

    await expect(api.get('/api/config')).rejects.toBeInstanceOf(UnauthorizedError)

    expect(onUnauthorized).not.toHaveBeenCalled()
    expect(getToken()).toBe('fresh-token')
  })

  it('wrong current PIN on change-pin is local: token kept, no global re-PIN', async () => {
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    fetchMock.mockResolvedValueOnce(jsonResponse(401, {
      ok: false, data: null, error: 'wrong pin', code: 'auth_current_pin_wrong',
    }))

    await expect(api.post('/api/auth/change-pin', { current_pin: 'x', new_pin: 'yyyyyyyy' }))
      .rejects.toBeInstanceOf(UnauthorizedError)

    expect(onUnauthorized).not.toHaveBeenCalled()
    expect(getToken()).toBe('stale-token')
  })

  it('an unrelated 403 (write guard) never triggers a PIN prompt', async () => {
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    fetchMock.mockResolvedValueOnce(jsonResponse(403, {
      ok: false, data: null, error: 'read-only', code: 'config_read_only',
    }))

    await expect(api.put('/api/config', {})).rejects.toBeDefined()

    expect(onUnauthorized).not.toHaveBeenCalled()
    expect(getToken()).toBe('stale-token')
  })
})