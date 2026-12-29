<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ChevronDown } from '@lucide/vue'
import {
  createAssetConfiguration, deleteAssetConfiguration, deleteConnectorCredentials, downloadAssetBackup,
  fetchConfiguration, putConnectorCredentials, testConnector,
  updateAssetConfiguration,
  type AssetConfiguration, type AssetConfigurationInput, type ConfigurationView,
  type ConnectorTestResult,
} from '../api'
import { toast } from '../stores/toast'
import { useRuntime } from '../stores/runtime'
import { apiMsg } from '../i18n/apiMsg'
import ObsPanel from './ObsPanel.vue'
import SourceScan, { type ConfirmedMapping } from './SourceScan.vue'
import { createRequestSequence } from '../utils/requestSequence'
import { failedConnectorTest, normalizeConnectorTestResult } from './connectorTest'
import { isCollectOnly } from '../views/asset/thresholdField'
import { applyConfirmedMappingSnapshot } from './scanMapping'
import {
  connectionRevision, rotationCredentialId, scanPanelMounted, type ConnectorDraft, type ScanScope,
} from './connectorDraft'

const { t } = useI18n()
const rt = useRuntime()

interface MetricForm {
  key: string
  unit: string
  description: string
  norm_min: string
  norm_max: string
  warn_min: string
  warn_max: string
  crit_min: string
  crit_max: string
  persist: string
  min_samples: string
}

interface EditorForm {
  asset_id: string
  name: string
  kind: string
  description: string
  sample_freq_s: string
  window_s: string
  enabled: boolean
  connector: 'rest' | 'mqtt' | 'opcua' | 'modbus'
  url: string
  timeout_s: string
  modbus_unit_id: string
  modbus_register_map: string
  topic: string
  qos: string
  start_param: string
  end_param: string
  timestamp_field: string
  response_path: string
  field_map: string
  auth_header: 'authorization' | 'x-api-key'
  auth_value: string
  mqtt_username: string
  mqtt_password: string
  opcua_security_mode: 'none' | 'sign' | 'sign_and_encrypt'
  opcua_client_certificate: string
  opcua_client_private_key: string
  opcua_server_certificate: string
  opcua_private_key_password: string
  credential_id: string
}

const view = ref<ConfigurationView | null>(null)
const loading = ref(false)
const loadError = ref('')
// 403 http_pin_required_configuration is a designed lock (no PIN → no device
// configuration), not an empty workspace — render an explicit locked notice
// instead of the misleading "no assets" empty state.
const configLocked = ref(false)
const saving = ref(false)
const testing = ref(false)
const editorOpen = ref(false)
// exit phase: v-if would hard-cut the dialog; closing flips a data-state and
// the overlay/dialog fade+settle out before unmount (same as Pin/Ack dialogs)
const editorClosing = ref(false)
const deleteClosing = ref(false)
let editorCloseTimer = 0
let deleteCloseTimer = 0
const CM_EXIT_MS = 240 // --dur-2, keep in sync with cm-out/cm-ov-out
const editingId = ref('')
const formError = ref('')
const testResult = ref<ConnectorTestResult | null>(null)
const testResultPanel = ref<HTMLElement | null>(null)
const testSequence = createRequestSequence()
let activeTestSequence = 0
const preservedScenarioNotes = ref<string[]>([])
const preservedDowntimeWindows = ref<Array<Record<string, unknown>>>([])
const pendingCredentialId = ref('')
const sourceScan = ref<InstanceType<typeof SourceScan> | null>(null)
const sourceScanRevision = ref('')
const appliedScanSummary = ref('')
const appliedScanMetricKeys = ref<string[]>([])
const mappingNoticeState = ref({ text: '', revision: '' })
const preparingScan = ref(false)
const deleteTarget = ref<AssetConfiguration | null>(null)
const deleteStep = ref<'confirm' | 'backup' | 'deleting'>('confirm')
const backupRevision = ref('')
const backupSaved = ref(false)
const backupLoading = ref(false)
const editorDialog = ref<HTMLElement | null>(null)
const deleteDialog = ref<HTMLElement | null>(null)
let modalOpener: HTMLElement | null = null

const form = reactive<EditorForm>({
  asset_id: '', name: '', kind: 'machine', description: '',
  sample_freq_s: '1', window_s: '60', enabled: true,
  connector: 'rest', url: '', timeout_s: '10',
  modbus_unit_id: '1', modbus_register_map: '',
  topic: '', qos: '0',
  start_param: 'start', end_param: 'end', timestamp_field: 'ts',
  response_path: '', field_map: '', auth_header: 'authorization',
  auth_value: '', mqtt_username: '', mqtt_password: '',
  opcua_security_mode: 'none', opcua_client_certificate: '',
  opcua_client_private_key: '', opcua_server_certificate: '',
  opcua_private_key_password: '', credential_id: '',
})
const metrics = ref<MetricForm[]>([])

// ---- sampling-cadence coherence hint (编辑时即时预估，不阻断保存) ----
// 四个时间参数各管一层（poll=采集动作 / sample_freq=记账假设 / window=统计
// 口径 / monitor_interval=调度节奏），后端不做跨参数校验——coverage 是唯一的
// 事后显示器。这里把关键算术提前到编辑时，参数改一行立即重算。
// 注意 coverage 是按 sample_freq 记账的自洽指标：保存路径把 poll 钉死为
// freq（buildConfig），所以“保存后失配”不存在；能预估的是 ① 存档 pair
// 失配时“当前正在运行”的真实覆盖率（保存会修复它，须向用户点明），
// ② 窗口期望样本 < 3 时 trend 无法计算（保存后仍存在的硬约束）。
const editedPollInterval = ref<number | null>(null) // openEdit 回填的存档轮询
const editedSampleFreq = ref<number | null>(null)  // openEdit 回填的存档采样间隔

const cadenceHint = computed<{ text: string; tone: 'ok' | 'warn' | 'dim' } | null>(() => {
  const sampleFreq = Number(form.sample_freq_s)
  const window = Number(form.window_s)
  if (!Number.isFinite(sampleFreq) || sampleFreq <= 0
    || !Number.isFinite(window) || window < 1) return null
  const expected = Math.max(1, Math.round(window / sampleFreq))

  // ① 存档 pair 失配（手改过配置/API 写入的资产）：解释“当前运行”的真实
  // 节拍——设备每 freq 秒更新而采集每 poll 秒才读一次，实得 = 窗口/poll，
  // 覆盖率 = freq/poll。保存时 poll 被重置为 freq，此问题自动消失。
  const poll = editedPollInterval.value
  const freq = editedSampleFreq.value
  if (poll !== null && freq !== null && freq > 0 && poll > freq * 1.001) {
    const runCoverage = Math.min(1, freq / poll)
    const actual = Math.max(1, Math.round(window / poll))
    return {
      text: t('cm.hintMismatch', { poll, freq, actual, expected, coverage: Math.round(runCoverage * 100) }),
      tone: 'warn',
    }
  }

  // ② 窗口间隙：trend（最小二乘）需要 ≥ 3 样本
  if (expected < 3) {
    return {
      text: t('cm.hintFewSamples', { window, freq: sampleFreq, expected }),
      tone: 'warn',
    }
  }

  // ③ 保存后预估：opcua/modbus 保存路径 poll = freq；rest/mqtt
  // 节奏由服务端/设备侧决定，前端无从预估
  if (form.connector === 'opcua' || form.connector === 'modbus') {
    return { text: t('cm.hintOk', { expected }), tone: 'ok' }
  }
  return { text: t('cm.hintDim', { expected }), tone: 'dim' }
})

// ---- metrics editor: collapsible cards + paging (a scan can apply dozens) ----
const METRIC_PAGE_SIZE = 6
const expandedMetrics = ref<Set<number>>(new Set())
const metricPage = ref(0)

const metricPageCount = computed(() =>
  Math.max(1, Math.ceil(metrics.value.length / METRIC_PAGE_SIZE)))
const metricPageRows = computed(() =>
  metrics.value.slice(metricPage.value * METRIC_PAGE_SIZE,
    (metricPage.value + 1) * METRIC_PAGE_SIZE))
/** first metric index on the current page (stable row identity across pages) */
const metricPageBase = computed(() => metricPage.value * METRIC_PAGE_SIZE)

function toggleMetric(index: number): void {
  const next = new Set(expandedMetrics.value)
  if (next.has(index)) next.delete(index)
  else next.add(index)
  expandedMetrics.value = next
}

function removeMetric(index: number): void {
  metrics.value.splice(index, 1)
  expandedMetrics.value = new Set(
    [...expandedMetrics.value].filter((i) => i !== index))
  if (metricPage.value >= metricPageCount.value) {
    metricPage.value = metricPageCount.value - 1
  }
}

function addMetric(): void {
  metrics.value.push(blankMetric())
  metricPage.value = Math.floor((metrics.value.length - 1) / METRIC_PAGE_SIZE)
  expandedMetrics.value = new Set([...expandedMetrics.value, metrics.value.length - 1])
}

watch(() => metrics.value.length, () => {
  if (metricPage.value >= metricPageCount.value) {
    metricPage.value = metricPageCount.value - 1
  }
})

const assets = computed(() => view.value?.assets || [])
const credentialStoreReady = computed(() => view.value?.credential_store_available ?? false)
const testedRevision = ref('')
const testPassed = computed(() => testResult.value?.ok === true
  && testedRevision.value === currentRevision.value)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  configLocked.value = false
  try {
    view.value = await fetchConfiguration()
  } catch (error) {
    if ((error as { code?: string })?.code === 'http_pin_required_configuration') {
      configLocked.value = true
    } else {
      loadError.value = apiMsg(error)
    }
  } finally {
    loading.value = false
  }
}

function blankMetric(): MetricForm {
  return {
    key: '', unit: '', description: '', norm_min: '', norm_max: '',
    warn_min: '', warn_max: '', crit_min: '', crit_max: '',
    persist: '1', min_samples: '0',
  }
}

