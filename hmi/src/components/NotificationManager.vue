<script setup lang="ts">
// 告警通知通道（v0.11）：通用 JSON webhook 的 HMI 配置面板。
// 复用 ConfigurationManager 的卡片/表单/删除确认视觉语言（cm-* class）。
// 密钥纪律与连接器凭据一致：URL（可能内嵌钉钉 access_token）与认证头
// 提交即入后端凭据库，永不回显明文 — 编辑时占位"已保存，重新输入可更换"。
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  createNotificationChannel, deleteNotificationChannel, fetchConfiguration,
  fetchNotifications, testNotificationChannel, updateNotificationChannel,
  type NotificationChannel, type NotificationChannelInput, type NotificationTestResult,
} from '../api'
import { toast } from '../stores/toast'
import { useRuntime } from '../stores/runtime'
import { apiMsg } from '../i18n/apiMsg'
import ObsPanel from './ObsPanel.vue'

const { t } = useI18n()
const rt = useRuntime()

interface ChannelForm {
  id: string
  name: string
  enabled: boolean
  min_level: 'warn' | 'critical'
  assets: string[]
  subjects: string[]
  template: string
  timeout_s: string
  cooldown_s: string
  url: string
  headers: string
}

// 'self' = agent self-alerts (W2) — a channel opts in explicitly; the
// machine-fault vocabulary stays untouched
const SUBJECTS = ['warn', 'critical', 'offline', 'stale', 'self'] as const

/* JSON sample shown as the template textarea's placeholder. NOT an i18n
   entry: vue-i18n parses every {…} in message strings as an interpolation
   placeholder, so the JSON braces crashed message compilation at render time
   ("Invalid token in placeholder") — the whole add/edit dialog failed to
   mount. It's a literal syntax example, not prose; a plain constant is both
   safe and language-neutral. */
const TEMPLATE_PLACEHOLDER = '{"msgtype":"text","text":{"content":"[Oxpecker {level}] {asset_name}({asset_id}) {headline} @{ts_iso}"}}'

const channels = ref<NotificationChannel[]>([])
const credentialStoreReady = ref(false)
const assetOptions = ref<Array<{ id: string; name: string }>>([])
const loading = ref(false)
const loadError = ref('')
const configLocked = ref(false)
const saving = ref(false)
const testingId = ref('')
const editorOpen = ref(false)
const editorClosing = ref(false)
const deleteClosing = ref(false)
let editorCloseTimer = 0
let deleteCloseTimer = 0
const NM_EXIT_MS = 240 // --dur-2, keep in sync with cm-out/cm-ov-out
const editingId = ref('')
const editingSecretConfigured = ref(false)
const formError = ref('')
const deleteTarget = ref<NotificationChannel | null>(null)
const deleting = ref(false)
const testResults = ref<Record<string, NotificationTestResult>>({})
const editorDialog = ref<HTMLElement | null>(null)
const deleteDialog = ref<HTMLElement | null>(null)
let modalOpener: HTMLElement | null = null

const form = reactive<ChannelForm>({
  id: '', name: '', enabled: true, min_level: 'critical',
  assets: [], subjects: [], template: '', timeout_s: '10', cooldown_s: '300',
  url: '', headers: '',
})

const assetName = (id: string): string =>
  assetOptions.value.find((a) => a.id === id)?.name || id

