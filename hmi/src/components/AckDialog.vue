<script setup lang="ts">
// AckDialog — the acknowledge dialog (spec §5.3, Reka AlertDialog): alert
// details + 处理备注 textarea (1–2000 chars) + confirm. The backend records
// the note as feedback (router_runlog.py ack_alert: state.feedback.record
// "【告警处理】…"), so the copy says so honestly.
//
// props.alert === null closes; emit confirmed after a successful ack so the
// parent refreshes its rows. Bulk modes are hosted by the same dialog via
// props.assets (asset ids to sweep) or props.fleet.
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogOverlay, AlertDialogPortal, AlertDialogRoot, AlertDialogTitle } from 'reka-ui'
import { fmtTs } from '../utils/fmt'
import { loadOperator, saveOperator, cleanOperator, OPERATOR_MAX } from '../utils/operator'
import { useRuntime, type AlertRec } from '../stores/runtime'
import { toast } from '../stores/toast'
import { stateMeta, stateLabel, selfMeta, type AssetState } from '../theme/meta'
import { i18n } from '../i18n'
import { apiMsg } from '../i18n/apiMsg'
import { localizeConditionText } from '../copy'
import { ackDialogTargetKey } from './ackDraft'

const props = defineProps<{
  alert: AlertRec | null
  /** bulk: ack these asset ids (subject filter applies at the API) */
  assets?: string[]
  /** bulk: fleet-wide sweep */
  fleet?: boolean
  /** bulk: only acknowledge this subject (warn/critical/offline/stale) */
  subject?: string
}>()

const emit = defineEmits<{ (e: 'close'): void; (e: 'confirmed'): void }>()

const rt = useRuntime()

const open = computed(() => props.alert !== null || !!props.assets?.length || !!props.fleet)

const isBulk = computed(() => !(props.alert ?? lastAlert.value))
const bulkName = computed(() => {
  const fleet = props.fleet || lastFleet.value
  const assets = props.assets ?? lastAssets.value
  return fleet ? i18n.global.t('ack.fleetScope') : (assets?.length === 1
    ? (rt.assetById(assets[0])?.name || assets[0])
    : i18n.global.t('ack.nAssets', { n: assets?.length || 0 }))
})

// -------------------------------------------------------------- note input --
const note = ref('')
const sending = ref(false)
const NOTE_MAX = 2000

// operator signature — REQUIRED on the HMI (shift-crew attribution: whose
// ack is this?). Prefilled from localStorage so one entry lasts a shift;
// a handover edits it once. The API enforces the same acknowledgement contract.
const operator = ref(loadOperator())
const operatorClean = computed(() => cleanOperator(operator.value))
const operatorError = computed(() =>
  operatorClean.value ? '' : i18n.global.t('ack.operatorRequired'))

const noteError = computed(() => {
  const n = note.value.trim()
  if (n.length > NOTE_MAX) return i18n.global.t('ack.noteTooLong', { max: NOTE_MAX })
  if (n.length > 0 && n.length < 1) return i18n.global.t('ack.noteTooShort')
  return ''
})

// Reset only when the dialog opens or its actual target changes. In particular,
// an equivalent [assetId] prop recreated by a parent telemetry render must not
// erase a note while the operator is typing it.
const targetKey = computed(() => ackDialogTargetKey(
  props.alert, props.assets, !!props.fleet, props.subject,
))
watch([open, targetKey], ([isOpen, target], [wasOpen, previousTarget]) => {
  if (isOpen && (!wasOpen || target !== previousTarget)) {
    note.value = ''
    operator.value = loadOperator()
  }
}, { immediate: true })

// ------------------------------------------------------------- exit phase --
// The parent clears the target props on close; without a hold the portal
// would unmount before Reka's data-state="closed" animations can play. Keep
// rendering for --dur-2 (same pattern as QaDrawer) and freeze the last
// target so the fading dialog still shows its content.
const EXIT_MS = 240
const rendered = ref(open.value)
const closing = ref(false)
let exitTimer = 0
const lastAlert = ref<AlertRec | null>(null)
const lastAssets = ref<string[] | undefined>(undefined)
const lastFleet = ref(false)
watch(open, (v) => {
  if (v) {
    lastAlert.value = props.alert
    lastAssets.value = props.assets
    lastFleet.value = !!props.fleet
  }
}, { immediate: true })
const shownAlert = computed(() => props.alert ?? lastAlert.value)
watch(open, (v) => {
  window.clearTimeout(exitTimer)
  if (v) {
    closing.value = false
    rendered.value = true
  } else if (rendered.value) {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      rendered.value = false
      return
    }
    closing.value = true
    exitTimer = window.setTimeout(() => {
      closing.value = false
      rendered.value = false
    }, EXIT_MS)
  }
})
onBeforeUnmount(() => window.clearTimeout(exitTimer))

