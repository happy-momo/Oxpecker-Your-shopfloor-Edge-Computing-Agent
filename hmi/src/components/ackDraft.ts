interface AckAlertIdentity {
  asset_id: string
  ts: number
}

/** Stable target identity for an acknowledgement draft. Parent updates may
 * recreate an equivalent assets array; that must not erase operator input. */
export function ackDialogTargetKey(
  alert: AckAlertIdentity | null,
  assets: string[] | undefined,
  fleet: boolean,
  subject: string | undefined,
): string {
  return JSON.stringify([
    alert ? [alert.asset_id, alert.ts] : null,
    assets ?? null,
    fleet,
    subject ?? null,
  ])
}