function routeSummary(ch: NotificationChannel): string {
  const level = ch.min_level === 'warn' ? t('nm.levelWarn') : t('nm.levelCritical')
  const scope = ch.assets.length
    ? t('nm.scopeAssets', { n: ch.assets.length })
    : t('nm.scopeAll')
  const subjects = ch.subjects.length ? ` · ${ch.subjects.join('/')}` : ''
  return `${level} · ${scope}${subjects}`
}

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  configLocked.value = false
  try {
    const view = await fetchNotifications()
    channels.value = view.channels
    credentialStoreReady.value = view.credential_store_available
  } catch (error) {
    if ((error as { code?: string })?.code === 'http_pin_required_configuration') {
      configLocked.value = true
    } else {
      loadError.value = apiMsg(error)
    }
  } finally {
    loading.value = false
  }
  // asset picker options: runtime cards first (instant), configuration API
  // as the authoritative fallback (PIN unlocked ⇒ readable)
  if (!configLocked.value && !assetOptions.value.length) {
    if (rt.overviewCards.length) {
      assetOptions.value = rt.overviewCards.map((c) => ({ id: c.asset_id, name: c.name }))
    } else {
      try {
        const conf = await fetchConfiguration()
        assetOptions.value = conf.assets.map((a) => ({ id: a.asset_id, name: a.name }))
      } catch { /* picker falls back to free scope (empty = all assets) */ }
    }
    // the reserved self-monitor pseudo-asset is always subscribable (W2)
    assetOptions.value.push({ id: '_system', name: t('meta.selfAsset') })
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

function onDeleteKeydown(event: KeyboardEvent): void {
  trapDialogFocus(event, deleteDialog.value, closeDelete)
}

function closeEditorNow(): void {
  if (!editorOpen.value || editorClosing.value) return
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    editorOpen.value = false
    return
  }
  editorClosing.value = true
  window.clearTimeout(editorCloseTimer)
  editorCloseTimer = window.setTimeout(() => {
    editorClosing.value = false
    editorOpen.value = false
  }, NM_EXIT_MS)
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
  }, NM_EXIT_MS)
}

onBeforeUnmount(() => {
  window.clearTimeout(editorCloseTimer)
  window.clearTimeout(deleteCloseTimer)
})

function resetForm(): void {
  Object.assign(form, {
    id: '', name: '', enabled: true, min_level: 'critical',
    assets: [], subjects: [], template: '', timeout_s: '10', cooldown_s: '300',
    url: '', headers: '',
  })
  formError.value = ''
}

function openCreate(): void {
  rememberModalOpener()
  editingId.value = ''
  editingSecretConfigured.value = false
  resetForm()
  editorClosing.value = false
  window.clearTimeout(editorCloseTimer)
  editorOpen.value = true
  focusDialog(() => editorDialog.value)
}

function openEdit(ch: NotificationChannel): void {
  rememberModalOpener()
  editingId.value = ch.id
  editingSecretConfigured.value = ch.secret_configured
  resetForm()
  Object.assign(form, {
    id: ch.id, name: ch.name, enabled: ch.enabled, min_level: ch.min_level,
    assets: [...ch.assets], subjects: [...ch.subjects], template: ch.template,
    timeout_s: String(ch.timeout_s), cooldown_s: String(ch.cooldown_s),
    // secrets never come back: blank inputs mean "keep the stored ones"
    url: '', headers: '',
  })
  editorClosing.value = false
  window.clearTimeout(editorCloseTimer)
  editorOpen.value = true
  focusDialog(() => editorDialog.value)
}

function discardEditor(): void {
  if (saving.value) return
  closeEditorNow()
  restoreModalFocus()
}

function toggleIn(list: string[], value: string): void {
  const i = list.indexOf(value)
  if (i >= 0) list.splice(i, 1)
  else list.push(value)
}

function parseHeaders(): Record<string, string> {
  const result: Record<string, string> = {}
  for (const line of form.headers.split('\n')) {
    const text = line.trim()
    if (!text) continue
    const index = text.indexOf('=')
    if (index < 1 || index === text.length - 1) throw new Error(t('nm.errHeaders'))
    result[text.slice(0, index).trim()] = text.slice(index + 1).trim()
  }
  return result
}

function buildInput(): NotificationChannelInput {
  const id = form.id.trim()
  if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(id)) throw new Error(t('nm.errId'))
  if (!form.name.trim()) throw new Error(t('nm.errName'))
  const timeout = Number(form.timeout_s)
  if (!Number.isFinite(timeout) || timeout < 1 || timeout > 30) throw new Error(t('nm.errTimeout'))
  const cooldown = Number(form.cooldown_s)
  if (!Number.isInteger(cooldown) || cooldown < 0 || cooldown > 86400) throw new Error(t('nm.errCooldown'))
  if (!editingId.value && !form.url.trim()) throw new Error(t('nm.errUrl'))
  const headers = parseHeaders()
  if ((form.url.trim() || Object.keys(headers).length) && !credentialStoreReady.value) {
    throw new Error(t('nm.errVault'))
  }
  return {
    id, name: form.name.trim(), enabled: form.enabled, min_level: form.min_level,
    assets: [...form.assets], subjects: [...form.subjects],
    template: form.template.trim(), timeout_s: timeout, cooldown_s: cooldown,
    url: form.url.trim(), headers,
  }
}