function rememberModalOpener(): void {
  modalOpener = document.activeElement instanceof HTMLElement ? document.activeElement : null
}

function focusDialog(getDialog: () => HTMLElement | null): void {
  void nextTick(() => {
    const dialog = getDialog()
    const target = dialog?.querySelector<HTMLElement>(
      'input:not(:disabled), select:not(:disabled), textarea:not(:disabled), button:not(:disabled)',
    )
    target?.focus()
  })
}

function restoreModalFocus(): void {
  const opener = modalOpener
  modalOpener = null
  void nextTick(() => {
    const target = opener?.isConnected
      ? opener
      : document.querySelector<HTMLElement>('.cm-toolbar .cm-primary')
    target?.focus()
  })
}

function trapDialogFocus(event: KeyboardEvent, dialog: HTMLElement | null, dismiss: () => void): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    dismiss()
    return
  }
  if (event.key !== 'Tab' || !dialog) return
  const focusable = [...dialog.querySelectorAll<HTMLElement>(
    'a[href], button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])',
  )]
  if (!focusable.length) {
    event.preventDefault()
    dialog.focus()
    return
  }
  const first = focusable[0]
  const last = focusable[focusable.length - 1]
  if (!dialog.contains(document.activeElement)) {
    event.preventDefault()
    const target = event.shiftKey ? last : first
    target.focus()
  } else if (event.shiftKey && document.activeElement === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first.focus()
  }
}

function onEditorKeydown(event: KeyboardEvent): void {
  trapDialogFocus(event, editorDialog.value, () => { void discardEditor() })
}

/** Play the exit animation, then unmount. Rapid clicks during the phase are
 *  no-ops; reduced-motion (or a stale timer) unmounts immediately. */
function closeEditorNow(): void {
  if (!editorOpen.value || editorClosing.value) return
  testSequence.next()
  activeTestSequence = 0
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    editorOpen.value = false
    return
  }
  editorClosing.value = true
  window.clearTimeout(editorCloseTimer)
  editorCloseTimer = window.setTimeout(() => {
    editorClosing.value = false
    editorOpen.value = false
  }, CM_EXIT_MS)
}

function openEditor(): void {
  window.clearTimeout(editorCloseTimer)
  editorClosing.value = false
  editorOpen.value = true
}

function closeDeleteNow(): void {
  if (!deleteTarget.value || deleteClosing.value) return
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    deleteTarget.value = null
    return
  }
  deleteClosing.value = true
  window.clearTimeout(deleteCloseTimer)
  deleteCloseTimer = window.setTimeout(() => {
    deleteClosing.value = false
    deleteTarget.value = null
  }, CM_EXIT_MS)
}

onBeforeUnmount(() => {
  if (pendingCredentialId.value) {
    void deleteUnusedCredential(pendingCredentialId.value).catch(() => {
      toast(t('cm.credCleanupFailedPlain'), 'warn')
    })
  }
  testSequence.next()
  activeTestSequence = 0
  window.clearTimeout(editorCloseTimer)
  window.clearTimeout(deleteCloseTimer)
})

function onDeleteKeydown(event: KeyboardEvent): void {
  trapDialogFocus(event, deleteDialog.value, closeDelete)
}

function numericOrNull(value: string | number): number | null {
  // <input type=number> + v-model: Vue's looseToNumber silently turns the
  // declared-string field into a number — .trim() on it threw and locked the
  // save gate (live-journey regression). Coerce defensively.
  const text = String(value ?? '').trim()
  if (!text) return null
  const number = Number(text)
  if (!Number.isFinite(number)) throw new Error(t('cm.errNumber', { text }))
  return number
}

function numberField(value: unknown): string {
  return typeof value === 'number' && Number.isFinite(value) ? String(value) : ''
}

/** Backend contract mirrored from router_configuration._ASSET_ID:
 *  ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$ — letters/digits/underscore/hyphen,
 *  must start with a letter or digit, max 64 chars. */
const ASSET_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/

/** Derive a legal asset_id from free text (device name / first metric key).
 *  Non-ASCII and illegal chars are dropped; a leading non-alphanumeric is
 *  stripped so the result always starts with a letter or digit. */
function sanitizeAssetId(candidate: string): string {
  const cleaned = candidate.trim()
    .replace(/[^A-Za-z0-9_-]/g, '')
    .replace(/^[^A-Za-z0-9]+/, '')
    .slice(0, 64)
  return cleaned
}

/** The "自动填充" fallback: when Application is applied and the operator
 *  hasn't given an Asset ID yet, seed one so the save never trips the
 *  backend's cfg_asset_id_invalid on an empty field. Preference order:
 *  a user-typed name → the first node map metric key → a fixed default. */
function seedAssetIdIfEmpty(): void {
  if (form.asset_id.trim()) return
  const fromName = sanitizeAssetId(form.name)
  if (fromName) { form.asset_id = fromName; return }
  const fromMetric = sanitizeAssetId(metrics.value[0]?.key || '')
  form.asset_id = fromMetric || 'line1'
}

/** A metric with all four alarm-band fields empty is collect-only: the system
 *  stores snapshots and trends for it but derives no warn/critical verdicts.
 *  Surfacing this in the editor keeps "no thresholds" visually distinct from
 *  "verified normal" (the collect-only badge). */
function metricIsCollectOnly(metric: MetricForm): boolean {
  return isCollectOnly(metric)
}

function resetForm(): void {
  testSequence.next()
  activeTestSequence = 0
  testing.value = false
  Object.assign(form, {
    asset_id: '', name: '', kind: 'machine', description: '',
    sample_freq_s: '1', window_s: '60', enabled: true,
    connector: 'rest', url: '', timeout_s: '10',
    modbus_unit_id: '1', modbus_register_map: '',
    topic: '', qos: '0',
    start_param: 'start', end_param: 'end', timestamp_field: 'ts',
    response_path: '', field_map: '', auth_header: 'authorization',
    auth_value: '', mqtt_username: '', mqtt_password: '',
    opcua_security_mode: 'none', opcua_client_certificate: '',
    opcua_client_private_key: '', opcua_server_certificate: '',
    opcua_private_key_password: '', credential_id: '',
  })
  metrics.value = [blankMetric()]
  expandedMetrics.value = new Set()
  metricPage.value = 0
  formError.value = ''
  testResult.value = null
  testedRevision.value = ''
  preservedScenarioNotes.value = []
  preservedDowntimeWindows.value = []
  pendingCredentialId.value = ''
  sourceScanRevision.value = ''
  appliedScanSummary.value = ''
  appliedScanMetricKeys.value = []
  mappingNoticeState.value = { text: '', revision: '' }
  scanScope.value = { observe_s: 10,
    modbus_ranges: [{ area: 'holding_registers', start: 0, count: 125 }] }
}

function openCreate(): void {
  rememberModalOpener()
  editingId.value = ''
  resetForm()
  editedPollInterval.value = null
  editedSampleFreq.value = null
  openEditor()
  focusDialog(() => editorDialog.value)
}

function openEdit(asset: AssetConfiguration): void {
  rememberModalOpener()
  editingId.value = asset.asset_id
  resetForm()
  // These configured fields have no dedicated editor yet. Preserve them
  // verbatim instead of letting AssetInput defaults erase them on a full PUT.
  preservedScenarioNotes.value = [...(asset.scenario_notes || [])]
  preservedDowntimeWindows.value = (asset.downtime_windows || []).map((w) => ({ ...w }))
  Object.assign(form, {
    asset_id: asset.asset_id,
    name: asset.name,
    kind: asset.kind || 'machine',
    description: asset.description || '',
    sample_freq_s: numberField(asset.sample_freq_s),
    window_s: numberField(asset.window_s),
    enabled: asset.enabled,
    connector: asset.source?.kind || 'rest',
    url: asset.source?.url || '',
    topic: asset.source?.topic || '',
    qos: String(asset.source?.params?.qos ?? 0),
    opcua_security_mode: String(asset.source?.params?.security_mode || 'none') as EditorForm['opcua_security_mode'],
    opcua_client_certificate: String(asset.source?.params?.client_certificate || ''),
    opcua_client_private_key: String(asset.source?.params?.client_private_key || ''),
    opcua_server_certificate: String(asset.source?.params?.server_certificate || ''),
    timeout_s: numberField(asset.source?.params?.timeout_s) || '10',
    modbus_unit_id: String(asset.source?.params?.unit_id ?? 1),
    modbus_register_map: Object.entries(
      (asset.source?.params?.register_map || {}) as Record<string, Record<string, unknown>>,
    ).map(([metric, register]) => `${metric}=${[
      register.area,
      register.address,
      register.type,
      register.scale ?? 1,
      register.offset ?? 0,
      register.word_order ?? 'big',
    ].map(String).join(',')}`).join('\n'),
    start_param: String(asset.source?.params?.start_param || 'start'),
    end_param: String(asset.source?.params?.end_param || 'end'),
    timestamp_field: String(asset.source?.params?.timestamp_field || 'ts'),
    response_path: String(asset.source?.params?.response_path || ''),
    field_map: Object.entries((asset.source?.params?.[
      asset.source?.kind === 'opcua' ? 'node_map' : 'field_map'
    ] || {}) as Record<string, string>)
      .map(([target, source]) => `${target}=${source}`).join('\n'),
      credential_id: asset.source?.credential_id || '',
  })
  // 回填存档轮询/采样 pair（仅信息展示：失配时提示条会指出当前运行
  // 覆盖率及保存时的重置行为）
  editedPollInterval.value = asset.source?.poll_interval_s ?? null
  editedSampleFreq.value = asset.sample_freq_s ?? null
  metrics.value = asset.metrics.map((metric) => ({
    key: String(metric.key || ''),
    unit: String(metric.unit || ''),
    description: String(metric.description || ''),
    norm_min: numberField(metric.norm_min),
    norm_max: numberField(metric.norm_max),
    warn_min: numberField(metric.warn_min),
    warn_max: numberField(metric.warn_max),
    crit_min: numberField(metric.crit_min),
    crit_max: numberField(metric.crit_max),
    persist: numberField(metric.persist) || '1',
    min_samples: numberField(metric.min_samples) || '0',
  }))
  openEditor()
  focusDialog(() => editorDialog.value)
}

