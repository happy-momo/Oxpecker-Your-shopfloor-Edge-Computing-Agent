// Endpoint catalog — one named function per backend route. The old
// implementation scattered inline `api.get/post/patch` calls across views; this
// module is now the single place that knows the URL + payload/field contract.
// Field names were verified against the old view sources (git 69259d21^
// tree: views/Alerts.vue, Assets.vue, Qa.vue, Runlog.vue, Reports.vue,
// Knowledge.vue, Feedback.vue, Settings.vue, AssetHub.vue) and against the
// backend routers (server/router_*.py). Envelope unwrapping stays in http.ts.
//
// All functions return the unwrapped `data` (or null/undefined per backend);
// failures throw ApiError/UnauthorizedError (401 handling in http.ts).

import { api, connectSSE, downloadFile, downloadJsonFile } from './http'

// ---- shared payload/response types (field names == backend contract) ---- //

/** Normal and alarm bounds for one metric (PATCH /metrics/{key}/thresholds). */
export interface ThresholdBands {
  norm_min?: number | null
  norm_max?: number | null
  warn_min?: number | null
  warn_max?: number | null
  crit_min?: number | null
  crit_max?: number | null
  /** Explicit full-snapshot replacement; omitted keeps legacy partial PATCH. */
  replace?: boolean
}

/** QA answer provenance — snapshot the answer was actually built from. */
export interface QaSnapshotRef {
  window_end: string
  trust: string
  status: string
  overall_level: string
}

/** Response of POST /api/assets/{id}/ask (server/routes …/router_actions.py). */
export interface QaAnswer {
  content: string
  used_provider: string
  used_role: string | null
  degraded: boolean
  degraded_reason?: string
  elapsed_s: number
  snapshot: QaSnapshotRef | null
}

/** Response of POST /api/assets/{id}/report | /learn | /run-now: a task token
 * the client watches on /stream/task/{token} (queued→start→done/failed). */
export interface TaskToken {
  token: string
  [k: string]: any
}

// ---- overview / meta ---- //

/** Sparkline series embedding: 0 disables it, N embeds the last N snapshots. */
export const fetchOverview = (history = 8) =>
  api.get<any>(`/api/overview?history=${history}`)

export const fetchVersion = () => api.get<any>('/api/version')

export const fetchConfig = () => api.get<any>('/api/config')
export const fetchConfiguration = () => api.get<ConfigurationView>('/api/configuration')

export interface ConfigurationMutationResult {
  asset_id: string
  warnings: string[]
}

export interface ConnectorSource {
  kind: 'rest' | 'mqtt' | 'opcua' | 'modbus'
  url?: string
  topic?: string
  poll_interval_s?: number
  credential_id?: string
  params?: Record<string, unknown>
}

export interface AssetConfiguration {
  asset_id: string
  name: string
  kind: string
  description: string
  sample_freq_s: number
  window_s: number
  enabled: boolean
  scenario_notes: string[]
  downtime_windows: Array<Record<string, unknown>>
  metrics: Array<Record<string, unknown>>
  source: ConnectorSource | null
  credential_configured?: boolean
  runtime?: Record<string, unknown>
}

export interface ConfigurationView {
  assets: AssetConfiguration[]
  credential_store_available: boolean
  protocols: Record<string, 'ready' | 'planned'>
}

export interface AssetConfigurationInput extends Omit<AssetConfiguration, 'credential_configured' | 'runtime' | 'source'> {
  source: ConnectorSource
}

export interface AssetBackup {
  format: string
  version: number
  config_revision: string
  asset: Record<string, unknown>
  source: ConnectorSource | null
  credentials_included: false
}

export interface ConnectorTestRun {
  run: number
  ok: boolean
  sample_count?: number
  error?: string
  code?: string
  error_params?: { status?: number; area?: string; start?: number }
  issues?: string[]
  // stable diagnostic codes + safe interpolation values, same index as issues
  issue_codes?: string[]
  // array form pairs with issues; a lone issue_code carries a single object
  issue_params?: Array<Record<string, unknown>> | Record<string, unknown>
  // an uncoded run failure ("Run N failed") carries its own code
  issue_code?: string
}

export interface ConnectorTestResult {
  ok: boolean
  runs: ConnectorTestRun[]
  total_samples: number
  issues: string[]
  issue_codes?: string[]
  issue_params?: Array<Record<string, unknown>>
  sample_preview: Array<Record<string, unknown>>
}

