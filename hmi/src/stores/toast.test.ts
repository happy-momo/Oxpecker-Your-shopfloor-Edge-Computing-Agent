import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useToastStore } from './toast'

describe('toast notifications', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.stubGlobal('window', { setTimeout: globalThis.setTimeout })
    setActivePinia(createPinia())
  })

  it('deduplicates an identical message without extending its lifetime', () => {
    const store = useToastStore()
    const first = store.push('Connection failed', 'warn')
    vi.advanceTimersByTime(3000)
    expect(store.push('Connection failed', 'warn')).toBe(first)
    expect(store.items).toHaveLength(1)
    vi.advanceTimersByTime(1000)
    expect(store.items).toHaveLength(0)
  })

  it('bounds a burst to two distinct messages', () => {
    const store = useToastStore()
    store.push('First')
    store.push('Second')
    store.push('Third')
    expect(store.items.map((item) => item.msg)).toEqual(['Second', 'Third'])
    store.push('Third')
    expect(store.items).toHaveLength(2)
  })
})