function parseFieldMap(): Record<string, string> {
  const result: Record<string, string> = {}
  for (const line of form.field_map.split('\n')) {
    const text = line.trim()
    if (!text) continue
    const index = text.indexOf('=')
    if (index < 1 || index === text.length - 1) throw new Error(t('cm.errFieldMapFormat'))
    const target = text.slice(0, index).trim()
    const source = text.slice(index + 1).trim()
    if (result[target]) throw new Error(t('cm.errFieldMapDup', { key: target }))
    result[target] = source
  }
  return result
}

function parseModbusRegisterMap(): Record<string, Record<string, unknown>> {
  const result: Record<string, Record<string, unknown>> = {}
  for (const line of form.modbus_register_map.split('\n')) {
    const text = line.trim()
    if (!text) continue
    const index = text.indexOf('=')
    if (index < 1 || index === text.length - 1) {
      throw new Error(t('cm.errModbusFormat'))
    }
    const metric = text.slice(0, index).trim()
    const fields = text.slice(index + 1).split(',').map((field) => field.trim())
    if (result[metric]) throw new Error(t('cm.errModbusDup', { key: metric }))
    if (!metric || fields.length < 3 || fields.length > 6 || fields.slice(0, 3).some((field) => !field)) {
      throw new Error(t('cm.errModbusFormat'))
    }
    const address = Number(fields[1])
    const scale = fields[3] ? Number(fields[3]) : 1
    const offset = fields[4] ? Number(fields[4]) : 0
    if (!Number.isInteger(address) || address < 0 || address > 65535) {
      throw new Error(t('cm.errModbusAddress', { key: metric }))
    }
    if (!Number.isFinite(scale) || !Number.isFinite(offset)) {
      throw new Error(t('cm.errModbusScale', { key: metric }))
    }
    result[metric] = {
      area: fields[0],
      address,
      type: fields[2],
      scale,
      offset,
      word_order: fields[5] || 'big',
    }
  }
  return result
}

function buildConfig(probe = false): AssetConfigurationInput {
  const sampleFreq = Number(form.sample_freq_s)
  const window = Number(form.window_s)
  if (!Number.isFinite(sampleFreq) || sampleFreq <= 0) throw new Error(t('cm.errSampleFreq'))
  if (!Number.isInteger(window) || window < 1) throw new Error(t('cm.errWindow'))
  const assetId = form.asset_id.trim()
  if (!assetId) throw new Error(t('cm.errAssetIdRequired'))
  if (!ASSET_ID_RE.test(assetId)) throw new Error(t('cm.errAssetIdFormat'))
  if (!metrics.value.length || metrics.value.some((metric) => !metric.key.trim())) {
    throw new Error(t('cm.errMetrics'))
  }
  // the test endpoint runs the same backend validator as save; an empty name
  // would surface as a raw English server error there, so seed a placeholder
  // for the probe only (save still requires the real name below)
  const name = form.name.trim() || (probe ? form.asset_id.trim() : '')
  if (!probe && !name) throw new Error(t('cm.errNameRequired'))
  const params: Record<string, unknown> = {}
  if (
    form.connector === 'rest' || form.connector === 'mqtt'
    || form.connector === 'opcua' || form.connector === 'modbus'
  ) {
    const timeout = Number(form.timeout_s)
    if (!Number.isFinite(timeout) || timeout < 1 || timeout > 30) {
      throw new Error(t('cm.errTimeout'))
    }
    params.timeout_s = timeout
    if (form.connector === 'rest') {
      params.start_param = form.start_param.trim()
      params.end_param = form.end_param.trim()
    } else if (form.connector === 'mqtt') {
      const qos = integerField(form.qos, 'QoS', 0)
      if (qos > 2) throw new Error(t('cm.errQos'))
      params.qos = qos
    } else if (form.connector === 'opcua') {
      params.security_mode = form.opcua_security_mode
      params.node_map = parseFieldMap()
      // mirror of the backend `set(node_map) != keys` contract, but with an
      // actionable diff instead of a generic rejection
      const nodeMap = params.node_map as Record<string, string>
      const metricKeys = new Set(metrics.value.map((m) => m.key.trim()).filter(Boolean))
      const missing = [...metricKeys].filter((k) => !nodeMap[k])
      const extra = Object.keys(nodeMap).filter((k) => !metricKeys.has(k))
      if (missing.length) {
        throw new Error(t('cm.errNodeMissing', { keys: missing.join(t('common.listSep')) }))
      }
      if (extra.length) {
        throw new Error(t('cm.errNodeExtra', { keys: extra.join(t('common.listSep')) }))
      }
      if (form.opcua_security_mode !== 'none') {
        params.client_certificate = form.opcua_client_certificate.trim()
        params.client_private_key = form.opcua_client_private_key.trim()
        params.server_certificate = form.opcua_server_certificate.trim()
      }
    } else {
      const unitId = integerField(form.modbus_unit_id, 'Unit ID', 0)
      if (unitId > 255) throw new Error(t('cm.errUnitId'))
      params.unit_id = unitId
      params.register_map = parseModbusRegisterMap()
    }
    if (form.connector === 'rest' || form.connector === 'mqtt') {
      params.timestamp_field = form.timestamp_field.trim()
      params.response_path = form.response_path.trim()
      params.field_map = parseFieldMap()
    }
  }
  return {
    asset_id: form.asset_id.trim(),
    name: form.name.trim() || (probe ? form.asset_id.trim() : ''),
    kind: form.kind.trim() || 'machine',
    description: form.description.trim(),
    sample_freq_s: sampleFreq,
    window_s: window,
    enabled: form.enabled,
    scenario_notes: [...preservedScenarioNotes.value],
    downtime_windows: preservedDowntimeWindows.value.map((w) => ({ ...w })),
    metrics: metrics.value.map((metric) => ({
      key: metric.key.trim(),
      unit: metric.unit.trim(),
      description: metric.description.trim(),
      norm_min: numericOrNull(metric.norm_min),
      norm_max: numericOrNull(metric.norm_max),
      warn_min: numericOrNull(metric.warn_min),
      warn_max: numericOrNull(metric.warn_max),
      crit_min: numericOrNull(metric.crit_min),
      crit_max: numericOrNull(metric.crit_max),
      persist: integerField(metric.persist, t('cm.persist'), 1),
      min_samples: integerField(metric.min_samples, t('cm.minSamples'), 0),
    })),
    source: {
      kind: form.connector,
      url: form.connector === 'rest' || form.connector === 'mqtt'
        || form.connector === 'opcua' || form.connector === 'modbus'
        ? form.url.trim() : '',
      topic: form.connector === 'mqtt' ? form.topic.trim() : '',
      poll_interval_s: form.connector === 'opcua' || form.connector === 'modbus' ? sampleFreq : 1,
      credential_id: form.connector === 'rest' || form.connector === 'mqtt' || form.connector === 'opcua'
        ? form.credential_id : '',
      params,
    },
  }
}

function integerField(value: string | number, label: string, minimum: number): number {
  const parsed = Number(value)
  if (!Number.isInteger(parsed) || parsed < minimum) {
    throw new Error(t('cm.errIntMin', { field: label, min: minimum }))
  }
  return parsed
}

const scanScope = ref<ScanScope>({
  observe_s: 10,
  modbus_ranges: [{ area: 'holding_registers', start: 0, count: 125 }],
})
const currentConnection = computed(() => connectionDraft())
const currentRevision = computed(() => connectionRevision(currentConnection.value, scanScope.value))
const mappingFeedbackRevision = computed(() => JSON.stringify([currentRevision.value, metrics.value]))
// An applied-mapping result describes one exact draft, not later manual edits.
const mappingNotice = computed(() => mappingNoticeState.value.revision === mappingFeedbackRevision.value
  ? mappingNoticeState.value.text : '')
watch(() => [
  currentRevision.value, form.sample_freq_s, form.window_s,
  metrics.value.map((metric) => [
    metric.key, metric.persist, metric.min_samples,
  ]),
], () => {
  testResult.value = null
  testSequence.next()
  if (activeTestSequence) {
    activeTestSequence = 0
    testing.value = false
  }
}, { deep: true })
watch(currentRevision, () => {
  if (sourceScanRevision.value && sourceScanRevision.value !== currentRevision.value) {
    appliedScanSummary.value = ''
  }
})
watch(() => form.connector, () => {
  appliedScanSummary.value = ''
  appliedScanMetricKeys.value = []
})
watch(() => form.connector, (connector, previous) => {
  if (connector === previous) return
  sourceScanRevision.value = ''
  form.auth_value = ''
  form.mqtt_username = ''
  form.mqtt_password = ''
  form.opcua_private_key_password = ''
  if ((connector === 'rest') !== (previous === 'rest')
      || (connector === 'mqtt') !== (previous === 'mqtt')
      || (connector === 'opcua') !== (previous === 'opcua')) {
    form.credential_id = ''
  }
  if (pendingCredentialId.value) {
    const pending = pendingCredentialId.value
    deleteUnusedCredential(pending).then(() => {
      if (pendingCredentialId.value === pending) pendingCredentialId.value = ''
    }).catch((error: unknown) => {
      toast(error instanceof Error ? t('cm.credCleanupFailed', { msg: apiMsg(error) }) : t('cm.credCleanupFailedPlain'), 'warn')
    })
  }
})

