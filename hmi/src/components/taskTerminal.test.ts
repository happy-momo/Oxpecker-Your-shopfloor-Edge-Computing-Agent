import { describe, expect, it } from 'vitest'
import { createTaskTerminal } from './taskTerminal'

const result = {
  model_knowledge_written: false,
  feedback_added: 2,
  validation_codes: ['untraceable_number'],
  outcome: 'validation_rejected',
}

describe('task terminal reducer', () => {
  it('passes the structured learning result through unchanged', () => {
    const terminal = createTaskTerminal()
    expect(terminal.settle({ phase: 'failed', code: 'learn_validation_failed', result })).toEqual({
      phase: 'failed', error: '', code: 'learn_validation_failed', result,
    })
  })

  it('settles watchdog, missing-token and start failures through one path', () => {
    for (const event of [
      { phase: 'timeout', code: 'task_timeout', error: 'watchdog' },
      { phase: 'failed', code: 'task_no_token', error: 'missing token' },
      { phase: 'failed', error: 'start failed' },
    ]) {
      const terminal = createTaskTerminal()
      expect(terminal.settle(event)?.phase).toBe(event.phase)
      expect(terminal.settle({ phase: 'done' })).toBeNull()
    }
  })

  it('ignores progress events and duplicate terminal replays', () => {
    const terminal = createTaskTerminal()
    expect(terminal.settle({ phase: 'start' })).toBeNull()
    expect(terminal.settle({ phase: 'done' })).not.toBeNull()
    expect(terminal.settle({ phase: 'failed', error: 'stale replay' })).toBeNull()
  })
})
