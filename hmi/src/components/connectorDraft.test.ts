import { describe, expect, it } from 'vitest'
import {
  connectionRevision, isPendingCredential, rotationCredentialId, scanInput, scanPanelMounted,
  type ConnectorDraft, type ScanScope,
} from './connectorDraft'

const scope: ScanScope = {
  observe_s: 10,
  modbus_ranges: [{ area: 'holding_registers', start: 0, count: 125 }],
}

function draft(overrides: Partial<ConnectorDraft> = {}): ConnectorDraft {
  return {
    kind: 'rest', url: ' https://127.0.0.1/data ', topic: '', credential_id: 'cred-1',
    params: { timeout_s: 10, start_param: 'start', field_map: { temp: 'value' } },
    ...overrides,
  }
}

describe('connector credential ownership', () => {
  it('rotates a saved credential to a new ID instead of overwriting it', () => {
    expect(rotationCredentialId('saved-credential', '', () => 'new-credential'))
      .toBe('new-credential')
    expect(isPendingCredential('saved-credential', '')).toBe(false)
  })

  it('updates only the temporary credential owned by this editor session', () => {
    expect(rotationCredentialId('temporary', 'temporary', () => 'unused'))
      .toBe('temporary')
    expect(isPendingCredential('temporary', 'temporary')).toBe(true)
    expect(isPendingCredential('another-credential', 'temporary')).toBe(false)
    expect(isPendingCredential('', '')).toBe(false)
  })

  it('stops owning the temporary credential after a successful asset save', () => {
    const pendingAfterSave = ''
    expect(isPendingCredential('new-credential', pendingAfterSave)).toBe(false)
    expect(rotationCredentialId('new-credential', pendingAfterSave, () => 'next-rotation'))
      .toBe('next-rotation')
  })
})

describe('connector discovery revision', () => {
  it('keeps the prepared scan panel mounted while its scope revision changes', () => {
    const prepared = connectionRevision(draft(), scope)
    expect(scanPanelMounted('')).toBe(false)
    expect(scanPanelMounted(prepared)).toBe(true)
    const changed = connectionRevision(draft(), {
      ...scope, modbus_ranges: [{ area: 'holding_registers', start: 100, count: 2 }],
    })
    expect(changed).not.toBe(prepared)
    expect(scanPanelMounted(prepared)).toBe(true)
  })

  it('changes when connection or scan scope changes, not for key insertion order', () => {
    const initial = connectionRevision(draft(), scope)
    expect(connectionRevision(draft({ url: 'https://127.0.0.1/other' }), scope)).not.toBe(initial)
    expect(connectionRevision(draft({ credential_id: 'other' }), scope)).not.toBe(initial)
    expect(connectionRevision(draft(), { ...scope, observe_s: 11 })).not.toBe(initial)
    expect(connectionRevision(draft(), {
      ...scope, modbus_ranges: [{ area: 'input_registers', start: 4, count: 2 }],
    })).not.toBe(initial)
    expect(connectionRevision(draft({ params: { field_map: { temp: 'value' }, start_param: 'start', timeout_s: 10 } }), scope))
      .toBe(initial)
  })

  it('keeps scan requests on credential references and protocol-specific scope', () => {
    const rest = scanInput(draft(), scope)
    expect(rest).toMatchObject({ url: 'https://127.0.0.1/data', credential_id: 'cred-1' })
    expect(rest.observe_s).toBeUndefined()
    expect(rest.modbus_ranges).toBeUndefined()
    expect(JSON.stringify(rest)).not.toContain('password')

    const mqtt = scanInput(draft({ kind: 'mqtt', topic: ' line/# ', params: { qos: 1 } }), scope)
    expect(mqtt).toMatchObject({ topic: 'line/#', observe_s: 10, params: { qos: 1 } })

    const modbus = scanInput(draft({ kind: 'modbus' }), scope)
    expect(modbus.modbus_ranges).toEqual(scope.modbus_ranges)
    expect(modbus.modbus_ranges).not.toBe(scope.modbus_ranges)
    expect(modbus.modbus_ranges?.[0]).not.toBe(scope.modbus_ranges[0])
  })
})