async function buildRequestConfig(probe = false): Promise<AssetConfigurationInput> {
  const config = buildConfig(probe)
  await saveNewCredential()
  config.source.credential_id = form.connector === 'rest'
    || form.connector === 'mqtt' || form.connector === 'opcua'
    ? form.credential_id : ''
  return config
}

function draftFieldMap(): Record<string, string> {
  // Incomplete manual mappings are drafts, not render-time errors. Full asset
  // validation still belongs to test/save; discovery always sends a probe map.
  const result: Record<string, string> = {}
  for (const line of form.field_map.split('\n')) {
    const text = line.trim()
    const index = text.indexOf('=')
    if (index > 0 && index < text.length - 1) {
      result[text.slice(0, index).trim()] = text.slice(index + 1).trim()
    }
  }
  return result
}

function connectionDraft(): ConnectorDraft {
  // This builder owns connection/mapping state, not asset identity or thresholds.
  const params: Record<string, unknown> = { timeout_s: Number(form.timeout_s) || 10 }
  if (form.connector === 'rest') {
    Object.assign(params, {
      start_param: form.start_param, end_param: form.end_param,
      timestamp_field: form.timestamp_field, response_path: form.response_path,
      field_map: draftFieldMap(),
    })
  } else if (form.connector === 'mqtt') {
    Object.assign(params, {
      qos: Number(form.qos), timestamp_field: form.timestamp_field,
      response_path: form.response_path, field_map: draftFieldMap(),
    })
  } else if (form.connector === 'opcua') {
    Object.assign(params, { node_map: draftFieldMap(), security_mode: form.opcua_security_mode })
    if (form.opcua_security_mode !== 'none') Object.assign(params, {
      client_certificate: form.opcua_client_certificate,
      client_private_key: form.opcua_client_private_key,
      server_certificate: form.opcua_server_certificate,
    })
  } else {
    // Modbus scan validates ranges separately; a half-written manual register
    // line must not make the connection computed property throw.
    Object.assign(params, { unit_id: Number(form.modbus_unit_id), register_map: form.modbus_register_map })
  }
  return { kind: form.connector, url: form.url, topic: form.topic,
    credential_id: form.credential_id, params }
}

async function prepareScan(): Promise<boolean> {
  if (preparingScan.value) return false
  preparingScan.value = true
  formError.value = ''
  try {
    await saveNewCredential()
    await nextTick()
    sourceScanRevision.value = currentRevision.value
    await nextTick()
    sourceScan.value?.resetScan()
    return true
  } catch (error) {
    formError.value = error instanceof Error ? error.message : t('cm.saveFailed')
    return false
  } finally {
    preparingScan.value = false
  }
}

async function discover(): Promise<void> {
  if (await prepareScan()) await sourceScan.value?.startScan()
}

async function saveNewCredential(): Promise<void> {
  if (form.connector !== 'rest' && form.connector !== 'mqtt' && form.connector !== 'opcua') {
    if (pendingCredentialId.value) {
      await deleteUnusedCredential(pendingCredentialId.value)
      pendingCredentialId.value = ''
    }
    form.auth_value = ''
    form.mqtt_username = ''
    form.mqtt_password = ''
    form.opcua_private_key_password = ''
    return
  }
  let credentialPayload:
    | { headers: Record<string, string> }
    | { username: string; password: string; private_key_password?: string }
    | { private_key_password: string }
    | null = null
  if (form.connector === 'rest' && form.auth_value.trim()) {
    credentialPayload = { headers: { [form.auth_header]: form.auth_value } }
  }
  if (form.connector === 'mqtt') {
    const username = form.mqtt_username.trim()
    const password = form.mqtt_password
    if (Boolean(username) !== Boolean(password)) {
      throw new Error(t('cm.errMqttPair'))
    }
    if (username && password) credentialPayload = { username, password }
  }
  if (form.connector === 'opcua') {
    const username = form.mqtt_username.trim()
    const password = form.mqtt_password
    const privateKeyPassword = form.opcua_private_key_password
    if (form.credential_id && (username || password || privateKeyPassword)) {
      throw new Error(t('cm.errCredRemoveFirst'))
    }
    if (Boolean(username) !== Boolean(password)) {
      throw new Error(t('cm.errOpcuaPair'))
    }
    if (username && password) {
      credentialPayload = privateKeyPassword
        ? { username, password, private_key_password: privateKeyPassword }
        : { username, password }
    } else if (privateKeyPassword) {
      credentialPayload = { private_key_password: privateKeyPassword }
    }
  }
  if (!credentialPayload) return
  if (!credentialStoreReady.value) {
    throw new Error(t('cm.errVaultMissing'))
  }
  // A credential loaded from a saved asset is never a session-owned temporary,
  // even before this editor saves anything. Rotation must create a fresh ID;
  // successful asset save retires the old reference.
  const credentialId = rotationCredentialId(
    form.credential_id, pendingCredentialId.value,
    () => `ea-${crypto.randomUUID().replace(/-/g, '')}`,
  )
  await putConnectorCredentials(credentialId, credentialPayload)
  pendingCredentialId.value = credentialId
  form.credential_id = credentialId
  form.auth_value = ''
  form.mqtt_username = ''
  form.mqtt_password = ''
  form.opcua_private_key_password = ''
}

async function revealTestResult(): Promise<void> {
  await nextTick()
  const panel = testResultPanel.value
  if (!panel) return
  panel.scrollTop = 0
  panel.scrollIntoView({ block: 'nearest' })
  panel.focus({ preventScroll: true })
}

async function runTest(): Promise<void> {
  if (testing.value || saving.value) return
  formError.value = ''
  testResult.value = null
  testing.value = true
  let requestSequence = 0
  try {
    // probe=true: the connector test only needs a reachable source — the
    // backend re-runs the full asset validator, so an empty display name
    // would otherwise fail the probe with "Asset name is required" before
    // the connection is even attempted. The asset ID stands in for it.
    const config = await buildRequestConfig(true)
    // Saving a new credential intentionally clears its plaintext fields. Let
    // that watcher flush before capturing the revision this probe belongs to.
    await nextTick()
    const requestRevision = currentRevision.value
    requestSequence = testSequence.next()
    activeTestSequence = requestSequence
    const result = await testConnector(config)
    if (activeTestSequence !== requestSequence || !testSequence.isCurrent(requestSequence)) return
    testResult.value = normalizeConnectorTestResult(result)
    testedRevision.value = requestRevision
    await revealTestResult()
    // The focused inline panel carries the complete test result; a toast here
    // would repeat the message and cover the mobile dialog's actions.
  } catch (error) {
    if (requestSequence
      && (activeTestSequence !== requestSequence || !testSequence.isCurrent(requestSequence))) return
    const message = error instanceof Error ? apiMsg(error) : t('cm.testFailedPlain')
    testResult.value = failedConnectorTest(message || t('cm.testFailedPlain'))
    await revealTestResult()
  } finally {
    if (!requestSequence || activeTestSequence === requestSequence) {
      activeTestSequence = 0
      testing.value = false
    }
  }
}

async function save(): Promise<void> {
  formError.value = ''
  saving.value = true
  try {
    const config = await buildRequestConfig()
    if (config.enabled && !testPassed.value) {
      throw new Error(t('cm.enableNeedsTest'))
    }
    const result = editingId.value
      ? await updateAssetConfiguration(editingId.value, config)
      : await createAssetConfiguration(config)
    // The asset now owns this reference. It must survive editor close/unmount.
    pendingCredentialId.value = ''
    closeEditorNow()
    restoreModalFocus()
    if (result.warnings.length) toast(result.warnings.join('；'), 'warn')
    else toast(editingId.value ? t('cm.savedUpdate') : t('cm.savedCreate'))
    await load()
    // Overview cards come from the runtime store, not this page's load() —
    // without a resync the fleet view kept the stale asset list for ~a minute
    // (live-journey finding). Fire-and-forget: the next SSE resync retries.
    void rt.loadOverview(true).catch(() => {})
    void rt.loadAlerts().catch(() => {})
  } catch (error) {
    formError.value = error instanceof Error ? error.message : t('cm.saveFailed')
  } finally {
    saving.value = false
  }
}

/** The latest scan application is a replaceable snapshot. Reapplying removes
 *  its obsolete rows and mapping lines, but never discards operator-added
 *  metrics or advanced mappings outside that snapshot. A reconfirmed key keeps
 *  its thresholds; a newly discovered key always remains collect-only. */
function applyScanMappings(mappings: ConfirmedMapping[]): void {
  const mappingText = form.connector === 'modbus' ? form.modbus_register_map : form.field_map
  const snapshot = applyConfirmedMappingSnapshot(
    form.connector, metrics.value, mappingText, mappings, appliedScanMetricKeys.value, blankMetric)
  metrics.value = snapshot.metrics
  appliedScanMetricKeys.value = snapshot.appliedMetricKeys
  expandedMetrics.value = new Set()
  if (form.connector === 'modbus') form.modbus_register_map = snapshot.mappingText
  else form.field_map = snapshot.mappingText
  if (form.connector === 'rest' || form.connector === 'mqtt') {
    form.response_path = mappings[0].response_path || ''
    form.timestamp_field = mappings[0].timestamp_field || form.timestamp_field
    if (form.connector === 'mqtt' && mappings[0].topic) form.topic = mappings[0].topic
  }
  appliedScanSummary.value = form.connector === 'rest' || form.connector === 'mqtt'
    ? `response_path=${form.response_path || '(root)'} · timestamp_field=${form.timestamp_field}`
    : form.connector === 'modbus' ? `${mappings.length} explicitly confirmed register mappings` : ''
  sourceScan.value?.resetScan()
  // 自动填充兜底：扫描/推荐把 node_map 与指标写进来了，但 Asset ID 从不会
  // 被自动填写——留空保存会撞 cfg_asset_id_invalid。这里补一个合法 ID。
  seedAssetIdIfEmpty()
  mappingNoticeState.value = {
    text: t('cm.appliedMappings', { n: mappings.length }),
    revision: mappingFeedbackRevision.value,
  }
}