export type ConnectorCredentialsInput =
  | { headers: Record<string, string> }
  | { username: string; password: string; private_key_password?: string }
  | { private_key_password: string }

/** Scheduler liveness (status ok|degraded + heartbeat age + per-asset data). */
export const fetchHealth = () => api.get<any>('/api/health')

/** Fleet run-observability (model success rate, MTTA, disk, per-asset counts). */
export const fetchStats = () => api.get<any>('/api/stats')

// ---- assets ---- //

/** Card wall: per-asset runtime (state/trust/coverage/latest_values/alerts). */
export const fetchAssets = () => api.get<any>('/api/assets')
export const createAssetConfiguration = (config: AssetConfigurationInput) =>
  api.post<ConfigurationMutationResult>('/api/assets', config)
export const updateAssetConfiguration = (id: string, config: AssetConfigurationInput) =>
  api.put<ConfigurationMutationResult>(`/api/assets/${encodeURIComponent(id)}/configuration`, config)
export const deleteAssetConfiguration = (id: string, revision: string) =>
  api.delete<ConfigurationMutationResult & { history_preserved: boolean }>(
    `/api/assets/${encodeURIComponent(id)}/configuration`, { expected_revision: revision })
export const downloadAssetBackup = (id: string) =>
  downloadJsonFile<AssetBackup>(
    `/api/assets/${encodeURIComponent(id)}/backup.json`,
    `${id}-backup.json`,
  )
export const putConnectorCredentials = (id: string, credentials: ConnectorCredentialsInput) =>
  api.put<{ credential_id: string; configured: boolean }>(
    `/api/connector-credentials/${encodeURIComponent(id)}`, credentials)
export const deleteConnectorCredentials = (id: string) =>
  api.delete<{ deleted: boolean }>(`/api/connector-credentials/${encodeURIComponent(id)}`)
export const testConnector = (config: AssetConfigurationInput) =>
  api.post<ConnectorTestResult>('/api/connectors/test', config)

// ---- alert notification channels (v0.11 generic JSON webhook) ---- //

/** Public channel shape: routing fields + masked secret presence. The URL
 *  (which may embed a DingTalk access_token) NEVER comes back in plaintext. */
export interface NotificationChannel {
  id: string
  name: string
  enabled: boolean
  secret_ref: string
  min_level: 'warn' | 'critical'
  assets: string[]
  subjects: string[]
  template: string
  timeout_s: number
  cooldown_s: number
  url_masked: string
  secret_configured: boolean
}

export interface NotificationChannelInput {
  id: string
  name: string
  enabled?: boolean
  min_level?: 'warn' | 'critical'
  assets?: string[]
  subjects?: string[]
  template?: string
  timeout_s?: number
  cooldown_s?: number
  /** write-only secret; empty on update keeps the stored URL/headers */
  url?: string
  headers?: Record<string, string>
}

export interface NotificationsView {
  channels: NotificationChannel[]
  credential_store_available: boolean
}

export interface NotificationTestResult {
  ok: boolean
  status_code: number | null
  error: string
}

export const fetchNotifications = () => api.get<NotificationsView>('/api/notifications')
export const createNotificationChannel = (input: NotificationChannelInput) =>
  api.post<{ id: string }>('/api/notifications', input)
export const updateNotificationChannel = (id: string, input: NotificationChannelInput) =>
  api.put<{ id: string }>(`/api/notifications/${encodeURIComponent(id)}`, input)
export const deleteNotificationChannel = (id: string) =>
  api.delete<{ deleted: boolean; warnings: string[] }>(
    `/api/notifications/${encodeURIComponent(id)}`)
export const testNotificationChannel = (id: string) =>
  api.post<NotificationTestResult>(`/api/notifications/${encodeURIComponent(id)}/test`)

// ---- point discovery (auto-scan + LLM suggestions) ---- //

/** One discovered point from a protocol scan (OPC UA browse / Modbus probe /
 *  MQTT wildcard observe). ref is the native identifier used in the
 *  node_map / register_map / field_map when the operator confirms a mapping. */
export interface DiscoveredPoint {
  ref: string
  path: string
  value_type: string
  current_value: unknown
  writable_hint?: boolean
  evidence?: Record<string, unknown>
}

export interface ScanInput {
  kind: 'rest' | 'opcua' | 'modbus' | 'mqtt'
  url: string
  topic?: string
  params?: Record<string, unknown>
  credential_id?: string
  max_points?: number
  observe_s?: number
  modbus_ranges?: Array<{ area: string; start: number; count: number }>
}

