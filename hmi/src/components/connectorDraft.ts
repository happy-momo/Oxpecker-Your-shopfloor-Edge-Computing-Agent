import type { ScanInput } from '../api'

export interface ScanScope {
  observe_s: number
  modbus_ranges: Array<{ area: string; start: number; count: number }>
}

export interface PreparedScan {
  input: ScanInput
  revision: string
}

export type ConnectorDraft = Pick<ScanInput, 'kind' | 'url' | 'topic' | 'credential_id' | 'params'>

/** Only an ID created by this editor session is safe to overwrite or discard.
 *  An existing asset credential is not pending even before the next save. */
export function isPendingCredential(id: string, pendingId: string): boolean {
  return Boolean(id) && id === pendingId
}

export function rotationCredentialId(
  currentId: string, pendingId: string, createId: () => string,
): string {
  return isPendingCredential(currentId, pendingId) ? currentId : createId()
}

function stable(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(stable)
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value as Record<string, unknown>)
      .sort(([a], [b]) => a.localeCompare(b)).map(([key, item]) => [key, stable(item)]))
  }
  return value
}

/** A scope edit resets stale results inside the panel; it must not unmount the
 *  controls that the operator is using to make that edit. */
export function scanPanelMounted(preparedRevision: string): boolean {
  return Boolean(preparedRevision)
}

/** One connection/mapping revision shared by discovery, test and save. */
export function connectionRevision(input: ConnectorDraft, scope: ScanScope): string {
  return JSON.stringify(stable({ input, scope }))
}

/** The scan contract deliberately has no plaintext credential property. */
export function scanInput(input: ConnectorDraft, scope: ScanScope): ScanInput {
  const params = { ...(input.params || {}) }
  return {
    kind: input.kind,
    url: input.url.trim(),
    topic: input.kind === 'mqtt' ? input.topic?.trim() : '',
    credential_id: input.credential_id || '',
    params,
    observe_s: input.kind === 'mqtt' ? scope.observe_s : undefined,
    modbus_ranges: input.kind === 'modbus'
      ? scope.modbus_ranges.map((range) => ({ ...range })) : undefined,
    max_points: 500,
  }
}