async function discardEditor(): Promise<void> {
  if (saving.value || testing.value) return
  if (pendingCredentialId.value) {
    try {
      await deleteUnusedCredential(pendingCredentialId.value)
      pendingCredentialId.value = ''
    } catch (error) {
      toast(error instanceof Error ? t('cm.credCleanupFailed', { msg: apiMsg(error) }) : t('cm.credCleanupFailedPlain'), 'warn')
    }
  }
  closeEditorNow()
  restoreModalFocus()
}

async function deleteUnusedCredential(id: string): Promise<void> {
  await deleteConnectorCredentials(id)
}

async function clearCredential(): Promise<void> {
  formError.value = ''
  if (pendingCredentialId.value) {
    try {
      await deleteUnusedCredential(pendingCredentialId.value)
    } catch (error) {
      formError.value = error instanceof Error ? error.message : t('cm.credCleanupFailedPlain')
      return
    }
    pendingCredentialId.value = ''
  }
  form.credential_id = ''
  form.auth_value = ''
  form.mqtt_username = ''
  form.mqtt_password = ''
  form.opcua_private_key_password = ''
}

function confirmDelete(asset: AssetConfiguration): void {
  rememberModalOpener()
  window.clearTimeout(deleteCloseTimer)
  deleteClosing.value = false
  formError.value = ''
  deleteTarget.value = asset
  deleteStep.value = 'confirm'
  backupRevision.value = ''
  backupSaved.value = false
  backupLoading.value = false
  focusDialog(() => deleteDialog.value)
}

function closeDelete(): void {
  if (backupLoading.value || deleteStep.value === 'deleting') return
  closeDeleteNow()
  restoreModalFocus()
}

async function createBackup(): Promise<void> {
  if (!deleteTarget.value) return
  formError.value = ''
  deleteStep.value = 'backup'
  backupSaved.value = false
  backupLoading.value = true
  try {
    const backup = await downloadAssetBackup(deleteTarget.value.asset_id)
    backupRevision.value = backup.config_revision
  } catch (error) {
    deleteStep.value = 'confirm'
    formError.value = error instanceof Error ? error.message : t('cm.backupFailed')
  } finally {
    backupLoading.value = false
  }
}

async function deleteAsset(): Promise<void> {
  if (!deleteTarget.value || !backupRevision.value || !backupSaved.value) return
  deleteStep.value = 'deleting'
  try {
    const result = await deleteAssetConfiguration(deleteTarget.value.asset_id, backupRevision.value)
    if (result.warnings.length) toast(result.warnings.join('；'), 'warn')
    else toast(t('cm.deleted'))
    closeDeleteNow()
    restoreModalFocus()
    await load()
    void rt.loadOverview(true).catch(() => {})
    void rt.loadAlerts().catch(() => {})
  } catch (error) {
    deleteStep.value = 'confirm'
    backupRevision.value = ''
    backupSaved.value = false
    formError.value = error instanceof Error ? error.message : t('cm.deleteFailed')
  }
}

onMounted(load)
// mid-session re-PIN: retry a read that failed on the expired token (incl. the
// designed config lock — a fresh token may unlock it)
watch(() => rt.authEpoch, () => { if (loadError.value || configLocked.value) load() })
</script>

