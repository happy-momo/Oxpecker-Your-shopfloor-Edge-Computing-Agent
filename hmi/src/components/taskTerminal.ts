export interface LearnResult {
  model_knowledge_written: boolean
  feedback_added: number
  validation_codes: string[]
  outcome: 'succeeded' | 'validation_rejected' | 'failed' | string
}

export type TerminalPhase = 'done' | 'failed' | 'timeout'

export interface TaskTerminal {
  phase: TerminalPhase
  error: string
  code: string
  result?: LearnResult
}

export interface TaskEvent {
  phase?: string
  error?: string
  code?: string
  result?: LearnResult
}

/** Terminal reducer shared by SSE, watchdog and action-start failures. */
export function createTaskTerminal() {
  let settled = false

  function settle(event: TaskEvent): TaskTerminal | null {
    if (settled || !['done', 'failed', 'timeout'].includes(event.phase || '')) return null
    settled = true
    return {
      phase: event.phase as TerminalPhase,
      error: event.error || '',
      code: event.code || '',
      ...(event.result ? { result: event.result } : {}),
    }
  }

  return { settle, isSettled: () => settled }
}