export interface ScanResult {
  kind: string
  points: DiscoveredPoint[]
  found_n: number
  scanned_at: number
}

export interface MappingSuggestion {
  ref: string
  metric_key: string
  unit: string
  description: string
  confidence: number
  reason: string
}

export interface SuggestionSet {
  suggestions: MappingSuggestion[]
  dropped: number
  error: string | null
}

/** Start a background point scan → task token (watch /stream/task/{token}). */
export const scanConnector = (input: ScanInput) =>
  api.post<{ token: string; queued: boolean }>('/api/connectors/scan', input)

/** Fetch a completed scan result (cached 10 min server-side). */
export const fetchScanResult = (token: string) =>
  api.get<ScanResult>(`/api/connectors/scan/${encodeURIComponent(token)}`)

/** LLM mapping suggestions for a scan (fail-closed validated server-side). */
export const suggestMetricMappings = (token: string, intent: string) =>
  api.post<SuggestionSet>('/api/connectors/suggest', { token, intent })

/** Full asset record + asset_md + downtime_windows + source_kind. */
export const fetchAsset = (id: string) => api.get<any>(`/api/assets/${id}`)

/** Historical snapshots, oldest-first. includeMetrics → per-metric arrays. */
export const fetchSnapshots = (id: string, limit = 40, includeMetrics = true) =>
  api.get<any>(
    `/api/assets/${id}/snapshots?limit=${limit}&include_metrics=${includeMetrics ? 1 : 0}`)

// ---- reports / knowledge ---- //

/** Report list rows: {date, degraded, provider, meta, has_report}. */
export const fetchReports = (id: string) =>
  api.get<any>(`/api/assets/${id}/reports`)

/** One day's report: {date, report_md, meta, snapshot, degraded, provider}. */
export const fetchReport = (id: string, date: string) =>
  api.get<any>(`/api/assets/${id}/reports/${date}`)

export const fetchKnowledge = (id: string) =>
  api.get<any>(`/api/assets/${id}/knowledge`)

// ---- audit / alerts / feedback ---- //

/** Audit rows {rows, next_before, total}; `before` = rows already consumed
 * from the newest end (offset cursor — stable for audit browsing). */
export const fetchRunlog = (id: string, before?: number, limit = 300) => {
  let p = `/api/assets/${id}/runlog?limit=${limit}`
  if (before !== undefined) p += `&before=${encodeURIComponent(String(before))}`
  return api.get<any>(p)
}

/** Alert records; includeAcked=true keeps the ack history after a reload. */
export const fetchAlerts = (id: string, includeAcked = false) =>
  api.get<any>(`/api/assets/${id}/alerts?include_acked=${includeAcked ? 1 : 0}`)

// ---- actions ---- //

/** Synchronous manual sample run: returns the snapshot (+ task token). */
export const runNow = (id: string) =>
  api.post<any>(`/api/assets/${id}/run-now`)

/** Background report generation → TaskToken (watch /stream/task/{token}). */
export const triggerReport = (id: string) =>
  api.post<any>(`/api/assets/${id}/report`)

/** Background learn pass → TaskToken (watch /stream/task/{token}). */
export const triggerLearn = (id: string) =>
  api.post<any>(`/api/assets/${id}/learn`)

/** Ask the QA engine. Refusals arrive as a thrown ApiError whose message is
 * the backend error code (`no_fresh_snapshot: …` / `provider_failed: …`). */
export const ask = (id: string, question: string, allowStale = false) =>
  api.post<QaAnswer>(`/api/assets/${id}/ask`,
    { question, allow_stale: allowStale })

/** Acknowledge one alert (epoch-seconds ts); note feeds the learn loop,
 * operator is the shift-crew signature persisted as ack_by + audit actor. */
export const ackAlert = (id: string, ts: number, note: string, operator: string) =>
  api.post<any>(`/api/assets/${id}/alerts/${ts}/ack`, { ts, note, operator })

/** Bulk-ack one asset, optionally scoped to an alert subject (warn/critical/offline/stale). */
export const ackAllAsset = (id: string, subject: string | null | undefined,
  note: string, operator: string) =>
  api.post<any>(`/api/assets/${id}/alerts/ack-all`, { subject: subject || null, note, operator })

/** Fleet-wide sweep across every asset (post-outage batch). */
export const ackAllFleet = (note: string, subject: string | null | undefined,
  operator: string) =>
  api.post<any>('/api/alerts/ack-all', { subject: subject || null, note, operator })