<template>
  <ObsPanel :title="$t('settings.cmTitle')" :meta="configLocked ? '' : $t('settings.cmCount', { n: assets.length })">
    <div class="cm-toolbar">
      <p class="cm-note">{{ $t('settings.cmNote') }}</p>
      <button type="button" class="cm-primary" :disabled="loading || !!loadError || configLocked" @click="openCreate">
        {{ $t('settings.cmAdd') }}
      </button>
    </div>
    <p v-if="!credentialStoreReady && !loadError && !configLocked" class="cm-warning">
      {{ $t('settings.cmVaultMissing') }}
    </p>
    <p v-if="loadError" class="cm-error">{{ loadError }}</p>
    <div v-if="configLocked" class="cm-empty" role="status">{{ $t('settings.cmLocked') }}</div>
    <div v-else-if="loading" class="cm-empty">{{ $t('settings.cmLoading') }}</div>
    <div v-else-if="assets.length" class="cm-list">
      <article v-for="asset in assets" :key="asset.asset_id" class="cm-row">
        <div class="cm-identity">
          <strong>{{ asset.name }}</strong>
          <span class="cm-mono">{{ asset.asset_id }}</span>
          <span class="cm-detail">{{ asset.kind }} · {{ $t('cm.metricCount', { n: asset.metrics.length }) }}</span>
        </div>
        <div class="cm-state">
          <span :class="['cm-badge', asset.enabled ? 'is-on' : 'is-off']">
            {{ asset.enabled ? $t('cm.assetEnabled') : $t('cm.assetDisabled') }}
          </span>
          <span class="cm-detail">{{ asset.source?.kind?.toUpperCase() || $t('cm.noSource') }}</span>
          <span v-if="asset.credential_configured" class="cm-detail">{{ $t('cm.credStored') }}</span>
        </div>
        <div class="cm-actions">
          <button type="button" @click="openEdit(asset)">{{ $t('common.edit') }}</button>
          <button type="button" class="is-danger" @click="confirmDelete(asset)">{{ $t('common.delete') }}</button>
        </div>
      </article>
    </div>
    <div v-else class="cm-empty">{{ $t('settings.cmEmpty') }}</div>
  </ObsPanel>

  <Teleport to="body">
    <div v-if="editorOpen" class="cm-overlay" :data-state="editorClosing ? 'closed' : 'open'" @click.self="discardEditor">
      <section
        ref="editorDialog"
        class="cm-dialog"
        :data-state="editorClosing ? 'closed' : 'open'"
        role="dialog"
        aria-modal="true"
        aria-labelledby="cm-title"
        tabindex="-1"
        @keydown="onEditorKeydown"
      >
        <header class="cm-dialog-head">
          <div>
            <span class="cm-eyebrow">{{ $t('cm.eyebrow') }}</span>
            <h2 id="cm-title">{{ editingId ? $t('cm.editTitle') : $t('cm.addTitle') }}</h2>
          </div>
          <button type="button" :aria-label="$t('cm.closeEditor')" :disabled="saving || testing"
            @click="discardEditor">{{ $t('common.close') }}</button>
        </header>

        <form class="cm-form" novalidate @submit.prevent="save">
          <div class="cm-form-body">
          <fieldset :disabled="saving || testing">
            <legend>{{ $t('cm.basic') }}</legend>
            <div class="cm-fields">
              <label>{{ $t('cm.assetId') }}
                <input v-model="form.asset_id" :disabled="!!editingId" required maxlength="64"
                  :placeholder="$t('cm.assetIdPh')" autocomplete="off">
              </label>
              <label>{{ $t('cm.assetName') }}
                <input v-model="form.name" required maxlength="120">
              </label>
              <label>{{ $t('cm.kind') }}
                <input v-model="form.kind" maxlength="64">
              </label>
              <label>{{ $t('cm.sampleFreq') }}
                <input v-model="form.sample_freq_s" type="number" min="0.01" step="any" required>
              </label>
              <label>{{ $t('cm.window') }}
                <input v-model="form.window_s" type="number" min="1" step="1" required>
              </label>
              <label class="cm-check">
                <input v-model="form.enabled" type="checkbox">
                {{ $t('cm.enableAfterSave') }}
              </label>
              <label class="cm-wide">{{ $t('cm.description') }}
                <textarea v-model="form.description" rows="2" maxlength="1000" />
              </label>
            </div>
            <p v-if="cadenceHint" class="cm-cadence" :class="`cm-cadence-${cadenceHint.tone}`">
              <span v-if="editedPollInterval !== null && editedPollInterval !== Number(form.sample_freq_s)"
                class="mono">{{ $t('cm.archivedPoll', { n: editedPollInterval }) }} </span>
              {{ cadenceHint.text }}
            </p>
          </fieldset>

          <fieldset :disabled="saving || testing">
            <legend>{{ $t('cm.sourceLegend') }}</legend>
            <p class="cm-workflow">{{ $t('cm.workflow') }}</p>
            <div class="cm-fields">
              <label>{{ $t('cm.connector') }}
                <select v-model="form.connector">
                  <option value="rest">{{ $t('cm.connRest') }}</option>
                  <option value="mqtt">{{ $t('cm.connMqtt') }}</option>
                  <option value="opcua">OPC UA</option>
                  <option value="modbus">Modbus TCP</option>
                </select>
              </label>
              <label v-if="form.connector === 'rest'" class="cm-wide">{{ $t('cm.restUrl') }}
                <input v-model="form.url" type="url" required placeholder="https://host/api/telemetry">
              </label>
              <label v-if="form.connector === 'mqtt'" class="cm-wide">{{ $t('cm.mqttUrl') }}
                <input v-model="form.url" type="url" required :placeholder="$t('cm.mqttUrlPh')">
              </label>
              <label v-if="form.connector === 'opcua'" class="cm-wide">OPC UA Endpoint
                <input v-model="form.url" type="url" required placeholder="opc.tcp://192.168.10.20:4840/UA/Server">
              </label>
              <label v-if="form.connector === 'modbus'" class="cm-wide">{{ $t('cm.modbusUrl') }}
                <input v-model="form.url" type="url" required placeholder="modbus://192.168.10.20:502">
              </label>
              <label v-if="form.connector === 'mqtt'" class="cm-wide">{{ $t('cm.topic') }}
                <input v-model="form.topic" :placeholder="$t('cm.topicPh')">
                <span class="cm-note">{{ $t('cm.topicHint') }}</span>
              </label>
              <label>{{ $t('cm.timeout') }}
                <input v-model="form.timeout_s" type="number" min="1" max="30" step="1">
              </label>
              <label v-if="form.connector === 'modbus'">Unit ID
                <input v-model="form.modbus_unit_id" type="number" min="0" max="255" step="1">
              </label>
              <label v-if="form.connector === 'opcua'">{{ $t('cm.securityMode') }}
                <select v-model="form.opcua_security_mode">
                  <option value="none">{{ $t('cm.secNone') }}</option>
                  <option value="sign">{{ $t('cm.secSign') }}</option>
                  <option value="sign_and_encrypt">{{ $t('cm.secSignEncrypt') }}</option>
                </select>
              </label>
              <label v-if="form.connector === 'mqtt'">QoS
                <select v-model="form.qos">
                  <option value="0">{{ $t('cm.qos0') }}</option>
                  <option value="1">{{ $t('cm.qos1') }}</option>
                  <option value="2">{{ $t('cm.qos2') }}</option>
                </select>
              </label>
              <label v-if="form.connector === 'rest'">{{ $t('cm.authHeader') }}
                <select v-model="form.auth_header">
                  <option value="authorization">Authorization</option>
                  <option value="x-api-key">X-API-Key</option>
                </select>
              </label>
              <label v-if="form.connector === 'rest'" class="cm-wide">{{ $t('cm.authValue') }}
                <input v-model="form.auth_value" type="password" autocomplete="new-password"
                  :placeholder="form.credential_id ? $t('cm.authValueSaved') : $t('cm.authValueEmpty')">
              </label>
              <button v-if="form.connector === 'rest' && form.credential_id" type="button"
                class="cm-secondary" @click="clearCredential">{{ $t('cm.removeCredential') }}</button>
              <label v-if="form.connector === 'mqtt' || form.connector === 'opcua'">{{ $t('cm.username') }}
                <input v-model="form.mqtt_username" autocomplete="off"
                  :placeholder="form.credential_id
                    ? (form.connector === 'opcua' ? $t('cm.savedRemoveFirst') : $t('cm.savedKeepEmpty'))
                    : $t('cm.anonymousOk')">
              </label>
              <label v-if="form.connector === 'mqtt' || form.connector === 'opcua'">{{ $t('cm.password') }}
                <input v-model="form.mqtt_password" type="password" autocomplete="new-password"
                  :placeholder="form.credential_id
                    ? (form.connector === 'opcua' ? $t('cm.savedRemoveFirst') : $t('cm.savedKeepEmpty'))
                    : $t('cm.anonymousOk')">
              </label>
              <label v-if="form.connector === 'opcua' && form.opcua_security_mode !== 'none'">
                {{ $t('cm.keyPassword') }}
                <input v-model="form.opcua_private_key_password" type="password" autocomplete="new-password"
                  :placeholder="form.credential_id ? $t('cm.savedRemoveFirst') : $t('cm.keyPasswordEmpty')">
              </label>
              <button v-if="(form.connector === 'mqtt' || form.connector === 'opcua') && form.credential_id" type="button"
                class="cm-secondary" @click="clearCredential">{{ $t('cm.removeCredential') }}</button>
              <p v-if="form.connector === 'rest'" class="cm-note cm-wide">{{ $t('cm.noteRest') }}</p>
              <p v-if="form.connector === 'rest' && form.credential_id" class="cm-note cm-wide">{{ $t('cm.noteRestCred') }}</p>
              <p v-if="form.connector === 'mqtt'" class="cm-note cm-wide">{{ $t('cm.noteMqtt') }}</p>
              <p v-if="form.connector === 'opcua'" class="cm-note cm-wide">{{ $t('cm.noteOpcua') }}</p>
              <p v-if="form.connector === 'modbus'" class="cm-note cm-wide">{{ $t('cm.noteModbus') }}</p>
            </div>
            <details class="cm-advanced" :open="Boolean(formError)">
              <summary>{{ $t('cm.advancedConnection') }}</summary>
              <div class="cm-fields">
                <template v-if="form.connector === 'opcua' && form.opcua_security_mode !== 'none'">
                  <label>{{ $t('cm.clientCert') }}
                    <input v-model="form.opcua_client_certificate" required placeholder="/etc/oxpecker/certs/client-cert.pem">
                  </label>
                  <label>{{ $t('cm.clientKey') }}
                    <input v-model="form.opcua_client_private_key" required placeholder="/etc/oxpecker/certs/client-key.pem">
                  </label>
                  <label class="cm-wide">{{ $t('cm.serverCert') }}
                    <input v-model="form.opcua_server_certificate" required placeholder="/etc/oxpecker/certs/server-cert.pem">
                  </label>
                </template>
                <label v-if="form.connector === 'rest'">{{ $t('cm.startParam') }}
                  <input v-model="form.start_param" required>
                </label>
                <label v-if="form.connector === 'rest'">{{ $t('cm.endParam') }}
                  <input v-model="form.end_param" required>
                </label>
                <label v-if="form.connector === 'rest' || form.connector === 'mqtt'">{{ $t('cm.timestampField') }}
                  <input v-model="form.timestamp_field" required>
                </label>
                <label v-if="form.connector === 'rest' || form.connector === 'mqtt'">{{ $t('cm.responsePath') }}
                  <input v-model="form.response_path" :placeholder="$t('cm.responsePathPh')">
                </label>
                <label v-if="form.connector === 'rest' || form.connector === 'mqtt'" class="cm-wide">{{ $t('cm.fieldMap') }}
                  <textarea v-model="form.field_map" rows="3" :placeholder="$t('cm.fieldMapPh')" />
                </label>
                <label v-if="form.connector === 'opcua'" class="cm-wide">{{ $t('cm.nodeMap') }}
                  <textarea v-model="form.field_map" rows="4" required
                    placeholder="temperature=ns=2;s=Pump.Temperature&#10;vibration=ns=2;s=Pump.Vibration"></textarea>
                </label>
                <label v-if="form.connector === 'modbus'" class="cm-wide">{{ $t('cm.registerMap') }}
                  <textarea v-model="form.modbus_register_map" rows="4" required
                    placeholder="temp=holding_registers,0,float32&#10;rpm=input_registers,2,uint16,0.1&#10;running=coils,0,bool"></textarea>
                </label>
              </div>
            </details>
            <p v-if="appliedScanSummary" class="cm-note cm-wide"><code>{{ appliedScanSummary }}</code></p>
            <button type="button" class="cm-secondary" :disabled="preparingScan"
              @click="discover">
              {{ preparingScan ? $t('cm.testing') : $t('cm.discoverAction') }}
            </button>
            <!-- Keep scope controls mounted while a scope edit invalidates the old result.
         SourceScan's revision watcher clears stale points and late responses. -->
            <SourceScan
              v-if="scanPanelMounted(sourceScanRevision)"
              ref="sourceScan"
              :kind="form.connector"
              :connection="currentConnection"
              v-model:scope="scanScope"
              @apply="applyScanMappings"
            />
          </fieldset>

          <fieldset :disabled="saving || testing">
            <legend>{{ $t('cm.metricsLegend', { n: metrics.length }) }}</legend>
            <p v-if="mappingNotice" class="cm-note cm-mapping-notice" role="status">{{ mappingNotice }}</p>
            <div v-for="(metric, index) in metricPageRows" :key="metricPageBase + index"
              class="cm-metric" :class="{ 'is-open': expandedMetrics.has(metricPageBase + index) }">
              <div class="cm-metric-head">
                <button type="button" class="cm-metric-toggle"
                  :aria-expanded="expandedMetrics.has(metricPageBase + index)"
                  @click="toggleMetric(metricPageBase + index)">
                  <strong>{{ metric.key || $t('cm.metricN', { n: metricPageBase + index + 1 }) }}</strong>
                  <span v-if="metricIsCollectOnly(metric)" class="cm-collect-only">{{ $t('cm.collectOnly') }}</span>
                  <span class="cm-metric-summary mono">{{ metric.unit || '—' }}</span>
                  <ChevronDown class="cm-metric-caret" :size="14" :stroke-width="1.5" aria-hidden="true" />
                </button>
                <button v-if="metrics.length > 1" type="button" class="is-danger"
                  @click="removeMetric(metricPageBase + index)">{{ $t('cm.remove') }}</button>
              </div>
              <div v-if="expandedMetrics.has(metricPageBase + index)" class="cm-fields">
                <label>{{ $t('cm.metricKey') }}<input v-model="metric.key" required :placeholder="$t('cm.metricKeyPh')"></label>
                <label>{{ $t('cm.unit') }}<input v-model="metric.unit" :placeholder="$t('cm.unitPh')"></label>
                <label>{{ $t('cm.normMin') }}<input v-model="metric.norm_min" type="number" step="any"></label>
                <label>{{ $t('cm.normMax') }}<input v-model="metric.norm_max" type="number" step="any"></label>
                <label>{{ $t('cm.warnMin') }}<input v-model="metric.warn_min" type="number" step="any"></label>
                <label>{{ $t('cm.warnMax') }}<input v-model="metric.warn_max" type="number" step="any"></label>
                <label>{{ $t('cm.critMin') }}<input v-model="metric.crit_min" type="number" step="any"></label>
                <label>{{ $t('cm.critMax') }}<input v-model="metric.crit_max" type="number" step="any"></label>
                <label>{{ $t('cm.persist') }}<input v-model="metric.persist" type="number" min="1" step="1"></label>
                <label>{{ $t('cm.minSamples') }}<input v-model="metric.min_samples" type="number" min="0" step="1"></label>
                <label class="cm-wide">{{ $t('cm.metricDesc') }}<input v-model="metric.description"></label>
              </div>
            </div>
            <div v-if="metricPageCount > 1" class="cm-metric-pager">
              <button type="button" class="cm-secondary" :disabled="metricPage === 0"
                @click="metricPage--">{{ $t('asset.prevPage') }}</button>
              <span class="mono">{{ metricPage + 1 }} / {{ metricPageCount }}</span>
              <button type="button" class="cm-secondary" :disabled="metricPage >= metricPageCount - 1"
                @click="metricPage++">{{ $t('asset.nextPage') }}</button>
            </div>
            <button type="button" class="cm-secondary" @click="addMetric">{{ $t('cm.addMetric') }}</button>
          </fieldset>

          </div>

          <section
            v-if="testResult"
            ref="testResultPanel"
            class="cm-test"
            :class="{ 'is-good': testResult.ok, 'is-bad': !testResult.ok }"
            :role="testResult.ok ? 'status' : 'alert'"
            aria-labelledby="cm-test-result-title"
            tabindex="-1"
          >
            <strong id="cm-test-result-title">{{ testResult.ok ? (form.connector === 'mqtt' ? $t('cm.testPassMqtt') : form.connector === 'opcua' ? $t('cm.testPassOpcua') : form.connector === 'modbus' ? $t('cm.testPassModbus') : $t('cm.testPassGeneric')) : $t('cm.testFailed') }}</strong>
            <span class="cm-test-meta">{{ $t('cm.testSamples', { n: testResult.total_samples }) }}{{ form.connector === 'mqtt' || form.connector === 'opcua' || form.connector === 'modbus' ? $t('cm.testLive') : $t('cm.testRuns', { n: testResult.runs.length }) }}</span>
            <ul v-if="testResult.issues.length"><li v-for="issue in testResult.issues" :key="issue">{{ issue }}</li></ul>
            <p v-if="!testResult.ok" class="cm-test-recovery">{{ $t('cm.testRecovery') }}</p>
            <details v-if="testResult.sample_preview.length" class="cm-test-preview">
              <summary>{{ $t('cm.testPreview') }}</summary>
              <pre>{{ JSON.stringify(testResult.sample_preview, null, 2) }}</pre>
            </details>
          </section>
          <p v-if="formError" class="cm-error cm-form-error">{{ formError }}</p>

          <footer class="cm-dialog-foot">
            <button type="button" class="cm-secondary" :disabled="saving || testing"
              @click="runTest">{{ testing ? $t('cm.testing') : testResult ? $t('cm.testAgain') : $t('cm.testBtn') }}</button>
            <span class="cm-spacer" />
            <span v-if="form.enabled && !testPassed && !saving && !testing" class="cm-lock-hint">
              {{ $t('cm.lockHint') }}
            </span>
            <button type="button" class="cm-secondary" :disabled="saving || testing"
              @click="discardEditor">{{ $t('common.cancel') }}</button>
            <button type="submit" class="cm-primary" :disabled="saving || testing || (form.enabled && !testPassed)"
              :title="form.enabled && !testPassed ? $t('cm.saveTitleLocked') : undefined">
              {{ saving ? $t('asset.saving') : $t('cm.saveConfig') }}
            </button>
          </footer>
        </form>
      </section>
    </div>

    <div v-if="deleteTarget" class="cm-overlay" :data-state="deleteClosing ? 'closed' : 'open'" @click.self="closeDelete">
      <section
        ref="deleteDialog"
        class="cm-dialog cm-delete"
        :data-state="deleteClosing ? 'closed' : 'open'"
        role="dialog"
        aria-modal="true"
        aria-labelledby="cm-delete-title"
        tabindex="-1"
        @keydown="onDeleteKeydown"
      >
        <header class="cm-dialog-head">
          <div>
            <span class="cm-eyebrow">{{ $t('cm.deleteEyebrow') }}</span>
            <h2 id="cm-delete-title">{{ deleteStep === 'confirm' ? $t('cm.deleteConfirmTitle') : $t('cm.deleteBackupTitle') }}</h2>
          </div>
          <button type="button" :aria-label="$t('cm.closeDelete')"
            :disabled="backupLoading || deleteStep === 'deleting'" @click="closeDelete">{{ $t('common.close') }}</button>
        </header>
        <p>{{ $t('cm.deleteLine1a') }} <strong>{{ deleteTarget.name }}</strong> ({{ deleteTarget.asset_id }}){{ $t('cm.deleteLine1mid') }} {{ $t('cm.deleteLine1b') }}</p>
        <p>{{ $t('cm.deleteKeepNote') }}</p>
        <p v-if="formError" class="cm-error">{{ formError }}</p>
        <template v-if="deleteStep === 'confirm'">
          <footer class="cm-dialog-foot">
            <button type="button" class="cm-secondary" :disabled="backupLoading"
              @click="closeDelete">{{ $t('common.cancel') }}</button>
            <button type="button" class="cm-danger" :disabled="backupLoading"
              @click="createBackup">{{ backupLoading ? $t('cm.backupPreparing') : $t('cm.backupContinue') }}</button>
          </footer>
        </template>
        <template v-else>
          <label class="cm-check cm-backup-check">
            <input v-model="backupSaved" type="checkbox" :disabled="backupLoading">
            {{ $t('cm.backupAck') }}
          </label>
          <footer class="cm-dialog-foot">
            <button type="button" class="cm-secondary"
              :disabled="backupLoading || deleteStep === 'deleting'" @click="deleteStep = 'confirm'">{{ $t('cm.back') }}</button>
            <button type="button" class="cm-danger"
              :disabled="backupLoading || !backupSaved || deleteStep === 'deleting'"
              @click="deleteAsset">{{ deleteStep === 'deleting' ? $t('cm.deleting') : $t('cm.deleteFinal') }}</button>
          </footer>
        </template>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.cm-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 10px 14px; border-bottom: 1px solid var(--line); }