// --------------------------------------------------------------- rendering --
function subjectKey(a: AlertRec): string {
  const s = a.subject || a.state || ''
  return s === 'crit' ? 'critical' : s
}
function levelColor(a: AlertRec): string {
  const s = subjectKey(a)
  if (s === 'self') return selfMeta.color
  return (stateMeta as Record<string, { color: string }>)[s]?.color
    || (stateMeta as Record<string, { color: string }>)[a.overall_level || '']?.color
    || (stateMeta as Record<string, { color: string }>).unknown.color
}
function levelLabel(a: AlertRec): string {
  const s = subjectKey(a)
  if (s === 'self') return i18n.global.t(selfMeta.labelKey)
  return s ? stateLabel(s as AssetState) : i18n.global.t('alerts.fallbackSubject')
}
function displayHeadline(a: AlertRec): string {
  return localizeConditionText(a.headline || a.reason)
}
// fmtTs comes from ../utils/fmt (identical epoch formatting)

// ------------------------------------------------------------------- ack --
// ALL ack paths go through the runtime store — a successful ack must update
// rt.alerts locally (rows, severity chips, badges), not just the server ledger.
// The bulk paths used to be bare api calls: the server rewrote the ledger but
// the store never updated, so the table kept showing acknowledged alerts until
// a page refresh (Alerts center "全场确认 didn't clear anything" bug).
async function confirm(): Promise<void> {
  if (sending.value) return
  const op = operatorClean.value
  if (!op) return  // signature is mandatory on the HMI path
  sending.value = true
  try {
    const n = note.value.trim()
    if (props.alert) {
      await rt.acknowledge(props.alert.asset_id, props.alert.ts, n, op)
      toast(n ? i18n.global.t('ack.okWithNote') : i18n.global.t('ack.ok'))
    } else if (props.fleet) {
      // honor the active severity filter — a fleet sweep must never silently
      // widen beyond what the operator is looking at
      const total = await rt.acknowledgeFleet(props.subject || null, n, op)
      toast(i18n.global.t('ack.fleetOk', { total, note: n ? i18n.global.t('ack.noteRecorded') : '' }))
    } else {
      // bulk-ack the filtered assets (subject filter applies at the API)
      const total = await rt.acknowledgeMany(props.assets || [], props.subject || null, n, op)
      toast(i18n.global.t('ack.bulkOk', { total, note: n ? i18n.global.t('ack.noteRecorded') : '' }))
    }
    saveOperator(op)  // remember for the rest of the shift
    emit('confirmed')
    emit('close')
  } catch (e) {
    toast(i18n.global.t('errors.ackFailed', { msg: apiMsg(e) }), 'crit')
  } finally {
    sending.value = false
  }
}
</script>

<template>
  <AlertDialogRoot :open="open" @update:open="(v: boolean) => { if (!v) emit('close') }">
    <AlertDialogPortal v-if="rendered">
      <AlertDialogOverlay class="ad-ov" :data-state="closing ? 'closed' : 'open'" />
      <AlertDialogContent class="ad" :data-state="closing ? 'closed' : 'open'" :aria-describedby="undefined">
        <AlertDialogTitle class="ad-title">
          {{ isBulk ? $t('ack.bulkTitle', { name: bulkName }) : $t('ack.title') }}
        </AlertDialogTitle>
        <AlertDialogDescription class="ad-desc">
          {{ isBulk
            ? $t('ack.bulkBody')
            : $t('ack.body') }}
        </AlertDialogDescription>

        <!-- single-ack: the alert's own details (frozen copy during exit) -->
        <div v-if="shownAlert" class="ad-detail" :style="{ borderLeftColor: levelColor(shownAlert) }">
          <div class="ad-row">
            <span class="ad-k">{{ $t("ack.level") }}</span>
            <span class="ad-v" :style="{ color: levelColor(shownAlert) }">{{ levelLabel(shownAlert) }}</span>
            <span class="ad-k">{{ $t("navTitles.asset") }}</span>
            <span class="ad-v mono">{{ rt.assetById(shownAlert.asset_id)?.name || shownAlert.asset_id }}</span>
          </div>
          <div class="ad-row">
            <span class="ad-k">{{ $t("ack.firstSeen") }}</span>
            <span class="ad-v mono">{{ fmtTs(shownAlert.ts) }}</span>
          </div>
          <p class="ad-headline">{{ displayHeadline(shownAlert) || '—' }}</p>
          <p v-if="shownAlert.reason && shownAlert.headline" class="ad-reason">{{ shownAlert.reason }}</p>
        </div>

        <label class="ad-op-label">
          <span class="ad-k">{{ $t("ack.operatorLabel") }} <span class="ad-opt">{{ $t("ack.operatorHint") }}</span></span>
          <input
            v-model="operator"
            type="text"
            class="ad-op"
            :maxlength="OPERATOR_MAX"
            :placeholder="$t('ack.operatorPlaceholder')"
            autocomplete="off"
          />
          <span v-if="operatorError" class="ad-note-foot ad-note-err">{{ operatorError }}</span>
        </label>

        <label class="ad-note-label">
          <span class="ad-k">{{ $t("ack.noteLabel") }} <span class="ad-opt">{{ $t("ack.noteHint") }}</span></span>
          <textarea
            v-model="note"
            class="ad-note"
            rows="3"
            :maxlength="NOTE_MAX + 50"
            :placeholder="$t('ack.notePlaceholder')"
          />
          <span class="ad-note-foot mono" :class="{ 'ad-note-err': noteError }">
            {{ noteError || `${note.trim().length} / ${NOTE_MAX}` }}
          </span>
        </label>

        <div class="ad-actions">
          <AlertDialogCancel as-child>
            <button type="button" class="ad-btn" :disabled="sending" @click="emit('close')">{{ $t('common.cancel') }}</button>
          </AlertDialogCancel>
          <button
            type="button"
            class="ad-btn ad-btn-primary"
            :disabled="sending || !!noteError || !operatorClean"
            @click="confirm"
          >{{ sending ? $t('overview.acking') : $t('common.confirm') }}</button>
        </div>
      </AlertDialogContent>
    </AlertDialogPortal>
  </AlertDialogRoot>
