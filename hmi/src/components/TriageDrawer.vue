<script setup lang="ts">
// TriageDrawer — the 快速定位 card (spec 2026-12-29): "where do I look first?"
// for one alert. Right-side Reka Dialog drawer (QaDrawer pattern, EXIT_MS
// hold so the exit animation can play). Content contract:
//   * deterministic facts FIRST — ranked candidates with band citations,
//     chronic-fact chips (本周第 N 次 / 间隔缩短 / 漂移), data self-evidence;
//   * past handling experience (ack notes / feedback) as quoted blocks;
//   * the LLM interpretation on top (markdown); a provider outage degrades
//     to the fact card with a low-confidence badge, a gate refusal renders
//     a refusal card (the model was never called);
//   * zero-burden useful/not-useful vote at the foot (signature optional).
import { DialogPortal, DialogRoot, DialogContent, DialogOverlay, DialogTitle,
  DialogDescription, DialogClose } from 'reka-ui'
import { Crosshair, RefreshCw, ThumbsDown, ThumbsUp, X } from '@lucide/vue'
import { computed, defineAsyncComponent, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { fetchTriage, voteTriage, type TriageCard } from '../api'
import { i18n } from '../i18n'
import { apiMsg } from '../i18n/apiMsg'
import { toast } from '../stores/toast'
import { useRuntime } from '../stores/runtime'
import { fmtTs, fmtIso } from '../utils/fmt'
import { loadOperator } from '../utils/operator'
import { createRequestSequence } from '../utils/requestSequence'
import {
  candidateBandEdges, driftsForCandidates, intervalTrendKey, recurrenceFor,
  recoveryFor, triageLevelLabelKey, triageSubjectColor, triageSubjectLabelKey,
} from '../utils/triage'
import { localizeConditionText } from '../copy'

const MarkdownView = defineAsyncComponent(() => import('./MarkdownView.vue'))

const props = defineProps<{
  open: boolean
  assetId: string
  alertTs?: number
  headline?: string
}>()

const emit = defineEmits<{ (e: 'close'): void }>()

const rt = useRuntime()
const { locale } = useI18n()

// ------------------------------------------------------------- exit phase --
// Same hold as QaDrawer/AckDialog: the parent clears the target on close;
// keep rendering through --dur-2 so Reka's closed-state animation can play.
const EXIT_MS = 240
const rendered = ref(props.open)
let exitTimer = 0
const exitMs = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : EXIT_MS
watch(() => props.open, (open) => {
  window.clearTimeout(exitTimer)
  if (open) {
    rendered.value = true
  } else if (rendered.value) {
    exitTimer = window.setTimeout(() => { rendered.value = false }, exitMs)
  }
})
onBeforeUnmount(() => window.clearTimeout(exitTimer))

// ------------------------------------------------------------------ fetch --
const card = ref<TriageCard | null>(null)
const loading = ref(false)
const errorText = ref('')
const gateRefused = ref(false)
const seq = createRequestSequence()

async function load(): Promise<void> {
  const ticket = seq.next()
  loading.value = true
  errorText.value = ''
  gateRefused.value = false
  try {
    const lang = locale.value.startsWith('zh') ? 'zh' : 'en'
    const r = await fetchTriage(props.assetId, props.alertTs, lang)
    if (!seq.isCurrent(ticket)) return
    card.value = r
  } catch (e: any) {
    if (!seq.isCurrent(ticket)) return
    const code = String(e?.message || e)
    if (code.includes('no_fresh_snapshot') || code.includes('prompt_too_large')) {
      gateRefused.value = true
      errorText.value = ''
    } else {
      errorText.value = apiMsg(e)
    }
  } finally {
    if (seq.isCurrent(ticket)) loading.value = false
  }
}

// ------------------------------------------------------------------- vote --
// (declared BEFORE the immediate open/target watcher below — an immediate
// watch callback runs during setup, so resetting `voted` there while the ref
// is still in its TDZ crashes the drawer: "Cannot access before initialization")
const voted = ref<'' | 'useful' | 'not_useful'>('')
const voting = ref(false)

// (re)load when the drawer opens or its target changes — not on every
// telemetry tick (the parent may recreate equivalent props each render).
const targetKey = computed(() => `${props.assetId}:${props.alertTs ?? ''}`)
watch([() => props.open, targetKey], ([open, key], [wasOpen, prevKey]) => {
  if (open && (!wasOpen || key !== prevKey)) {
    card.value = null
    voted.value = ''
    void load()
  }
}, { immediate: true })

async function vote(verdict: 'useful' | 'not_useful'): Promise<void> {
  if (voting.value || voted.value) return
  voting.value = true
  try {
    await voteTriage(props.assetId, verdict, props.alertTs, loadOperator())
    voted.value = verdict
    toast(i18n.global.t('triage.voteOk'))
  } catch (e) {
    toast(i18n.global.t('triage.voteFailed', { msg: apiMsg(e) }), 'warn')
  } finally {
    voting.value = false
  }
}

// -------------------------------------------------------------- rendering --
const assetName = computed(() => rt.assetById(props.assetId)?.name || props.assetId)
const subject = computed(() => card.value?.subject || '')
const recurrence = computed(() => recurrenceFor(card.value?.chronic ?? null, subject.value))
const recovery = computed(() => recoveryFor(card.value?.chronic ?? null, subject.value))
const drifts = computed(() => driftsForCandidates(card.value?.chronic ?? null, card.value?.candidates ?? []))
const intervalKey = computed(() => recurrence.value ? intervalTrendKey(recurrence.value.interval_trend) : null)
const displayHeadline = computed(() => localizeConditionText(props.headline || ''))
</script>

<template>
  <DialogRoot :open="props.open" @update:open="(open: boolean) => { if (!open) emit('close') }">
    <DialogPortal v-if="rendered">
      <DialogOverlay class="td-ov" />
      <DialogContent class="td-panel" :aria-describedby="undefined" @escape-key-down="emit('close')">
        <header class="td-head">
          <div class="td-titles">
            <span class="eyebrow">{{ $t('triage.eyebrow') }}</span>
            <DialogTitle class="td-title">{{ assetName }}</DialogTitle>
            <DialogDescription class="td-desc">
              {{ displayHeadline || $t('triage.desc') }}
            </DialogDescription>
          </div>
          <div class="td-actions">
            <button
              type="button" class="td-x" :aria-label="$t('triage.refresh')"
              :disabled="loading" @click="load"
            >
              <RefreshCw :size="15" :stroke-width="1.5" :class="{ 'td-spin': loading }" />
            </button>
            <DialogClose class="td-x" :aria-label="$t('triage.close')">
              <X :size="16" :stroke-width="1.5" />
            </DialogClose>
          </div>
        </header>

        <div class="td-body">
          <!-- loading -->
          <div v-if="loading && !card" class="td-state">
            <RefreshCw :size="18" :stroke-width="1.5" class="td-spin" />
            <span>{{ $t('triage.loading') }}</span>
          </div>

          <!-- gate refusal: the model was never called -->
          <div v-else-if="gateRefused" class="td-state td-refused">
            <Crosshair :size="18" :stroke-width="1.5" />
            <span class="td-state-title">{{ $t('triage.refusedTitle') }}</span>
            <span class="td-state-hint">{{ $t('triage.refusedHint') }}</span>
          </div>

          <!-- unexpected failure -->
          <div v-else-if="errorText" class="td-state td-refused">
            <span class="td-state-title">{{ $t('triage.failed') }}</span>
            <span class="td-state-hint mono">{{ errorText }}</span>
          </div>

          <template v-else-if="card">
            <!-- chronic-fact chips: facts, not predictions -->
            <div v-if="recurrence || drifts.length" class="td-chips">
              <span v-if="recurrence" class="td-chip mono">
                {{ $t('triage.weekCount', { n: recurrence.count_7d }) }}
              </span>
              <span v-if="intervalKey" class="td-chip" :class="{ 'td-chip-warn': recurrence?.interval_trend === 'shortening' }">
                {{ $t(intervalKey) }}
              </span>
              <span v-for="d in drifts" :key="d.metric" class="td-chip mono">
                {{ $t(d.direction === 'rising' ? 'triage.driftRising' : 'triage.driftFalling',
                      { metric: d.metric, first: d.first, last: d.last, days: d.span_days }) }}
              </span>
            </div>

            <!-- ranked candidates (deterministic, always present) -->
            <section class="td-sec">
              <h3 class="td-sec-title">{{ $t('triage.causes') }}</h3>
              <p v-if="!card.candidates.length" class="td-empty">{{ $t('triage.noCandidates') }}</p>
              <ol v-else class="td-causes">
                <li
                  v-for="(c, i) in card.candidates" :key="c.metric || 'link'"
                  class="td-cause" :style="{ borderLeftColor: triageSubjectColor(c.level) }"
                >
                  <div class="td-cause-head">
                    <span class="td-rank mono">{{ i + 1 }}</span>
                    <span class="td-cause-name mono">{{ c.metric || $t('triage.dataLink') }}</span>
                    <span class="td-cause-level" :style="{ color: triageSubjectColor(c.level) }">
                      {{ $t(triageLevelLabelKey(c.level)) }}</span>
                  </div>
                  <div v-if="c.kind === 'data_link'" class="td-cause-reason">
                    {{ localizeConditionText(c.reason || '') || $t('triage.dataLinkHint') }}
                  </div>
                  <div v-else class="td-cause-nums mono">
                    <span v-if="c.mean !== null">{{ $t('triage.mean') }} {{ c.mean }}{{ c.unit }}</span>
                    <span v-if="c.max !== null">{{ $t('triage.max') }} {{ c.max }}{{ c.unit }}</span>
                    <span v-for="e in candidateBandEdges(c)" :key="e.key">
                      {{ $t('triage.bandEdge', { band: $t('triage.band.' + e.key), value: e.value }) }}
                    </span>
                  </div>
                  <div class="td-cause-ev mono">{{ $t('triage.window') }} {{ fmtIso(c.evidence.window_end) }}</div>
                </li>
              </ol>
            </section>

            <!-- data self-evidence: did it fall back last time? -->
            <section v-if="recovery && recovery.recovered !== null" class="td-sec">
              <h3 class="td-sec-title">{{ $t('triage.selfEvidence') }}</h3>
              <p class="td-recovery" :class="recovery.recovered ? 'td-recovery-ok' : 'td-recovery-no'">
                <template v-if="recovery.recovered">
                  {{ $t('triage.recovered', { n: recovery.recovery_windows, subject: $t(triageSubjectLabelKey(recovery.subject)) }) }}
                </template>
                <template v-else>{{ $t('triage.notRecovered') }}</template>
              </p>
            </section>

            <!-- past handling experience (zero-burden loop) -->
            <section class="td-sec">
              <h3 class="td-sec-title">{{ $t('triage.experience') }}</h3>
              <p v-if="!card.experience.length" class="td-empty">{{ $t('triage.noExperience') }}</p>
              <blockquote v-for="(x, i) in card.experience" :key="i" class="td-exp">
                <span class="td-exp-note">{{ x.note }}</span>
                <span class="td-exp-meta mono">
                  <span v-if="x.by">{{ x.by }}</span>
                  <span>{{ $t(x.source === 'ack' ? 'triage.fromAck' : 'triage.fromFeedback') }}</span>
                  <span v-if="x.ts">{{ fmtTs(x.ts) }}</span>
                </span>
              </blockquote>
            </section>

            <!-- LLM interpretation (degraded → low-confidence badge) -->
            <section v-if="card.content" class="td-sec">
              <h3 class="td-sec-title">
                {{ $t('triage.interpretation') }}
                <span v-if="card.degraded" class="td-degraded">{{ $t('triage.degraded') }}</span>
              </h3>
              <MarkdownView :source="card.content" />
              <div v-if="card.snapshot" class="td-prov mono">
                {{ $t('triage.basedOn') }} {{ fmtIso(card.snapshot.window_end) }}
                <span v-if="card.used_provider">· {{ card.used_provider }}</span>
              </div>
            </section>
          </template>
        </div>

        <!-- zero-burden vote: optional, no signature required -->
        <footer v-if="card" class="td-foot">
          <span class="td-foot-label">{{ $t('triage.voteQuestion') }}</span>
          <div class="td-vote">
            <button
              type="button" class="td-vote-btn" :class="{ 'td-vote-on': voted === 'useful' }"
              :disabled="voting || !!voted" @click="vote('useful')"
            >
              <ThumbsUp :size="14" :stroke-width="1.5" /> {{ $t('triage.useful') }}
            </button>
            <button
              type="button" class="td-vote-btn" :class="{ 'td-vote-on': voted === 'not_useful' }"
              :disabled="voting || !!voted" @click="vote('not_useful')"
            >
              <ThumbsDown :size="14" :stroke-width="1.5" /> {{ $t('triage.notUseful') }}
            </button>
          </div>
          <span v-if="voted" class="td-voted">{{ $t('triage.voteRecorded') }}</span>
        </footer>
      </DialogContent>
    </DialogPortal>
  </DialogRoot>
</template>

<style scoped>
.td-ov { position: fixed; inset: 0; background: rgba(2, 5, 10, 0.5);
  backdrop-filter: blur(4px); -webkit-backdrop-filter: blur(4px); z-index: 60;
  animation: td-ov-in var(--dur-3) var(--ease-out); }
@keyframes td-ov-in { from { opacity: 0; } to { opacity: 1; } }

.td-panel { position: fixed; top: 0; right: 0; bottom: 0; width: 440px;
  /* NOT 100vw: it includes the scrollbar lane reserved by html's
     scrollbar-gutter:stable — on narrow viewports the over-constrained
     right-anchored box then sticks out 10px past the LEFT edge (UAT finding).
     100% resolves against the layout viewport, which excludes the gutter. */
  max-width: 100%;
  display: flex; flex-direction: column;
  background: var(--glass-strong);
  backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px);
  border-left: 1px solid rgba(30, 53, 82, 0.6); outline: none; z-index: 61;
  box-shadow: -8px 0 40px rgba(2, 6, 12, 0.5);
  animation: td-in var(--dur-3) var(--ease-spring); }