.cm-note { margin: 0; color: var(--tx-dim); font-size: var(--fs-body); line-height: 1.55; }
/* cadence coherence hint — same visual language as cm-warning but scoped to
   the editor's basic-info fieldset; ok=green confirm, warn=amber, dim=neutral */
.cm-cadence { margin: 8px 0 0; padding: 8px 12px; border: 1px solid var(--line-2);
  border-radius: var(--r-m); font-size: var(--fs-body); line-height: 1.55;
  color: var(--tx-dim); background: var(--bg2); }
.cm-cadence-ok { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 40%, var(--line-2)); }
.cm-cadence-warn { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 55%, var(--line-2));
  background: color-mix(in srgb, var(--warn) 10%, transparent); }
.cm-cadence-dim { color: var(--tx-dim); }
.cm-warning { margin: 10px 14px; padding: 9px 11px; border: 1px solid var(--warn);
  color: var(--warn); font-size: var(--fs-body); line-height: 1.5; }
.cm-error { margin: 8px 0; color: var(--crit); font-size: var(--fs-body); line-height: 1.5; }
.cm-list { display: flex; flex-direction: column; gap: 8px; padding: 10px; }
.cm-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(100px, auto) auto;
  align-items: center; gap: 14px; padding: 11px 14px; border-radius: var(--r-m);
  background: var(--bg2); box-shadow: var(--shadow-xs); transition: var(--motion); }
.cm-row:hover { box-shadow: var(--shadow-sm);
  border-color: var(--line-soft); }
.cm-row:last-child { border-bottom: 0; }
.cm-identity, .cm-state { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; min-width: 0; }
.cm-identity strong { color: var(--tx-hi); font-size: 12px; }
.cm-mono, .cm-detail { color: var(--tx-dim); font: var(--fs-meta) var(--font-mono); }
.cm-detail { font-family: var(--font-sans); }
.cm-badge { border: 1px solid var(--line-2); border-radius: var(--r-pill); padding: 2px 9px; font-size: var(--fs-meta); }
.cm-badge.is-on { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 40%, var(--line)); }
.cm-badge.is-off { color: var(--tx-dim); }
.cm-actions { display: flex; justify-content: flex-end; gap: 6px; }
.cm-actions button, .cm-dialog-head > button, .cm-metric-head button {
  min-height: 34px; padding: 5px 12px; border: 1px solid var(--line-2);
  border-radius: var(--r-pill); background: var(--bg2); color: var(--tx); cursor: pointer; font-size: var(--fs-body);
  transition: var(--motion);
}
.cm-actions button:hover, .cm-dialog-head > button:hover { border-color: var(--cyan-dim); color: var(--tx-hi); }
.cm-actions .is-danger, .cm-metric-head .is-danger { color: var(--crit); }
.cm-empty { padding: 20px 14px; color: var(--tx-dim); font-size: var(--fs-body); }
.cm-primary, .cm-secondary, .cm-danger {
  min-height: 40px; padding: 7px 16px; border: 1px solid var(--line-2);
  border-radius: var(--r-pill); background: var(--bg2); color: var(--tx-hi);
  cursor: pointer; font-size: var(--fs-body); white-space: nowrap; transition: var(--motion);
}
.cm-primary:hover:not(:disabled), .cm-secondary:hover:not(:disabled), .cm-danger:hover:not(:disabled) {
  border-color: var(--cyan-dim); color: var(--tx-hi); }
.cm-primary:hover:not(:disabled) { color: var(--cyan); }
.cm-danger:hover:not(:disabled) { color: var(--crit); }
.cm-primary { border-color: var(--cyan-dim); color: var(--cyan); }
.cm-danger { border-color: color-mix(in srgb, var(--crit) 55%, var(--line)); color: var(--crit); }
.cm-primary:disabled, .cm-secondary:disabled, .cm-danger:disabled { opacity: .48; cursor: not-allowed;
  transform: none; }
.cm-overlay { position: fixed; inset: 0; z-index: 100; display: grid; place-items: center;
  padding: 14px; background: rgba(2, 5, 10, 0.72);
  animation: cm-ov-in var(--dur-2) var(--ease-out); }
@keyframes cm-ov-in { from { opacity: 0; } to { opacity: 1; } }
/* exit phase — closeXxxNow() holds the mount for --dur-2 while these play;
   pointer-events off so a second click cannot re-enter a closing dialog */
.cm-overlay[data-state="closed"] { animation: cm-ov-out var(--dur-2) var(--ease-out) forwards;
  pointer-events: none; }