/** Update one metric's alarm bands → {changed: {field: [old, new]}, metric}. */
export const patchThresholds = (id: string, metricKey: string, bands: ThresholdBands) =>
  api.patch<any>(`/api/assets/${id}/metrics/${metricKey}/thresholds`, bands)

/** Deterministic alarm-band suggestion from measured snapshot statistics
 *  (no LLM). sufficient=false when the asset lacks snapshot history —
 *  the caller should keep the button disabled in that case. */
export interface CalibrationSuggestion {
  sufficient: boolean
  snapshots?: number
  needed?: number
  total_samples?: number
  needed_samples?: number
  reason?: string
  basis?: { p50: number; p95: number; std: number; observed_min: number | null }
  suggest?: Required<Omit<ThresholdBands, 'replace'>>
}
export const suggestCalibration = (id: string, metricKey: string) =>
  api.get<CalibrationSuggestion>(`/api/assets/${id}/metrics/${metricKey}/calibration`)

/** Operator feedback note — recorded and fed into the learn loop.
 * operator prefixes the note with the crew signature for attribution. */
export const sendFeedback = (id: string, note: string, operator = '') =>
  api.post<any>(`/api/assets/${id}/feedback`, { note, operator })

// ---- triage card (quick fault location, spec 2026-12-29) ---- //

/** One ranked cause: a band-crossing metric, or the data link itself. */
export interface TriageCandidate {
  metric: string | null
  unit: string
  level: string
  mean: number | null
  max: number | null
  min: number | null
  band: Partial<ThresholdBands>
  trend_word: string
  kind?: 'data_link'
  reason?: string
  evidence: { window_end: string }
}

export interface TriageRecurrence {
  subject: string
  count_7d: number
  count_total: number
  last_ts: number
  interval_trend: 'shortening' | 'lengthening' | 'steady' | 'unknown'
}

export interface TriageDrift {
  metric: string
  unit: string
  direction: 'rising' | 'falling'
  windows: number
  first: number
  last: number
  change: number
  r2: number
  span_days: number
}

export interface TriageRecovery {
  subject: string
  alert_ts: number
  recovered: boolean | null
  recovery_windows: number | null
  recovery_s: number | null
}

export interface TriageChronic {
  window_count: number
  span_days: number | null
  recurrences: TriageRecurrence[]
  drifts: TriageDrift[]
  recoveries: TriageRecovery[]
}

/** A past handling note (ack note or feedback), most relevant first. */
export interface TriageExperience {
  ts: number | null
  source: 'ack' | 'feedback'
  subject: string
  by: string
  note: string
}

/** Response of POST /api/assets/{id}/triage. Refusals (no_fresh_snapshot /
 * prompt_too_large) throw ApiError like ask; a provider outage returns
 * degraded=true with the deterministic fact card intact. */
export interface TriageCard {
  candidates: TriageCandidate[]
  chronic: TriageChronic
  experience: TriageExperience[]
  subject: string
  alert: { ts: number; subject: string; headline: string } | null
  content: string
  used_provider: string
  used_role: string | null
  degraded: boolean
  degraded_reason: string
  elapsed_s: number
  snapshot: QaSnapshotRef | null
}

export const fetchTriage = (id: string, alertTs?: number, lang: 'zh' | 'en' = 'zh') =>
  api.post<TriageCard>(`/api/assets/${id}/triage`,
    { alert_ts: alertTs ?? null, lang })

/** One-click useful/not-useful vote — zero-burden, signature optional. */
export const voteTriage = (id: string, verdict: 'useful' | 'not_useful',
  alertTs?: number, operator = '') =>
  api.post<{ recorded: boolean; verdict: string }>(`/api/assets/${id}/triage/vote`,
    { verdict, alert_ts: alertTs ?? null, operator })

// ---- downloads / task streams ---- //

/** Authenticated report download (bearer token rides the fetch headers).
 *  'html' is the standalone print/handoff export (stdlib-rendered backend). */
export const downloadReport = (id: string, date: string, kind: 'md' | 'json' | 'html') =>
  downloadFile(`/api/assets/${id}/reports/${date}/download.${kind}`,
    `${id}_${date}.${kind}`)

/** Authenticated audit CSV export. */
export const downloadRunlog = (id: string) =>
  downloadFile(`/api/assets/${id}/runlog.csv`, `${id}-runlog.csv`)

/** SSE task stream for report/learn/run-now tokens (phase queued→done/failed). */
export const connectTaskStream = (token: string, onEvent: (kind: string, data: any) => void) =>
  connectSSE(`/stream/task/${token}`, onEvent)