async function save(): Promise<void> {
  formError.value = ''
  saving.value = true
  try {
    const input = buildInput()
    if (editingId.value) await updateNotificationChannel(editingId.value, input)
    else await createNotificationChannel(input)
    closeEditorNow()
    restoreModalFocus()
    toast(editingId.value ? t('nm.savedUpdate') : t('nm.savedCreate'))
    await load()
  } catch (error) {
    formError.value = error instanceof Error && !(error as { code?: string }).code
      ? error.message : apiMsg(error)
  } finally {
    saving.value = false
  }
}

async function runTest(ch: NotificationChannel): Promise<void> {
  testingId.value = ch.id
  try {
    const result = await testNotificationChannel(ch.id)
    testResults.value = { ...testResults.value, [ch.id]: result }
    if (result.ok) toast(t('nm.testOk', { code: result.status_code ?? '2xx' }))
    else toast(t('nm.testFail', { msg: result.error || result.status_code || '—' }), 'warn')
  } catch (error) {
    toast(apiMsg(error), 'warn')
  } finally {
    testingId.value = ''
  }
}

async function toggleEnabled(ch: NotificationChannel): Promise<void> {
  try {
    await updateNotificationChannel(ch.id, {
      id: ch.id, name: ch.name, enabled: !ch.enabled, min_level: ch.min_level,
      assets: ch.assets, subjects: ch.subjects, template: ch.template,
      timeout_s: ch.timeout_s, cooldown_s: ch.cooldown_s,
    })
    await load()
  } catch (error) {
    toast(apiMsg(error), 'warn')
  }
}

function confirmDelete(ch: NotificationChannel): void {
  rememberModalOpener()
  window.clearTimeout(deleteCloseTimer)
  deleteClosing.value = false
  formError.value = ''
  deleteTarget.value = ch
  focusDialog(() => deleteDialog.value)
}

function closeDelete(): void {
  if (deleting.value) return
  closeDeleteNow()
  restoreModalFocus()
}

async function deleteChannel(): Promise<void> {
  if (!deleteTarget.value || deleting.value) return
  deleting.value = true
  try {
    const result = await deleteNotificationChannel(deleteTarget.value.id)
    if (result.warnings.length) toast(result.warnings.join('；'), 'warn')
    else toast(t('nm.deleted'))
    closeDeleteNow()
    restoreModalFocus()
    await load()
  } catch (error) {
    formError.value = apiMsg(error)
  } finally {
    deleting.value = false
  }
}

const addDisabled = computed(() => loading.value || !!loadError.value || configLocked.value)

onMounted(load)
// mid-session re-PIN: a fresh token may unlock the designed config lock
watch(() => rt.authEpoch, () => { if (loadError.value || configLocked.value) load() })
</script>

