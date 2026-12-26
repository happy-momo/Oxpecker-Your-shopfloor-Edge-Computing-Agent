export const ALERT_FOLD_AT = 3

/** Bulk acknowledgement covers every active row, not only the visible page. */
export function canAcknowledgeAll(alertCount: number): boolean {
  return alertCount >= 2
}

export function canFoldAlerts(alertCount: number): boolean {
  return alertCount > ALERT_FOLD_AT
}

export function visibleAlerts<T>(alerts: T[], expanded: boolean): T[] {
  return expanded ? alerts : alerts.slice(0, ALERT_FOLD_AT)
}

/** A backfill repeats the latest window; only a new same-asset window commits
 * a new snapshot whose alert rows need to be read again. */
export function shouldRefreshAlertsForSnapshot(
  snapshotAssetId: string,
  currentAssetId: string,
  windowEnd: string | undefined,
  refreshedWindowEnd: string,
): boolean {
  return snapshotAssetId === currentAssetId && Boolean(windowEnd)
    && windowEnd !== refreshedWindowEnd
}
