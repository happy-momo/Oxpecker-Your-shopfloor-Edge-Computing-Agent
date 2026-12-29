// Central client state: asset registry + live telemetry + alerts.
// Kept small & reactive; SSE pushes update it in place so Dashboard, Monitor and
// Alerts all react to the same source of truth without separate polling.

import { defineStore } from 'pinia'
import { api, connectSSE, setToken, UnauthorizedError, SSEStatus } from '../api/http'
import { ackAllAsset, ackAllFleet } from '../api'
import { i18n } from '../i18n'
import { apiMsg } from '../i18n/apiMsg'

export interface MetricLive {
  key: string
  unit: string
  n: number
  mean?: number | null
  min?: number | null
  max?: number | null
  p95?: number | null
  level?: string
  slope?: number | null
  over_warn_runs?: number
  over_crit_runs?: number
}

export interface SnapshotPayload {
  asset_id: string
  status: string
  trust: string
  coverage: number
  overall_level: string
  headline: string
  window_end: string
  sample_count: number
  metrics?: MetricLive[]
}

export interface SparkPoint {
  window_end: string
  value: number | null
  level: string
}

export interface MetricSpec {
  key: string
  unit: string
  description?: string
  norm_min?: number | null
  norm_max?: number | null
  warn_min?: number | null
  warn_max?: number | null
  crit_min?: number | null
  crit_max?: number | null
  persist?: number
  min_samples?: number
}

export interface AssetCard {
  asset_id: string
  name: string
  kind: string
  description?: string
  window_s?: number
  sample_freq_s?: number
  metrics?: MetricSpec[]
  downtime_windows?: any[]
  config?: {
    metrics?: MetricSpec[]
    downtime_windows?: any[]
    [k: string]: any
  }
  runtime: {
    state: string
    trust: string
    coverage: number
    overall_level: string
    worst_metric_level: string
    state_reason: string
    sample_count: number
    window_end: string
    headline: string
    latest_values: Record<string, number | null>
    /** per-metric live level (info|warn|critical) — ranks ledger cells
     * worst-first so excursions stay visible on many-metric assets */
    latest_levels: Record<string, string>
    alerts: number
    series?: SparkPoint[]
  }
}

export interface AlertRec {
  asset_id: string
  state: string
  subject?: string
  reason: string
  overall_level?: string
  headline: string
  window_end: string
  ts: number
  acked: boolean
  acked_at?: string | number | null  // epoch SECONDS (backend) — formatTs handles both
  ack_note?: string
  /** operator signature recorded at ack time (shift-crew attribution) */
  ack_by?: string
  dedup_key: string
}

export interface SnapshotRow {
  filename: string
  window_end: string
  status: string
  trust: string
  coverage: number
  overall_level: string
  sample_count: number
  headline: string
  metrics?: MetricLive[]
}

export type Conn = 'connecting' | 'online' | 'reconnecting' | 'offline'

export interface FleetKpi {
  total: number
  healthy: number
  warn: number
  critical: number
  degraded: number  // offline/stale/unknown
  unackedAlerts: number
  avgCoverage: number
}

interface RT {
  overviewCards: AssetCard[]
  live: Record<string, SnapshotPayload>
  alerts: AlertRec[]
  /** some per-asset alert reads failed on the last loadAlerts — the list is
   * partial, not empty (an ops surface must not fake "all clear") */
  alertsPartialFailure: boolean
  ready: boolean
  pinRequired: boolean
  conn: Conn
  lastEventAt: number
  history: Record<string, SnapshotRow[]>
  demo: boolean
  version: string
  dataFreshnessS: number
  _closers: Array<() => void>
  _streamStatus: Record<string, SSEStatus>
  loadError: string
  /** bumped after a successful mid-session re-PIN — views that kept a load
   * error from the expired token watch this to retry their own reads */
  authEpoch: number
  /** reactive wall clock (seconds) — bumped every second so relative ages
   * ("42 秒前") advance without waiting for an SSE event */
  nowSec: number
  _clockTimer: number
  /** one-shot flag so both streams opening doesn't double-resync */
  _resyncDirty: boolean
}