<template>
  <ObsPanel :title="$t('settings.nmTitle')" :meta="configLocked ? '' : $t('settings.nmCount', { n: channels.length })">
    <div class="cm-toolbar">
      <p class="cm-note">{{ $t('settings.nmNote') }}</p>
      <button type="button" class="cm-primary" :disabled="addDisabled" @click="openCreate">
        {{ $t('settings.nmAdd') }}
      </button>
    </div>
    <p v-if="!credentialStoreReady && !loadError && !configLocked" class="cm-warning">
      {{ $t('settings.nmVaultMissing') }}
    </p>
    <p v-if="loadError" class="cm-error nm-pad">{{ loadError }}</p>
    <div v-if="configLocked" class="cm-empty" role="status">{{ $t('settings.nmLocked') }}</div>
    <div v-else-if="loading" class="cm-empty">{{ $t('settings.nmLoading') }}</div>
    <div v-else-if="channels.length" class="cm-list">
      <article v-for="ch in channels" :key="ch.id" class="cm-row nm-row">
        <div class="cm-identity">
          <strong>{{ ch.name }}</strong>
          <span class="cm-mono">{{ ch.id }}</span>
          <span class="cm-detail">{{ routeSummary(ch) }}</span>
          <span v-if="ch.url_masked" class="cm-mono">{{ ch.url_masked }}</span>
          <span v-else class="cm-detail nm-unset">{{ $t('nm.secretMissing') }}</span>
          <span v-if="testResults[ch.id]" class="cm-detail"
            :class="testResults[ch.id].ok ? 'nm-last-ok' : 'nm-last-bad'">
            {{ testResults[ch.id].ok
              ? $t('nm.lastOk', { code: testResults[ch.id].status_code ?? '2xx' })
              : $t('nm.lastFail', { msg: testResults[ch.id].error || testResults[ch.id].status_code || '—' }) }}
          </span>
        </div>
        <div class="cm-state">
          <button type="button" :class="['cm-badge', 'nm-toggle', ch.enabled ? 'is-on' : 'is-off']"
            :aria-pressed="ch.enabled" @click="toggleEnabled(ch)">
            {{ ch.enabled ? $t('nm.enabled') : $t('nm.disabled') }}
          </button>
        </div>
        <div class="cm-actions">
          <button type="button" :disabled="testingId === ch.id || !ch.secret_configured"
            @click="runTest(ch)">{{ testingId === ch.id ? $t('nm.testing') : $t('nm.testBtn') }}</button>
          <button type="button" @click="openEdit(ch)">{{ $t('common.edit') }}</button>
          <button type="button" class="is-danger" @click="confirmDelete(ch)">{{ $t('common.delete') }}</button>
        </div>
      </article>
    </div>
    <div v-else class="cm-empty">{{ $t('settings.nmEmpty') }}</div>
  </ObsPanel>

  <Teleport to="body">
    <div v-if="editorOpen" class="cm-overlay" :data-state="editorClosing ? 'closed' : 'open'" @click.self="discardEditor">
      <section
        ref="editorDialog"
        class="cm-dialog"
        :data-state="editorClosing ? 'closed' : 'open'"
        role="dialog"
        aria-modal="true"
        aria-labelledby="nm-title"
        tabindex="-1"
        @keydown="onEditorKeydown"
      >
        <header class="cm-dialog-head">
          <div>
            <span class="cm-eyebrow">{{ $t('nm.eyebrow') }}</span>
            <h2 id="nm-title">{{ editingId ? $t('nm.editTitle') : $t('nm.addTitle') }}</h2>
          </div>
          <button type="button" :aria-label="$t('nm.closeEditor')" :disabled="saving"
            @click="discardEditor">{{ $t('common.close') }}</button>
        </header>

        <form class="cm-form" @submit.prevent="save">
          <fieldset :disabled="saving">
            <legend>{{ $t('nm.basic') }}</legend>
            <div class="cm-fields">
              <label>{{ $t('nm.channelId') }}
                <input v-model="form.id" :disabled="!!editingId" required maxlength="64"
                  autocomplete="off" placeholder="nightshift">
              </label>
              <label>{{ $t('nm.channelName') }}
                <input v-model="form.name" required maxlength="120" :placeholder="$t('nm.namePh')">
              </label>
              <label class="cm-check">
                <input v-model="form.enabled" type="checkbox">
                {{ $t('nm.enableChannel') }}
              </label>
            </div>
          </fieldset>

          <fieldset :disabled="saving">
            <legend>{{ $t('nm.destination') }}</legend>
            <div class="cm-fields">
              <label class="cm-wide">{{ $t('nm.webhookUrl') }}
                <input v-model="form.url" type="password" autocomplete="new-password"
                  :required="!editingId"
                  :placeholder="editingSecretConfigured ? $t('nm.urlSaved') : $t('nm.urlPh')">
              </label>
              <label class="cm-wide">{{ $t('nm.headers') }}
                <textarea v-model="form.headers" rows="2"
                  :placeholder="editingSecretConfigured ? $t('nm.headersSaved') : 'X-Api-Key=…'" />
              </label>
              <p class="cm-note cm-wide">{{ $t('nm.secretNote') }}</p>
            </div>
          </fieldset>

          <fieldset :disabled="saving">
            <legend>{{ $t('nm.routing') }}</legend>
            <div class="cm-fields">
              <label>{{ $t('nm.minLevel') }}
                <select v-model="form.min_level">
                  <option value="critical">{{ $t('nm.levelCritical') }}</option>
                  <option value="warn">{{ $t('nm.levelWarn') }}</option>
                </select>
              </label>
              <label>{{ $t('nm.timeout') }}
                <input v-model="form.timeout_s" type="number" min="1" max="30" step="1">
              </label>
              <label>{{ $t('nm.cooldown') }}
                <input v-model="form.cooldown_s" type="number" min="0" max="86400" step="1">
              </label>
              <div class="cm-wide nm-group">
                <span class="nm-group-label">{{ $t('nm.assetsLabel') }}</span>
                <div class="nm-chips">
                  <button v-for="a in assetOptions" :key="a.id" type="button"
                    :class="['nm-chip', { 'is-on': form.assets.includes(a.id) }]"
                    :aria-pressed="form.assets.includes(a.id)"
                    @click="toggleIn(form.assets, a.id)">{{ a.name }}</button>
                  <span v-if="!assetOptions.length" class="cm-detail">{{ $t('nm.assetsNone') }}</span>
                </div>
                <span class="cm-detail">{{ $t('nm.assetsHint') }}</span>
              </div>
              <div class="cm-wide nm-group">
                <span class="nm-group-label">{{ $t('nm.subjectsLabel') }}</span>
                <div class="nm-chips">
                  <button v-for="s in SUBJECTS" :key="s" type="button"
                    :class="['nm-chip', { 'is-on': form.subjects.includes(s) }]"
                    :aria-pressed="form.subjects.includes(s)"
                    @click="toggleIn(form.subjects, s)">{{ s }}</button>
                </div>
                <span class="cm-detail">{{ $t('nm.subjectsHint') }}</span>
              </div>
            </div>
          </fieldset>

          <fieldset :disabled="saving">
            <legend>{{ $t('nm.templateLegend') }}</legend>
            <div class="cm-fields">
              <label class="cm-wide">{{ $t('nm.template') }}
                <textarea v-model="form.template" rows="4" class="nm-mono"
                  :placeholder="TEMPLATE_PLACEHOLDER" maxlength="8192" />
              </label>
              <p class="cm-note cm-wide">{{ $t('nm.templateNote') }}</p>
            </div>
          </fieldset>

          <p v-if="formError" class="cm-error">{{ formError }}</p>

          <footer class="cm-dialog-foot">
            <span class="cm-spacer" />
            <button type="button" class="cm-secondary" :disabled="saving"
              @click="discardEditor">{{ $t('common.cancel') }}</button>
            <button type="submit" class="cm-primary" :disabled="saving">
              {{ saving ? $t('asset.saving') : $t('nm.save') }}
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
        aria-labelledby="nm-delete-title"
        tabindex="-1"
        @keydown="onDeleteKeydown"
      >
        <header class="cm-dialog-head">
          <div>
            <span class="cm-eyebrow">{{ $t('nm.eyebrow') }}</span>
            <h2 id="nm-delete-title">{{ $t('nm.deleteTitle') }}</h2>
          </div>
          <button type="button" :aria-label="$t('nm.closeDelete')" :disabled="deleting"
            @click="closeDelete">{{ $t('common.close') }}</button>
        </header>
        <p>{{ $t('nm.deleteLine1') }} <strong>{{ deleteTarget.name }}</strong> ({{ deleteTarget.id }}){{ $t('nm.deleteLine2') }}</p>
        <p v-if="formError" class="cm-error">{{ formError }}</p>
        <footer class="cm-dialog-foot">
          <button type="button" class="cm-secondary" :disabled="deleting"
            @click="closeDelete">{{ $t('common.cancel') }}</button>
          <button type="button" class="cm-danger" :disabled="deleting"
            @click="deleteChannel">{{ deleting ? $t('nm.deleting') : $t('nm.deleteFinal') }}</button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
