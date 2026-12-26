import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { ask } from '../api'
import { useQaStore } from './qa'

vi.mock('../api', () => ({ ask: vi.fn() }))

const storage = new Map<string, string>()

describe('QA degraded answer persistence', () => {
  beforeEach(() => {
    storage.clear()
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => { storage.set(key, value) },
    })
    setActivePinia(createPinia())
    vi.mocked(ask).mockReset()
  })

  it('keeps the validation reason after the transcript is persisted', async () => {
    vi.mocked(ask).mockResolvedValue({
      content: '机器事实回答', used_provider: 'test', used_role: 'routine',
      degraded: true, degraded_reason: 'numeric_contradiction', elapsed_s: 0.1,
      snapshot: { window_end: '2026-12-19T02:01:00+00:00', trust: 'full',
        status: 'healthy', overall_level: 'info' },
    })
    const qa = useQaStore()
    await qa.ask('pump1', '状态如何？', false)
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(qa.messagesFor('pump1')[1]).toMatchObject({
      kind: 'answer', degraded: true, degradedReason: 'numeric_contradiction',
    })
    expect(storage.get('ea_qa_threads')).toContain('numeric_contradiction')
    expect(storage.get('ea_qa_threads')).not.toContain('2.546 超出 1001.0')
  })
})