@keyframes cm-ov-out { from { opacity: 1; } to { opacity: 0; } }
/* dialog surface: OPAQUE gradient — no backdrop-filter here. Two stacked
   blur layers (overlay + dialog) forced a full-page re-sample on every
   keystroke/scroll and dropped the editor to single-digit FPS on
   software-composited Windows machines (same failure FleetSpectrum's popper
   hit; see its OPAQUE-base note). Depth comes from border + shadow instead. */
.cm-dialog { width: min(760px, 100%); max-height: min(90vh, 900px); display: flex; flex-direction: column;
  overflow: hidden; border: 1px solid var(--line-2); border-radius: var(--r-xl);
  background: linear-gradient(180deg, var(--bg2), var(--bg1));
  box-shadow: var(--shadow-lg); animation: cm-in var(--dur-3) var(--ease-spring); }
@keyframes cm-in { from { opacity: 0; transform: translateY(16px) scale(0.98); }
  to { opacity: 1; transform: none; } }
.cm-dialog[data-state="closed"] { animation: cm-out var(--dur-2) var(--ease-out) forwards; }
@keyframes cm-out { from { opacity: 1; transform: none; }
  to { opacity: 0; transform: translateY(8px) scale(0.985); } }
.cm-delete { width: min(520px, 100%); padding-bottom: 6px; }
.cm-dialog-head { display: flex; align-items: center; justify-content: space-between; gap: 12px;
  flex-shrink: 0; padding: 14px 18px; border-bottom: 1px solid var(--line-soft); }
.cm-eyebrow { color: var(--tx-dim); font-size: var(--fs-eyebrow); letter-spacing: .12em; }
.cm-dialog-head h2 { margin: 3px 0 0; color: var(--tx-hi); font-size: 17px; font-weight: 600; }
.cm-form { display: flex; flex: 1 1 auto; flex-direction: column; min-height: 0; overflow: hidden; }
.cm-form-body { flex: 1 1 auto; min-height: 0; overflow-y: auto; overscroll-behavior: contain;
  padding: 12px 18px 16px; scrollbar-gutter: stable; }
.cm-form fieldset { margin: 0 0 14px; padding: 12px; border: 1px solid var(--line); min-width: 0;
  border-radius: var(--r-m); background: linear-gradient(180deg, rgba(255, 255, 255, 0.015), transparent); }
.cm-form legend { padding: 0 6px; color: var(--cyan); font-size: var(--fs-body); }
.cm-workflow { margin: 0 0 12px; color: var(--tx-dim); font-size: var(--fs-body); line-height: 1.55; }
.cm-advanced { margin: 12px 0; padding: 8px 10px; border: 1px dashed var(--line-2); border-radius: var(--r-m); }
.cm-advanced > summary { color: var(--tx-dim); font-size: var(--fs-body); cursor: pointer; }
.cm-advanced > .cm-fields { margin-top: 10px; }
.cm-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.cm-fields label { display: flex; flex-direction: column; gap: 5px; color: var(--tx-dim); font-size: var(--fs-body); min-width: 0; }
.cm-fields input, .cm-fields textarea, .cm-fields select {
  width: 100%; min-width: 0; min-height: 36px; box-sizing: border-box;
  border: 1px solid var(--line-2); border-radius: var(--r-m); background: var(--bg1);
  color: var(--tx-hi); padding: 7px 11px; font: 12px var(--font-sans);
  box-shadow: inset 0 1px 2px rgba(2, 6, 12, 0.3);
  transition: border-color .15s var(--ease-out), box-shadow .2s var(--ease-out);
}
.cm-fields textarea { resize: vertical; }
.cm-fields input:focus-visible, .cm-fields textarea:focus-visible, .cm-fields select:focus-visible {
  outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.cm-fields input:disabled { opacity: .55; }
.cm-fields .cm-wide { grid-column: 1 / -1; }
.cm-fields .cm-check, .cm-check { flex-direction: row; align-items: center; gap: 8px; min-height: 36px; }
.cm-check input { width: 16px; min-height: 16px; accent-color: var(--cyan); }
.cm-metric { margin: 0 0 10px; padding: 10px; border: 1px solid var(--line); }
.cm-metric.is-open { border-color: var(--cyan-dim); }
.cm-metric-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 0; gap: 8px; }
.cm-metric-head strong { color: var(--tx-hi); font-size: var(--fs-body); }
.cm-metric-toggle { display: flex; align-items: center; gap: 10px; flex: 1; min-width: 0;
  background: none; border: none; padding: 4px 2px; cursor: pointer; text-align: left;
  color: var(--tx); font: inherit; border-radius: var(--r-s); }
.cm-metric-toggle:hover { color: var(--tx-hi); }
.cm-metric-toggle .cm-metric-summary { color: var(--tx-dim); font-size: var(--fs-meta);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cm-collect-only { display: inline-block; padding: 0 8px; border-radius: var(--r-pill);
  font-size: var(--fs-meta); line-height: 1.5; white-space: nowrap;
  color: var(--tx-dim); border: 1px dashed var(--line-2); flex-shrink: 0; }
.cm-metric-caret { color: var(--tx-dim); transition: transform .15s ease; margin-left: auto; flex-shrink: 0; }
.cm-metric.is-open .cm-metric-caret { transform: rotate(180deg); }
.cm-metric .cm-fields { margin-top: 8px; }
.cm-metric-pager { display: flex; align-items: center; gap: 10px; margin: 4px 0 10px;
  font-size: var(--fs-meta); color: var(--tx-dim); }
.cm-test { display: flex; flex: 0 0 auto; flex-direction: column; gap: 6px; min-height: 72px;
  max-height: min(220px, 32vh); max-height: min(220px, 32dvh); overflow-y: auto;
  margin: 0 18px 10px; padding: 10px 12px; border: 1px solid var(--line-2);
  border-radius: var(--r-m); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); line-height: 1.5; overflow-wrap: anywhere;
  overscroll-behavior: contain; scroll-margin-block: 8px; }
.cm-test:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.cm-test.is-good { border-color: color-mix(in srgb, var(--ok) 65%, var(--line-2)); }
.cm-test > strong, .cm-test-meta { flex-shrink: 0; }
.cm-test.is-good > strong { color: var(--ok); }
.cm-test.is-bad { border-color: color-mix(in srgb, var(--crit) 65%, var(--line-2));
  /* UAT: the 220px cap clipped the actionable error lines below the fold on
     first paint. A failed test is the one moment the operator MUST read the
     diagnosis — give it room; the sample preview keeps its own inner scroll. */
  max-height: min(480px, 55vh); max-height: min(480px, 55dvh); }
.cm-test.is-bad > strong { color: var(--crit); }
.cm-test-meta, .cm-test-recovery { color: var(--tx-dim); }
.cm-test-recovery { flex-shrink: 0; margin: 0; color: var(--tx); }
.cm-test ul { flex-shrink: 0; margin: 2px 0; padding-left: 18px; }
.cm-test li + li { margin-top: 4px; }
.cm-test-preview summary { color: var(--tx-dim); cursor: pointer; }
.cm-test pre { max-height: 160px; overflow: auto; margin: 8px 0 0; padding: 8px;
  border-radius: var(--r-s); background: var(--bg1); color: var(--tx);
  font: var(--fs-body) var(--font-mono); }
.cm-form-error { flex-shrink: 0; margin: 0 18px 8px; overflow-wrap: anywhere; }
.cm-dialog-foot {
  display: flex; flex-shrink: 0; align-items: center; gap: 8px;
  padding: 12px 18px 16px; border-top: 1px solid var(--line); background: var(--bg1);
}
.cm-spacer { flex: 1; }
.cm-lock-hint { color: var(--warn); font-size: var(--fs-body); }
.cm-delete > p { margin: 12px 18px 0; color: var(--tx); font-size: 12px; line-height: 1.6; }
.cm-delete > .cm-error { margin: 10px 18px 0; }
.cm-backup-check { margin: 14px 18px 0; color: var(--tx-hi); font-size: var(--fs-body); }
.cm-delete .cm-dialog-foot { padding: 14px 18px 8px; justify-content: flex-end; }
/* breakpoint: configuration drawer special case (620px — drawer-only, not
   part of the project-wide scale) */
@media (max-width: 620px) {
  .cm-toolbar { align-items: flex-start; flex-direction: column; }
  .cm-row { grid-template-columns: minmax(0, 1fr) auto; gap: 8px; }
  .cm-state { grid-column: 1; }
  .cm-actions { grid-column: 2; grid-row: 1 / span 2; flex-direction: column; }
  .cm-overlay { padding: 8px; }
  .cm-dialog { max-height: 94vh; }
  .cm-dialog-head, .cm-form-body { padding-left: 12px; padding-right: 12px; }
  .cm-form-body { scrollbar-gutter: auto; }
  .cm-form fieldset { padding: 9px; }
  .cm-fields { grid-template-columns: minmax(0, 1fr); }
  .cm-fields input, .cm-fields textarea, .cm-fields select { font-size: 16px; }
  .cm-fields .cm-wide { grid-column: auto; }
  .cm-test { max-height: 28dvh; margin-inline: 12px; font-size: 16px; }
  .cm-test.is-bad { max-height: 50dvh; }
  .cm-test-meta, .cm-test-preview { font-size: 14px; }
  .cm-form-error { margin-inline: 12px; }
  .cm-form > .cm-dialog-foot { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); padding: 10px 12px 12px; }
  .cm-form > .cm-dialog-foot > button { min-width: 0; padding-inline: 10px; white-space: normal; }
  .cm-form > .cm-dialog-foot > button:first-child { grid-column: 1 / -1; }
  .cm-form > .cm-dialog-foot .cm-lock-hint { grid-column: 1 / -1; }
  .cm-form > .cm-dialog-foot .cm-spacer { display: none; }
}
</style>
