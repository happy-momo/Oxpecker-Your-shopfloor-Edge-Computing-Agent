import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanOperator, loadOperator, saveOperator, OPERATOR_MAX } from './operator'

// The AckDialog confirm gate is exactly `!cleanOperator(input)` — these cases
// ARE the mandatory-signature validation logic (empty ⇒ button disabled),
// plus the localStorage memory contract shared by every feedback entry.

const KEY = 'oxpecker.operator'

// vitest runs in a node environment (no DOM) — stub the Web Storage API the
// module reads; the module's try/catch degradation is exercised separately.
const store = new Map<string, string>()
beforeEach(() => {
  store.clear()
  vi.stubGlobal('localStorage', {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => { store.set(k, String(v)) },
    removeItem: (k: string) => { store.delete(k) },
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('cleanOperator mirrors the backend sanitation', () => {
  it('trims and strips control characters', () => {
    expect(cleanOperator('  张三 \n')).toBe('张三')
    expect(cleanOperator('a\x00b\x1fc\x7fd')).toBe('abcd')
    expect(cleanOperator('李\u200b四')).toBe('李\u200b四') // zero-width is printable — kept, backend agrees
  })

  it('bounds to 64 characters', () => {
    expect(cleanOperator('x'.repeat(100))).toHaveLength(OPERATOR_MAX)
  })

  it('whitespace/control-only input is empty ⇒ confirm stays disabled', () => {
    expect(cleanOperator('')).toBe('')
    expect(cleanOperator(' \t\n ')).toBe('')
    expect(cleanOperator('\x00\x1f')).toBe('')
  })
})

describe('shift memory (localStorage)', () => {
  it('saveOperator persists the cleaned name and loadOperator prefills it', () => {
    expect(saveOperator('  王五 \n')).toBe('王五')
    expect(loadOperator()).toBe('王五')
  })

  it('loadOperator returns empty when nothing is stored', () => {
    expect(loadOperator()).toBe('')
  })

  it('loadOperator sanitizes a hostile stored value', () => {
    localStorage.setItem(KEY, 'x'.repeat(100) + '\x00')
    expect(loadOperator()).toHaveLength(OPERATOR_MAX)
  })

  it('degrades to empty when storage access throws (private mode)', () => {
    vi.stubGlobal('localStorage', {
      getItem: () => { throw new Error('denied') },
      setItem: () => { throw new Error('denied') },
    })
    expect(loadOperator()).toBe('')
    expect(saveOperator('张三')).toBe('张三') // still submits, just not remembered
  })
})