</template>

<style scoped>
.ad { position: fixed; top: 50%; left: 50%; transform: translate(-50%, -50%);
  width: 480px; max-width: calc(100vw - 32px);
  background: var(--glass-strong); backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px);
  border: 1px solid var(--line-2); border-radius: var(--r-xl); padding: 20px;
  z-index: 80; outline: none; display: flex; flex-direction: column; gap: 10px;
  box-shadow: var(--shadow-lg);
  animation: ad-in var(--dur-3) var(--ease-spring); }
@keyframes ad-in { from { opacity: 0; transform: translate(-50%, -50%) scale(0.96); }
  to { opacity: 1; transform: translate(-50%, -50%) scale(1); } }
.ad[data-state="closed"] { animation: ad-out var(--dur-2) var(--ease-out) forwards; }
@keyframes ad-out { from { opacity: 1; transform: translate(-50%, -50%) scale(1); }
  to { opacity: 0; transform: translate(-50%, -50%) scale(0.97); } }
.ad-title { margin: 0; font-size: 14px; font-weight: 600; color: var(--tx-hi); }
.ad-desc { margin: 0; font-size: var(--fs-body); color: var(--tx-dim); line-height: 1.5; }

.ad-detail { border-left: 2px solid var(--warn); background: var(--bg2);
  border-radius: var(--r-m); padding: 10px 12px; display: flex;
  flex-direction: column; gap: 6px; box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.03); }
.ad-row { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
.ad-k { font-size: var(--fs-meta); letter-spacing: .06em; color: var(--tx-dim); }
.ad-opt { letter-spacing: 0; text-transform: none; }
.ad-v { font-size: 12px; color: var(--tx-hi); }
.ad-headline { margin: 2px 0 0; font-size: 12.5px; color: var(--tx-hi); line-height: 1.5; }
.ad-reason { margin: 0; font-size: var(--fs-body); color: var(--tx-dim); line-height: 1.5; }

.ad-note-label { display: flex; flex-direction: column; gap: 5px; }
.ad-op-label { display: flex; flex-direction: column; gap: 5px; }
.ad-op { width: 100%; background: var(--bg2); border: 1px solid var(--line-2);
  border-radius: var(--r-m); color: var(--tx-hi); font-size: 12px;
  font-family: inherit; padding: 8px 12px;
  box-shadow: inset 0 1px 2px rgba(2, 6, 12, 0.35);
  transition: border-color .15s var(--ease-out), box-shadow .2s var(--ease-out); }
.ad-op:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.ad-note { width: 100%; background: var(--bg2); border: 1px solid var(--line-2);
  border-radius: var(--r-m); color: var(--tx-hi); font-size: 12px;
  font-family: inherit; padding: 9px 12px; resize: vertical; min-height: 56px;
  box-shadow: inset 0 1px 2px rgba(2, 6, 12, 0.35);
  transition: border-color .15s var(--ease-out), box-shadow .2s var(--ease-out); }
.ad-note:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.ad-note-foot { font-size: var(--fs-meta); color: var(--tx-dim); }
.ad-note-err { color: var(--warn); }

.ad-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 2px; }
.ad-btn { border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 7px 16px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; transition: var(--motion); }
.ad-btn:hover:not(:disabled) { border-color: var(--cyan-dim); color: var(--tx-hi); }
.ad-btn:active:not(:disabled) { transform: scale(0.96); }
.ad-btn:disabled { opacity: .5; cursor: default; transform: none; }
.ad-btn-primary { color: var(--cyan); }
.ad-btn-primary:hover:not(:disabled) { color: var(--cyan); }

@media (prefers-reduced-motion: reduce) {
  .ad, .ad-ov { animation: none !important; }
}
</style>

<style>
/* overlay lives in the portal — soft dim + light blur for glass depth */
.ad-ov { position: fixed; inset: 0; background: rgba(2, 5, 10, 0.55);
  backdrop-filter: blur(4px); -webkit-backdrop-filter: blur(4px);
  z-index: 79; animation: ad-ov-in var(--dur-2) var(--ease-out); }
@keyframes ad-ov-in { from { opacity: 0; } to { opacity: 1; } }
.ad-ov[data-state="closed"] { animation: ad-ov-out var(--dur-1) var(--ease-out) forwards; }
@keyframes ad-ov-out { from { opacity: 1; } to { opacity: 0; } }
</style>