/* panel chrome reuses the ConfigurationManager visual language (cm-*); only
   notification-specific deltas live here */
.cm-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 10px 14px; border-bottom: 1px solid var(--line); }
.cm-note { margin: 0; color: var(--tx-dim); font-size: var(--fs-body); line-height: 1.55; }
.cm-warning { margin: 10px 14px; padding: 9px 11px; border: 1px solid var(--warn);
  color: var(--warn); font-size: var(--fs-body); line-height: 1.5; }
.cm-error { margin: 8px 0; color: var(--crit); font-size: var(--fs-body); line-height: 1.5; }
.nm-pad { margin: 8px 14px; }
.cm-list { display: flex; flex-direction: column; gap: 8px; padding: 10px; }
.cm-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(100px, auto) auto;
  align-items: center; gap: 14px; padding: 11px 14px; border-radius: var(--r-m);
  background: var(--bg2); box-shadow: var(--shadow-xs); transition: var(--motion); }
.cm-row:hover { box-shadow: var(--shadow-sm); border-color: var(--line-soft); }
.cm-identity, .cm-state { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; min-width: 0; }
.cm-identity strong { color: var(--tx-hi); font-size: 12px; }
.cm-mono, .cm-detail { color: var(--tx-dim); font: var(--fs-meta) var(--font-mono); }
.cm-detail { font-family: var(--font-sans); }
.cm-badge { border: 1px solid var(--line-2); border-radius: var(--r-pill); padding: 2px 9px; font-size: var(--fs-meta); }
.cm-badge.is-on { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 40%, var(--line)); }
.cm-badge.is-off { color: var(--tx-dim); }
.nm-toggle { background: var(--bg2); cursor: pointer; min-height: 26px; transition: var(--motion); }
.nm-toggle:hover { border-color: var(--cyan-dim); }
.nm-unset { color: var(--warn); }
.nm-last-ok { color: var(--ok); }
.nm-last-bad { color: var(--warn); }
.cm-actions { display: flex; justify-content: flex-end; gap: 6px; }
.cm-actions button, .cm-dialog-head > button {
  min-height: 34px; padding: 5px 12px; border: 1px solid var(--line-2);
  border-radius: var(--r-pill); background: var(--bg2); color: var(--tx); cursor: pointer; font-size: var(--fs-body);
  transition: var(--motion);
}
.cm-actions button:hover:not(:disabled), .cm-dialog-head > button:hover { border-color: var(--cyan-dim); color: var(--tx-hi); }
.cm-actions button:disabled { opacity: .48; cursor: not-allowed; }
.cm-actions .is-danger { color: var(--crit); }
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
.cm-primary:disabled, .cm-secondary:disabled, .cm-danger:disabled { opacity: .48; cursor: not-allowed; transform: none; }
/* overlay + dialog: OPAQUE surfaces, no backdrop-filter — two stacked blur
   layers re-sample the whole page on every keystroke/scroll and crater the
   frame rate on software-composited machines (same fix as ConfigurationManager). */