export const useRuntime = defineStore('runtime', {
  state: (): RT => ({
    overviewCards: [],
    live: {},
    alerts: [],
    alertsPartialFailure: false,
    ready: false,
    pinRequired: false,
    conn: 'connecting',
    lastEventAt: 0,
    history: {},
    demo: false,
    version: '',
    dataFreshnessS: 3600,
    _closers: [],
    _streamStatus: {},
    loadError: '',
    authEpoch: 0,
    nowSec: Math.floor(Date.now() / 1000),
    _clockTimer: 0,
    _resyncDirty: false,
  }),
  getters: {
    assets: (s) => s.overviewCards,
    assetById: (s) => (id: string) => s.overviewCards.find((c) => c.asset_id === id),
    liveFor: (s) => (id: string) => s.live[id] || null,
    overallAlertCount: (s) => s.alerts.filter((a) => !a.acked).length,
    alertCountFor: (s) => (id: string) =>
      s.alerts.filter((a) => !a.acked && a.asset_id === id).length,
    ackedAlerts: (s) => s.alerts.filter((a) => a.acked),
    unackedAlerts: (s) => s.alerts.filter((a) => !a.acked),
    fleetKpi: (s): FleetKpi => {
      const cards = s.overviewCards
      // warn/critical are ALARM levels (overall_level), not machine states —
      // AssetState has no 'warn'/'critical' members, so counting by state made
      // these KPIs permanently zero while real alarms burned (P0 fix).
      const byLevel = (lv: string) =>
        cards.filter((c) => (c.runtime.overall_level || '') === lv).length
      const byState = (st: string) =>
        cards.filter((c) => (c.runtime.state || '') === st).length
      const cov = cards.length
        ? cards.reduce((acc, c) => acc + (c.runtime.coverage || 0), 0) / cards.length
        : 0
      return {
        total: cards.length,
        healthy: byState('healthy') + byState('partial'),
        warn: byLevel('warn'),
        critical: byLevel('critical'),
        degraded: byState('offline') + byState('stale') + byState('unknown') +
          byState('insufficient'),
        unackedAlerts: s.alerts.filter((a) => !a.acked).length,
        avgCoverage: cov,
      }
    },
    /** Metric specs for an asset — prefer live snapshot metrics order, fall back to config. */
    metricsOf(): (id: string) => MetricSpec[] {
      return (id: string) => {
        const card = this.assetById(id)
        return card?.config?.metrics || card?.metrics || []
      }
    },
  },
  actions: {
    async bootstrap(askPin: (error?: string) => Promise<string | null>) {
      this.loadError = ''
      try {
        await this.loadVersion()
        await this.loadOverview()
        await this.loadAlerts()
        this.pinRequired = false
      } catch (e) {
        if (e instanceof UnauthorizedError) {
          this.pinRequired = true
          let authError = ''
          while (true) {
            const pin = await askPin(authError)
            if (!pin) {
              this.loadError = i18n.global.t('pin.requiredToConnect')
              break
            }
            let r: { enabled?: boolean; token?: string }
            try {
              // POST /api/auth/pin → envelope {ok, data:{enabled, token}};
              // http.ts unwraps the envelope, so the token rides on `r.token`.
              // The old `r?.data?.token` read undefined off the already-unwrapped
              // payload → setToken('') → every later call 401'd and the user was
              // stuck re-prompting forever (carry-forward fix, Task 3 review).
              r = await api.post<{ enabled?: boolean; token?: string }>('/api/auth/pin', { pin })
            } catch (pinError) {
              this.pinRequired = true
              authError = pinError instanceof Error
                ? i18n.global.t('pin.verifyFailed', { msg: apiMsg(pinError) })
                : i18n.global.t('pin.verifyFailedRetry')
              continue
            }
            setToken(r?.token || '')
            this.pinRequired = false
            this.authEpoch++   // views retry reads that failed on the old token
            try {
              await this.loadVersion()
              await this.loadOverview()
              await this.loadAlerts()
              break
            } catch (loadError) {
              this.loadError = loadError instanceof Error ? loadError.message : String(loadError)
              break
            }
          }
        } else {
          // Server unreachable / unexpected failure: surface it instead of
          // leaving the app on a skeleton screen forever. The UI shows the
          // message with a retry; the streams still start so a recovering
          // backend repopulates live data.
          this.loadError = e instanceof Error ? e.message : String(e)
        }
      }
      this.ready = true
      this.startStreams()
    },
    async retryBootstrap(askPin: (error?: string) => Promise<string | null>) {
      await this.bootstrap(askPin)
      if (!this.loadError) await this.loadOverview(true)
    },
    async loadVersion() {
      try {
        const d = await api.get<any>('/api/version')
        this.demo = !!d?.demo
        this.version = d?.version || ''
      } catch {
        /* version is informational */
      }
      try {
        const c = await api.get<any>('/api/config')
        this.dataFreshnessS = c?.data_freshness_s || 3600
      } catch {
        /* keep default */
      }
    },
    async loadOverview(withHistory = false) {
      const d = await api.get<any>(
        withHistory ? '/api/overview?history=8' : '/api/overview')
      this.overviewCards = d?.cards || []
      // backfill live from latest snapshot per card
      for (const c of this.overviewCards) {
        const rt = c.runtime
        this.live[c.asset_id] = {
          asset_id: c.asset_id,
          status: rt.state,
          trust: rt.trust,
          coverage: rt.coverage,
          overall_level: rt.overall_level,
          headline: rt.headline,
          window_end: rt.window_end,
          sample_count: rt.sample_count,
        }
      }
    },
    async loadAlerts() {
      const cards = this.overviewCards
      // parallel + include acked so the history survives a reload; the
      // reserved _system ledger (agent self-alerts) rides a dedicated route
      // because it is not a config asset — without it self-alerts would be
      // invisible on the ops surface (W2)
      const results = await Promise.allSettled([
        ...cards.map((c) =>
          api.get<AlertRec[]>(`/api/assets/${c.asset_id}/alerts?include_acked=true`)),
        api.get<AlertRec[]>('/api/self/alerts?include_acked=true'),
      ])
      const all: AlertRec[] = []
      let failed = 0
      for (const r of results) {
        if (r.status === 'fulfilled' && Array.isArray(r.value)) all.push(...r.value)
        else failed++
      }
      all.sort((a, b) => b.ts - a.ts)
      this.alerts = all
      // failed reads must not silently render as "没有符合条件的告警" — the
      // alert list is an operations surface, a partial outage is a fact
      this.alertsPartialFailure = failed > 0
    },
    startStreams() {
      // idempotent: callers may re-enter after a PIN round-trip
      this.stopStreams()
      const stamp = () => { this.lastEventAt = Date.now() }

      // reactive wall clock: relative ages must advance on their own, not only
      // when an SSE event happens to trigger a re-render (P0 fix #38)
      this.nowSec = Math.floor(Date.now() / 1000)
      this._clockTimer = window.setInterval(() => {
        this.nowSec = Math.floor(Date.now() / 1000)
      }, 1000)

      // Each stream reports its own health into _streamStatus; `conn` is the
      // aggregate. Writing it directly from two callbacks made the indicator
      // flap (one stream open + one reconnecting → status flipped on each event).
      // A stream that (re)opens after a drop triggers a full resync — the server
      // replay cache may have been reset (restart), so anything that changed
      // while we were disconnected would otherwise drift forever.
      const setStatus = (name: string, st: SSEStatus) => {
        this._streamStatus[name] = st
        const states = Object.values(this._streamStatus)
        if (states.includes('open')) this.conn = 'online'
        else if (states.includes('connecting')) this.conn = 'connecting'
        else this.conn = 'reconnecting'
        if (st === 'open') {
          // one shared resync per tick; both streams open on startup
          this._resyncDirty = true
          window.setTimeout(() => {
            if (!this._resyncDirty) return
            this._resyncDirty = false
            this.loadOverview(true).catch(() => { /* next reconnect retries */ })
            this.loadAlerts().catch(() => { /* next reconnect retries */ })
          }, 500)
        }
      }

      const closeTel = connectSSE('/stream/telemetry', (kind, data) => {
        stamp()
        if (kind === 'snapshot' && data && data.asset_id) {
          this.live[data.asset_id] = { ...this.live[data.asset_id], ...data }
          const card = this.assetById(data.asset_id)
          if (card) {
            card.runtime.state = data.status
            card.runtime.trust = data.trust
            card.runtime.coverage = data.coverage
            card.runtime.overall_level = data.overall_level
            card.runtime.window_end = data.window_end
            card.runtime.sample_count = data.sample_count
            card.runtime.headline = data.headline
            // keep the card's numbers alive too: latest metric values, trend
            // thumbnail and per-asset alert badge otherwise freeze at page-load
            // values even while the timestamp says "刚刚" (P0 fix #37)
            if (Array.isArray(data.metrics) && data.metrics.length) {
              const lv: Record<string, number | null> = {}
              const levels: Record<string, string> = {}
              for (const m of data.metrics) {
                lv[m.key] = m.max ?? m.mean ?? null
                levels[m.key] = m.level || 'info'
              }
              card.runtime.latest_values = lv
              card.runtime.latest_levels = levels
              // append to the sparkline series (dedup by window_end)
              const series = card.runtime.series || []
              const first = data.metrics[0]
              const pt = { window_end: data.window_end,
                value: first.max ?? first.mean ?? null,
                level: first.level || 'info' }
              const i = series.findIndex((p) => p.window_end === pt.window_end)
              if (i >= 0) series.splice(i, 1)
              series.push(pt)
              card.runtime.series = series.slice(-8)
            }
          }
        }
      }, (st: SSEStatus) => setStatus('telemetry', st))

      const closeAlerts = connectSSE('/stream/alerts', (kind, data) => {
        stamp()
        if (kind === 'alert' && data && data.asset_id) {
          // dedup on client too (SSE is one-way; a late replay could double)
          const exists = this.alerts.some(
            (a) => a.dedup_key === data.dedup_key && !a.acked && a.asset_id === data.asset_id,
          )
          if (!exists) {
            this.alerts.unshift(data)
            const card = this.assetById(data.asset_id)
            if (card) card.runtime.alerts = (card.runtime.alerts || 0) + 1
          }
        }
      }, (st: SSEStatus) => setStatus('alerts', st))

      this._closers = [closeTel, closeAlerts]
    },
    stopStreams() {
      for (const c of this._closers || []) {
        try { c() } catch { /* already closed */ }
      }
      this._closers = []
      if (this._clockTimer) {
        window.clearInterval(this._clockTimer)
        this._clockTimer = 0
      }
      this._streamStatus = {}
    },
    async loadHistory(assetId: string, limit = 40, includeMetrics = true) {
      const d = await api.get<SnapshotRow[]>(
        `/api/assets/${assetId}/snapshots?limit=${limit}&include_metrics=${includeMetrics ? 1 : 0}`)
      this.history[assetId] = d || []
      return this.history[assetId]
    },
    async acknowledge(asset_id: string, ts: number, note: string, operator: string) {
      // _system self-alerts live behind a dedicated ack route (no config asset)
      const url = asset_id === '_system'
        ? `/api/self/alerts/${ts}/ack`
        : `/api/assets/${asset_id}/alerts/${ts}/ack`
      await api.post(url, { ts, note, operator })
      const a = this.alerts.find((x) => x.asset_id === asset_id && x.ts === ts)
      if (a) {
        a.acked = true
        // epoch SECONDS to match the backend's persisted acked_at (alerts.py
        // writes time.time()); an ISO string here made the acked-sort compare
        // 1.7e3 against 1.7e9 (P1 fix)
        a.acked_at = Math.floor(Date.now() / 1000)
        if (note) a.ack_note = note
        if (operator) a.ack_by = operator
      }
    },
    /** mirror the backend's bulk-ack semantics locally: mark every unacked
     * row of the given assets (subject-filtered, backend-normalized) as
     * acked. Bulk acks used to be a bare api call — the server ledger was
     * rewritten but this store never updated, so the table kept showing
     * acknowledged rows until a full page refresh (severity chips and
     * per-asset badges too, they all read rt.alerts). */
    _mirrorBulkAck(assetIds: string[], subject: string | null, note: string, operator: string): number {
      const ids = new Set(assetIds)
      const now = Math.floor(Date.now() / 1000)
      let n = 0
      for (const a of this.alerts) {
        if (a.acked || !ids.has(a.asset_id)) continue
        // same subject vocabulary as the backend filter (alerts.py
        // acknowledge_many matches r['subject']); the alert row may carry
        // 'crit' where stateMeta uses 'critical' — normalize before comparing
        if (subject) {
          const s = a.subject || a.state || ''
          if ((s === 'crit' ? 'critical' : s) !== subject) continue
        }
        a.acked = true
        a.acked_at = now
        if (note) a.ack_note = note
        if (operator) a.ack_by = operator
        n += 1
      }
      // per-asset badge mirrors the getters' source (alertCountFor), so the
      // ledger rows update the same instant the table does
      for (const c of this.overviewCards) {
        if (ids.has(c.asset_id)) {
          c.runtime.alerts = this.alerts
            .filter((a) => !a.acked && a.asset_id === c.asset_id).length
        }
      }
      return n
    },
    /** bulk-ack selected assets (per-asset ack-all endpoint). Returns the
     * mirrored count — UI toasts can use it without a refetch. */
    async acknowledgeMany(assetIds: string[], subject: string | null, note: string, operator: string): Promise<number> {
      let total = 0
      for (const id of assetIds) {
        // _system bulk-acks through the dedicated self route (subject is
        // always 'self' server-side — agent incidents never mix into the
        // machine sweep)
        const r = id === '_system'
          ? await api.post<{ acked?: number }>('/api/self/alerts/ack-all', { note, operator })
          : await ackAllAsset(id, subject, note, operator)
        total += r?.acked ?? 0
      }
      this._mirrorBulkAck(assetIds, subject, note, operator)
      return total
    },
    /** fleet-wide bulk-ack (fleet ack-all endpoint). Mirrors locally like
     * acknowledgeMany — every consumer (Alerts page, drawer, future ones)
     * gets the same instant state sync the single-ack path always had. */
    async acknowledgeFleet(subject: string | null, note: string, operator: string): Promise<number> {
      const r = await ackAllFleet(note, subject, operator)
      const assetIds = this.overviewCards.map((c) => c.asset_id)
      this._mirrorBulkAck(assetIds, subject, note, operator)
      return r?.acked ?? 0
    },
    async sendFeedback(asset_id: string, note: string, operator = '') {
      await api.post(`/api/assets/${asset_id}/feedback`, { note, operator })
    },
    async runNow(asset_id: string) {
      const d = await api.post<any>(`/api/assets/${asset_id}/run-now`)
      return d || null
    },
    async triggerReport(asset_id: string) {
      const d = await api.post<any>(`/api/assets/${asset_id}/report`)
      return d || null
    },
    async triggerLearn(asset_id: string) {
      const d = await api.post<any>(`/api/assets/${asset_id}/learn`)
      return d || null
    },
  },
})