@keyframes td-in { from { transform: translateX(48px); opacity: 0; }
  to { transform: none; opacity: 1; } }
@keyframes td-out { from { transform: none; opacity: 1; }
  to { transform: translateX(48px); opacity: 0; } }

.td-head { display: flex; align-items: flex-start; justify-content: space-between;
  gap: 10px; padding: 14px 16px; border-bottom: 1px solid var(--line-soft); flex-shrink: 0; }
.td-titles { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.td-title { margin: 0; font-size: 15px; font-weight: 600; color: var(--tx-hi);
  font-family: var(--font-mono); letter-spacing: 0.5px; }
.td-desc { font-size: var(--fs-body); color: var(--tx-dim); line-height: 1.5; }
.td-actions { display: flex; gap: 6px; flex-shrink: 0; }
.td-x { width: 34px; height: 34px; display: inline-flex; align-items: center;
  justify-content: center; border: 1px solid var(--line); border-radius: var(--r-pill);
  background: transparent; color: var(--tx-dim); cursor: pointer; padding: 0;
  transition: var(--motion); }
.td-x:hover { background: var(--bg2); color: var(--tx-hi); }
.td-x:active { transform: scale(0.94); }
.td-x:disabled { opacity: 0.5; cursor: default; }

.td-body { flex: 1; min-height: 0; overflow: hidden auto; padding: 14px 16px;
  display: flex; flex-direction: column; gap: 14px; }

.td-state { display: flex; flex-direction: column; align-items: center; gap: 8px;
  padding: 40px 16px; color: var(--tx-dim); text-align: center; }
.td-state-title { color: var(--tx-hi); font-size: var(--fs-emphasis); }
.td-state-hint { font-size: var(--fs-body); line-height: 1.6; max-width: 320px; }
.td-refused { color: var(--tx-dim); }

.td-spin { animation: td-rot 1s linear infinite; }
@keyframes td-rot { to { transform: rotate(360deg); } }

.td-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.td-chip { display: inline-flex; align-items: center; padding: 4px 10px;
  border: 1px solid var(--line); border-radius: var(--r-pill);
  background: var(--bg1); font-size: var(--fs-body); color: var(--tx-dim); }
.td-chip-warn { border-color: var(--warn); color: var(--warn); }

.td-sec { display: flex; flex-direction: column; gap: 8px; }
.td-sec-title { margin: 0; font-size: var(--fs-body); font-weight: 600;
  color: var(--tx-hi); display: flex; align-items: center; gap: 8px; }
.td-empty { margin: 0; font-size: var(--fs-body); color: var(--tx-dim); }

.td-causes { list-style: none; margin: 0; padding: 0; display: flex;
  flex-direction: column; gap: 8px; }
.td-cause { border: 1px solid var(--line); border-left: 3px solid var(--line-2);
  border-radius: var(--r-s); background: var(--bg1); padding: 10px 12px;
  display: flex; flex-direction: column; gap: 5px; }
.td-cause-head { display: flex; align-items: center; gap: 8px; }
.td-rank { width: 20px; height: 20px; display: inline-flex; align-items: center;
  justify-content: center; border-radius: 50%; background: var(--bg2);
  font-size: 12px; color: var(--tx-hi); flex-shrink: 0; }
.td-cause-name { font-size: var(--fs-emphasis); color: var(--tx-hi); }
.td-cause-level { font-size: var(--fs-body); margin-left: auto; }
.td-cause-nums { display: flex; flex-wrap: wrap; gap: 4px 14px;
  font-size: var(--fs-body); color: var(--tx-dim); }
.td-cause-reason { font-size: var(--fs-body); color: var(--tx-dim); line-height: 1.5; }
.td-cause-ev { font-size: 11px; color: var(--tx-dim); opacity: 0.8; }

.td-recovery { margin: 0; font-size: var(--fs-body); line-height: 1.6; }
.td-recovery-ok { color: var(--ok); }
.td-recovery-no { color: var(--warn); }

.td-exp { margin: 0; border-left: 3px solid var(--line-2); padding: 6px 12px;
  background: var(--bg1); border-radius: 0 var(--r-s) var(--r-s) 0;
  display: flex; flex-direction: column; gap: 4px; }
.td-exp-note { font-size: var(--fs-body); color: var(--tx-hi); line-height: 1.6; }
.td-exp-meta { display: flex; flex-wrap: wrap; gap: 10px; font-size: 11px;
  color: var(--tx-dim); }

.td-degraded { font-size: 11px; font-weight: 400; color: var(--warn);
  border: 1px solid var(--warn); border-radius: var(--r-pill);
  padding: 2px 8px; }
.td-prov { font-size: 11px; color: var(--tx-dim); margin-top: 6px; }

.td-foot { flex-shrink: 0; display: flex; align-items: center; gap: 10px;
  padding: 12px 16px; border-top: 1px solid var(--line-soft); flex-wrap: wrap; }
.td-foot-label { font-size: var(--fs-body); color: var(--tx-dim); }
.td-vote { display: flex; gap: 8px; }
.td-vote-btn { display: inline-flex; align-items: center; gap: 6px;
  padding: 6px 14px; border: 1px solid var(--line); border-radius: var(--r-pill);
  background: transparent; color: var(--tx-dim); cursor: pointer;
  font-size: var(--fs-body); transition: var(--motion); }
.td-vote-btn:hover:not(:disabled) { background: var(--bg2); color: var(--tx-hi); }
.td-vote-btn:disabled { opacity: 0.6; cursor: default; }
.td-vote-on { border-color: var(--cyan-dim); color: var(--cyan);
  background: rgba(70, 226, 219, 0.08); opacity: 1 !important; }
.td-voted { font-size: 11px; color: var(--tx-dim); }
</style>

<style>
/* data-state driven exit phase (global: Reka sets data-state on the portal) */
.td-panel[data-state="closed"] { animation: td-out var(--dur-2) var(--ease-out) forwards; }
.td-ov[data-state="closed"] { animation: td-ov-out var(--dur-2) var(--ease-out) forwards; }
@keyframes td-ov-out { from { opacity: 1; } to { opacity: 0; } }
@media (prefers-reduced-motion: reduce) {
  .td-panel, .td-ov { animation: none !important; }
}
</style>