.cm-overlay { position: fixed; inset: 0; z-index: 100; display: grid; place-items: center;
  padding: 14px; background: rgba(2, 5, 10, 0.72);
  animation: cm-ov-in var(--dur-2) var(--ease-out); }
@keyframes cm-ov-in { from { opacity: 0; } to { opacity: 1; } }
.cm-overlay[data-state="closed"] { animation: cm-ov-out var(--dur-2) var(--ease-out) forwards; pointer-events: none; }
@keyframes cm-ov-out { from { opacity: 1; } to { opacity: 0; } }
.cm-dialog { width: min(680px, 100%); max-height: min(90vh, 900px); display: flex; flex-direction: column;
  overflow: hidden; border: 1px solid var(--line-2); border-radius: var(--r-xl);
  background: linear-gradient(180deg, var(--bg2), var(--bg1));
  box-shadow: var(--shadow-lg);
  animation: cm-in var(--dur-3) var(--ease-spring); }
@keyframes cm-in { from { opacity: 0; transform: translateY(16px) scale(0.98); }
  to { opacity: 1; transform: none; } }
.cm-dialog[data-state="closed"] { animation: cm-out var(--dur-2) var(--ease-out) forwards; }
@keyframes cm-out { from { opacity: 1; transform: none; }
  to { opacity: 0; transform: translateY(8px) scale(0.985); } }
.cm-delete { width: min(520px, 100%); padding-bottom: 6px; }
.cm-dialog-head { display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 14px 18px; border-bottom: 1px solid var(--line-soft); }
.cm-eyebrow { color: var(--tx-dim); font-size: var(--fs-eyebrow); letter-spacing: .12em; }
.cm-dialog-head h2 { margin: 3px 0 0; color: var(--tx-hi); font-size: 17px; font-weight: 600; }
.cm-form { overflow: auto; padding: 12px 18px 16px; }
.cm-form fieldset { margin: 0 0 14px; padding: 12px; border: 1px solid var(--line); min-width: 0;
  border-radius: var(--r-m); background: linear-gradient(180deg, rgba(255, 255, 255, 0.015), transparent); }
.cm-form legend { padding: 0 6px; color: var(--cyan); font-size: var(--fs-body); }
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
.cm-fields textarea.nm-mono { font-family: var(--font-mono); }
.cm-fields input:focus-visible, .cm-fields textarea:focus-visible, .cm-fields select:focus-visible {
  outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.cm-fields input:disabled { opacity: .55; }
.cm-fields .cm-wide { grid-column: 1 / -1; }
.cm-fields .cm-check { flex-direction: row; align-items: center; gap: 8px; min-height: 36px; }
.cm-check input { width: 16px; min-height: 16px; accent-color: var(--cyan); }
.nm-group { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
.nm-group-label { color: var(--tx-dim); font-size: var(--fs-body); }
.nm-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.nm-chip { min-height: 30px; padding: 4px 12px; border: 1px solid var(--line-2);
  border-radius: var(--r-pill); background: var(--bg1); color: var(--tx-dim);
  cursor: pointer; font-size: var(--fs-meta); transition: var(--motion); }
.nm-chip:hover { border-color: var(--cyan-dim); color: var(--tx-hi); }
.nm-chip.is-on { border-color: var(--cyan-dim); color: var(--cyan);
  background: color-mix(in srgb, var(--cyan) 8%, var(--bg1)); }
.cm-dialog-foot {
  position: sticky; bottom: 0; display: flex; align-items: center; gap: 8px;
  padding-top: 12px; border-top: 1px solid var(--line);
  /* match the dialog surface's bottom stop (--bg1) — same reasoning as
     ConfigurationManager's foot */
  background: linear-gradient(180deg, rgba(8, 15, 26, 0), var(--bg1) 40%);
}
.cm-spacer { flex: 1; }
.cm-delete > p { margin: 12px 18px 0; color: var(--tx); font-size: 12px; line-height: 1.6; }
.cm-delete > .cm-error { margin: 10px 18px 0; }
.cm-delete .cm-dialog-foot { padding: 14px 18px 8px; justify-content: flex-end; }
@media (max-width: 620px) {
  .cm-toolbar { align-items: flex-start; flex-direction: column; }
  .cm-row { grid-template-columns: minmax(0, 1fr) auto; gap: 8px; }
  .cm-state { grid-column: 1; }
  .cm-actions { grid-column: 2; grid-row: 1 / span 2; flex-direction: column; }
  .cm-overlay { padding: 8px; }
  .cm-dialog { max-height: 94vh; }
  .cm-dialog-head, .cm-form { padding-left: 12px; padding-right: 12px; }
  .cm-form fieldset { padding: 9px; }
  .cm-fields { grid-template-columns: minmax(0, 1fr); }
  .cm-fields .cm-wide { grid-column: auto; }
  .cm-dialog-foot { flex-wrap: wrap; }
  .cm-spacer { display: none; }
}
</style>