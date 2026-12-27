<script setup lang="ts">
// TabKnowledge — the 知识 tab (spec §5.2): MEMORY.md chapter navigation
// (split on `## ` — same boundary the backend's memory_service.split_sections
// uses for claim indexing) + claims/conflicts ledger + learn-gate status +
// TaskProgress generation (label 运行学习, run: triggerLearn → token →
// /stream/task/{token}; done/failed/timeout all reset the button — bug B).
//
// The conflicts ledger is the HONESTY surface: a superseded claim renders in
// warn tones with 已被取代 so an outdated threshold is never silently trusted
// (the old page's danger tag carried the same rule). Content is AI-derived →
// the MEMORY body frame is violet; the ledger and gate panel stay factual.
import { computed, defineAsyncComponent, onMounted, ref, watch } from 'vue'
import { i18n } from '../../i18n'
import { useI18n } from 'vue-i18n'
import { CircleAlert, CircleCheck, RefreshCw } from '@lucide/vue'
import { fetchKnowledge, triggerLearn } from '../../api'
import { apiMsg } from '../../i18n/apiMsg'
import type { TaskTerminal } from '../../components/taskTerminal'
import { useRuntime } from '../../stores/runtime'
import ObsPanel from '../../components/ObsPanel.vue'
import EmptyState from '../../components/EmptyState.vue'
// async: marked + dompurify only load when a knowledge body actually renders
const MarkdownView = defineAsyncComponent(() => import('../../components/MarkdownView.vue'))
import TaskProgress from '../../components/TaskProgress.vue'

const props = defineProps<{ assetId: string }>()

const { t } = useI18n()
const rt = useRuntime()

// ------------------------------------------------------------------ shapes --
// Ledger records come from ONE producer spelling (v2, memory_service.py):
// claim = {id, heading, text, created_at, source_window, status}
// conflict = {id, heading, old, new, created_at}. The demo seed writes the
// same shape (0.6.0 schema unification) and the knowledge endpoint
// normalizes legacy v1 rows at the API boundary.
interface ClaimRec {
  id?: string
  heading?: string
  text?: string
  created_at?: string
  source_window?: string
  status?: string
}
interface ConflictRec {
  id?: string
  heading?: string
  old?: string
  new?: string
  created_at?: string
}
interface KnowledgeDoc {
  memory_md?: string
  claims?: ClaimRec[]
  conflicts?: ConflictRec[]
  learn_gate?: string
}

const data = ref<KnowledgeDoc | null>(null)
const loading = ref(false)
const loadError = ref('')
const activeChapter = ref(0)
const learnResult = ref<TaskTerminal | null>(null)
let seq = 0   // stale-response guard: A→B switch must not paint A's memory

// ------------------------------------------------------------- chapter split --
// carried over from the old Knowledge.vue: split on `^## `, keep the original
// heading markdown so MarkdownView renders it, first segment (before any `##`)
// is the preamble chapter.
const chapters = computed<Array<{ title: string; body: string }>>(() => {
  const md: string = data.value?.memory_md || ''
  if (!md.trim()) return []
  const parts = md.split(/^## /m).filter((p) => p.trim())
  const out: Array<{ title: string; body: string }> = []
  for (const p of parts) {
    const nl = p.indexOf('\n')
    const title = (nl >= 0 ? p.slice(0, nl) : p).trim().replace(/^#\s*/, '') || '(untitled)'
    const body = (nl >= 0 ? p.slice(nl + 1) : '').trim()
    // 跳过无正文的片段：纯标题“序章”（如 `# 设备运行记忆`）没有信息量，
    // 只会在页签栏多一个点开后空白的 tab；有正文的序章仍然保留
    if (!body) continue
    // keep the original heading markdown so MarkdownView renders it
    out.push({ title, body: '## ' + title + '\n\n' + body })
  }
  return out
})

const chapterBody = computed(() =>
  chapters.value[activeChapter.value]?.body || data.value?.memory_md || '')

// ---------------------------------------------------------------- ledger --
/** claim status → (label, tone). active=生效中 / stale=已过时 / superseded=已被取代 */
function claimStatus(s?: string): { label: string; tone: 'ok' | 'warn' | 'crit' | 'dim' } {
  if (s === 'active') return { label: t('knowledge.statusActive'), tone: 'ok' }
  if (s === 'stale') return { label: t('knowledge.statusStale'), tone: 'warn' }
  if (s === 'superseded') return { label: t('knowledge.statusSuperseded'), tone: 'crit' }
  return { label: s || t('knowledge.statusUnknown'), tone: 'dim' }
}

const claimText = (c: ClaimRec): string => {
  // production `text` duplicates its heading prefix (memory_service writes
  // title + " " + body); trim it so the heading isn't shown twice. A bodyless
  // section trims to '' — fall through instead of rendering an empty row.
  if (c.text) {
    const body = c.heading && c.text.startsWith(c.heading + ' ')
      ? c.text.slice(c.heading.length + 1) : c.text
    if (body.trim()) return body
  }
  return c.heading || t('knowledge.noBody')
}
const claimWhen = (c: ClaimRec): string =>
  (c.created_at || '').slice(0, 19).replace('T', ' ')

/** learn gate: the config's gate mode + what it means for this asset */
const gate = computed(() => {
  const g = data.value?.learn_gate || ''
  if (g === 'off') return { label: t('knowledge.gateOff'), tone: 'warn' as const }
  if (g === 'strict') return { label: t('knowledge.gateStrict'), tone: 'crit' as const }
  if (g === 'soft') return { label: t('knowledge.gateSoft'), tone: 'ok' as const }
  return { label: g ? `GATE ${g.toUpperCase()}` : t('knowledge.gateUnset'), tone: 'dim' as const }
})

const conflicts = computed<ConflictRec[]>(() => data.value?.conflicts || [])
const claims = computed<ClaimRec[]>(() => data.value?.claims || [])

// ------------------------------------------------------------------ loads --
async function load(): Promise<void> {
  if (!props.assetId) return
  const mySeq = ++seq
  loading.value = true
  loadError.value = ''
  try {
    const d = await fetchKnowledge(props.assetId)
    if (mySeq !== seq) return
    data.value = d
    activeChapter.value = 0
  } catch (e) {
    if (mySeq !== seq) return
    // failed read ≠ empty knowledge: show the error with a retry, not the
    // "run learning" CTA (which would waste a model call) — carried over
    loadError.value = apiMsg(e)
    data.value = null
  } finally {
    if (mySeq === seq) loading.value = false
  }
}

/** Start clears only the previous run's result; failed starts also settle. */
function onLearnStart(): void {
  learnResult.value = null
}

/** Terminal facts stay visible until the next run or an asset switch. */
function onLearnDone(terminal: TaskTerminal): void {
  learnResult.value = terminal
  load()
}

const learnFeedback = computed(() => learnResult.value?.result?.feedback_added ?? 0)
const validationCodes = computed(() => learnResult.value?.result?.validation_codes || [])
const validationTitle = computed(() =>
  learnResult.value?.result?.outcome === 'validation_rejected'
    ? t('knowledge.resultRejected') : '')

function validationText(code: string): string {
  const key = `knowledge.validation.${code}`
  return i18nTe(key) ? t(key) : t('knowledge.validation.unknown', { code })
}

function i18nTe(key: string): boolean {
  return i18n.global.te(key)
}

onMounted(() => { load() })
watch(() => props.assetId, (v, o) => {
  if (!v || v === o) return
  data.value = null
  loadError.value = ''
  learnResult.value = null
  load()
})
// mid-session re-PIN: retry a read that failed on the expired token
watch(() => rt.authEpoch, () => { if (loadError.value) load() })
</script>

<template>
  <div class="tk">
    <!-- ─── left: MEMORY.md chapters ─────────────────────────────────────── -->
    <div class="tk-main">
      <!-- load failure: retry, NOT the learn CTA (a model call can't fix a 500) -->
      <ObsPanel v-if="loadError" :title="$t('knowledge.title')">
        <EmptyState :label="$t('knowledge.loadFailed')" :hint="loadError" />
        <div class="tk-retry-row">
          <button type="button" class="tk-btn" @click="load">{{ $t('common.retry') }}</button>
        </div>
      </ObsPanel>

      <!-- empty: learn CTA is legitimate here (nothing learned yet) -->
      <ObsPanel v-else-if="!loading && !(data?.memory_md || '').trim()" :title="$t('knowledge.title')">
        <EmptyState
          :label="$t('knowledge.empty')"
          :hint="$t('knowledge.emptyHint')"
        />
        <div class="tk-learn-row">
          <TaskProgress :label="$t('knowledge.runLearn')" :run="() => triggerLearn(props.assetId)" @start="onLearnStart" @done="onLearnDone" />
        </div>
      </ObsPanel>

      <template v-else>
        <div class="tk-layout">
          <!-- chapter rail -->
          <aside class="tk-chapters">
            <div class="tk-ch-head">
              <span class="eyebrow">MEMORY.md</span>
              <button
                type="button"
                class="tk-reload"
                :disabled="loading"
                :aria-label="$t('knowledge.refresh')"
                @click="load"
              >
                <RefreshCw :size="13" :stroke-width="1.5" :class="{ 'tk-spin': loading }" />
              </button>
            </div>
            <div class="tk-ch-list">
              <button
                v-for="(ch, i) in chapters"
                :key="i"
                type="button"
                class="tk-ch"
                :class="{ 'tk-ch-on': activeChapter === i }"
                :title="ch.title"
                @click="activeChapter = i"
              >{{ ch.title }}</button>
            </div>
          </aside>

          <!-- AI content (violet frame): the memory markdown itself -->
          <ObsPanel
            class="tk-mem-panel"
            :title="$t('knowledge.chapterBody')"
            :meta="`${activeChapter + 1}/${chapters.length}`"
          >
            <template #actions>
              <span class="tk-ai-marker">AI</span>
            </template>
            <div v-if="loading" class="tk-skeleton skeleton" aria-hidden="true" />
            <div v-else class="tk-mem">
              <MarkdownView :source="chapterBody" />
            </div>
          </ObsPanel>
        </div>

        <!-- learn action under the memory panel -->
        <div class="tk-learn-bar">
          <TaskProgress :label="$t('knowledge.runLearn')" :run="() => triggerLearn(props.assetId)" @start="onLearnStart" @done="onLearnDone" />
        </div>
      </template>

      <section
        v-if="learnResult"
        class="tk-result"
        :class="{ 'tk-result-ok': learnResult.result?.outcome === 'succeeded' }"
        :role="learnResult.phase === 'done' ? 'status' : 'alert'"
        aria-live="polite"
        aria-atomic="true"
      >
        <div class="tk-result-head">
          <CircleCheck v-if="learnResult.result?.outcome === 'succeeded'" :size="17" aria-hidden="true" />
          <CircleAlert v-else :size="17" aria-hidden="true" />
          <strong>{{ validationTitle || (learnResult.phase === 'done' ? $t('knowledge.resultSuccess') : $t('knowledge.resultFailed')) }}</strong>
        </div>
        <template v-if="learnResult.result">
          <p v-if="learnResult.result.outcome === 'succeeded'">
            {{ $t('knowledge.resultModelWritten') }}
            {{ learnFeedback > 0 ? $t('knowledge.resultFeedbackAdded', { n: learnFeedback }) : $t('knowledge.resultNoNewFeedback') }}
          </p>
          <template v-else-if="learnResult.result.outcome === 'validation_rejected'">
            <p>{{ $t('knowledge.resultModelRejected') }}</p>
            <p>{{ learnFeedback > 0 ? $t('knowledge.resultFeedbackAdded', { n: learnFeedback }) : $t('knowledge.resultNoNewFeedback') }}</p>
          </template>
          <p v-else>
            {{ $t('knowledge.resultModelNotWritten') }}
            {{ learnFeedback > 0 ? $t('knowledge.resultFeedbackAdded', { n: learnFeedback }) : $t('knowledge.resultNoNewFeedback') }}
          </p>
          <ul v-if="validationCodes.length" class="tk-validation">
            <li v-for="code in validationCodes" :key="code">
              <code>{{ code }}</code><span>{{ validationText(code) }}</span>
            </li>
          </ul>
        </template>
        <p v-else>{{ $t('knowledge.resultUnknown') }}</p>
        <p v-if="learnResult.phase !== 'done'" class="tk-result-reason">
          {{ learnResult.error || $t('knowledge.resultRetry') }}
        </p>
        <p class="tk-result-next">{{ $t('knowledge.resultNext') }}</p>
      </section>
    </div>

    <!-- ─── right: ledger + gate ─────────────────────────────────────────── -->
    <aside class="tk-side">
      <!-- conflicts ledger — warn tones, honest 已被取代 marks -->
      <ObsPanel :title="$t('knowledge.conflicts')" :meta="conflicts.length ? $t('asset.rowsCount', { n: conflicts.length }) : undefined">
        <div v-if="conflicts.length">
          <div v-for="(c, i) in conflicts" :key="`${c.id || ''}-${i}`" class="tk-conflict">
            <div class="tk-conflict-head">
              <span class="tk-tag tk-tag-superseded">{{ $t('knowledge.superseded') }}</span>
              <span class="tk-conflict-when mono">
                {{ (c.created_at || '').slice(0, 19).replace('T', ' ') }}</span>
            </div>
            <p v-if="c.new && c.old" class="tk-conflict-text">
              {{ $t('knowledge.oldNew', { old: c.old, new: c.new }) }}</p>
            <p v-else-if="c.new" class="tk-conflict-text">{{ c.new }}</p>
            <p v-else-if="c.old" class="tk-conflict-old">{{ $t('knowledge.oldOnly', { old: c.old }) }}</p>
            <p v-else class="tk-conflict-text">{{ $t('knowledge.conflictFallback') }}</p>
          </div>
        </div>
        <EmptyState v-else :label="$t('knowledge.noConflicts')" :hint="$t('knowledge.noConflictsHint')" />
      </ObsPanel>

      <!-- claims ledger -->
      <ObsPanel :title="$t('knowledge.claims')" :meta="claims.length ? $t('asset.rowsCount', { n: claims.length }) : undefined">
        <div v-if="claims.length" class="tk-claims">
          <div v-for="(c, i) in claims" :key="`${c.id || ''}-${i}`" class="tk-claim">
            <div class="tk-claim-head">
              <span
                class="tk-tag"
                :class="{
                  'tk-tag-ok': claimStatus(c.status).tone === 'ok',
                  'tk-tag-warn': claimStatus(c.status).tone === 'warn',
                  'tk-tag-superseded': claimStatus(c.status).tone === 'crit',
                }"
              >{{ claimStatus(c.status).label }}</span>
              <span v-if="c.source_window" class="tk-claim-title">{{ c.source_window === 'feedback' ? $t('knowledge.fromFeedback') : $t('knowledge.fromLearn') }}</span>
              <span v-else-if="c.heading" class="tk-claim-title">{{ c.heading }}</span>
            </div>
            <p class="tk-claim-text">{{ claimText(c) }}</p>
            <p v-if="claimWhen(c)" class="tk-claim-when mono">{{ claimWhen(c) }}</p>
          </div>
        </div>
        <EmptyState v-else :label="$t('knowledge.noClaims')" :hint="$t('knowledge.noClaimsHint')" />
      </ObsPanel>

      <!-- learn gate status -->
      <ObsPanel :title="$t('knowledge.gateTitle')">
        <p class="tk-gate" :class="{ 'tk-gate-dim': gate.tone === 'dim' }">{{ gate.label }}</p>
        <p class="tk-gate-note">{{ $t('knowledge.gateNote') }}</p>
      </ObsPanel>
    </aside>
  </div>
</template>

<style scoped>
.tk {
  display: grid;
  grid-template-columns: minmax(0, 1.7fr) minmax(260px, 1fr);
  gap: 14px;
  align-items: start;
}
.tk-main { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.tk-side { display: flex; flex-direction: column; gap: 14px; min-width: 0; }
.tk-side :deep(.op-body) { display: flex; flex-direction: column; gap: 8px; padding: 10px; }

.tk-layout { display: flex; flex-direction: column; gap: 0; }

/* ── chapter rail ── */
.tk-chapters { border: 1px solid var(--line); background: var(--bg1);
  border-radius: var(--r-lg); overflow: hidden; box-shadow: var(--shadow-md), var(--panel-hi); }
.tk-ch-head { display: flex; align-items: center; justify-content: space-between;
  padding: 8px 12px; border-bottom: 1px solid var(--line-soft); }
.tk-reload { display: inline-flex; align-items: center; justify-content: center;
  width: 32px; height: 32px; border: 1px solid var(--line-2); background: var(--bg2);
  color: var(--tx); border-radius: var(--r-pill); cursor: pointer; transition: var(--motion); }
.tk-reload:hover:not(:disabled) { border-color: var(--cyan-dim); color: var(--tx-hi); }
.tk-reload:disabled { opacity: .55; cursor: default; }
.tk-spin { animation: tk-rot 1s linear infinite; }
@keyframes tk-rot { to { transform: rotate(360deg); } }

.tk-ch-list { display: flex; overflow-x: auto; gap: 4px; padding: 6px 8px; }
.tk-ch {
  border: 0; background: none; color: var(--tx-dim); font-size: var(--fs-body);
  padding: 6px 12px; border-radius: var(--r-pill); cursor: pointer; white-space: nowrap;
  min-height: 34px; max-width: 220px; overflow: hidden; text-overflow: ellipsis;
  transition: var(--motion);
}
.tk-ch:hover { background: var(--bg2); color: var(--tx); }
.tk-ch-on { background: var(--cyan-dim); color: var(--cyan); box-shadow: inset 0 0 0 1px var(--cyan-dim); }

/* ── memory body (AI content → violet frame) ── */
.tk-mem-panel { border-radius: var(--r-lg); }
.tk-mem-panel :deep(.panel-frame), .tk-mem-panel.panel-frame {
  border-color: color-mix(in srgb, var(--violet) 35%, var(--line)); }
.tk-mem-panel :deep(.op-head) { border-bottom-color: color-mix(in srgb, var(--violet) 25%, var(--line)); }
.tk-ai-marker { color: var(--violet); font-weight: 700; letter-spacing: .14em;
  font-size: var(--fs-meta); border: 1px solid var(--violet); border-radius: var(--r-pill); padding: 0 7px; }
.tk-mem { padding: 12px 16px 16px; max-height: 58vh; overflow-y: auto; }
.tk-skeleton { height: 320px; }

/* learn bar and durable per-run outcome */
.tk-learn-bar { border: 1px solid var(--line); background: var(--bg1);
  border-radius: var(--r-lg); padding: 10px 14px;
  display: flex; align-items: center; justify-content: flex-end; box-shadow: var(--shadow-sm); }
.tk-learn-row { display: flex; justify-content: center; padding-bottom: 16px; }
.tk-retry-row { display: flex; justify-content: center; padding-bottom: 16px; }
.tk-result { padding: 12px 14px; border: 1px solid color-mix(in srgb, var(--warn) 45%, var(--line));
  border-radius: var(--r-lg); background: color-mix(in srgb, var(--warn) 5%, var(--bg1));
  color: var(--tx); font-size: var(--fs-body); line-height: 1.6; overflow-wrap: anywhere; }
.tk-result-ok { border-color: color-mix(in srgb, var(--ok) 45%, var(--line));
  background: color-mix(in srgb, var(--ok) 5%, var(--bg1)); }
.tk-result-head { display: flex; align-items: center; gap: 8px; color: var(--warn); }
.tk-result-ok .tk-result-head { color: var(--ok); }
.tk-result p { margin: 7px 0 0; }
.tk-result-next, .tk-result-reason { color: var(--tx-dim); }
.tk-result-reason { font-size: var(--fs-meta); }
.tk-validation { margin: 10px 0 0; padding: 0; list-style: none; display: grid; gap: 7px; }
.tk-validation li { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px 10px; }
.tk-validation code { color: var(--tx-hi); font-size: var(--fs-meta); }
.tk-btn { border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 5px 14px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; transition: var(--motion); }
.tk-btn:hover { border-color: var(--cyan-dim); color: var(--tx-hi); }
.tk-btn:active { transform: scale(0.96); }

/* ── ledger rows ── */
.tk-conflict { padding: 10px 14px; border-radius: var(--r-m); transition: var(--motion); }
.tk-conflict:last-child { border-bottom: 0; }
.tk-conflict { background: color-mix(in srgb, var(--warn) 6%, transparent);
  box-shadow: var(--shadow-xs); }
.tk-conflict:hover { box-shadow: var(--shadow-sm); }
.tk-conflict-head { display: flex; align-items: center; gap: 8px; }
.tk-conflict-when { margin-left: auto; font-size: var(--fs-meta); color: var(--tx-dim); }
.tk-conflict-text, .tk-conflict-old, .tk-conflict-new {
  margin: 5px 0 0; font-size: var(--fs-body); line-height: 1.55; color: var(--tx); }
.tk-conflict-old { color: var(--tx-dim); }
.tk-conflict-new { color: var(--tx-hi); }

/* status tags — semantic tones only (ok/warn/crit), no violet in the ledger */
.tk-tag {
  display: inline-flex; align-items: center; font-size: var(--fs-meta); font-weight: 700;
  letter-spacing: .08em; border-radius: var(--r-pill); padding: 1px 8px;
  border: 1px solid var(--line-2); color: var(--tx-dim); flex-shrink: 0;
}
.tk-tag-ok { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 45%, transparent); }
.tk-tag-warn { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 45%, transparent); }
.tk-tag-superseded { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 55%, transparent);
  background: color-mix(in srgb, var(--warn) 12%, transparent); }

.tk-claims { max-height: 42vh; overflow-y: auto; display: flex; flex-direction: column; gap: 8px;
  padding: 10px; }
.tk-claim { padding: 10px 14px; border-radius: var(--r-m); background: var(--bg2);
  box-shadow: var(--shadow-xs); transition: var(--motion); }
.tk-claim:last-child { border-bottom: 0; }
.tk-claim:hover { box-shadow: var(--shadow-sm); }
.tk-claim-head { display: flex; align-items: center; gap: 8px; min-width: 0; }
.tk-claim-title { font-size: var(--fs-body); color: var(--tx-hi); letter-spacing: .03em;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tk-claim-text { margin: 5px 0 0; font-size: var(--fs-body); color: var(--tx); line-height: 1.55; }
.tk-claim-when { margin: 3px 0 0; font-size: var(--fs-meta); color: var(--tx-dim); }

/* gate */
.tk-gate { margin: 0; padding: 10px 14px 0; font-size: 12px; color: var(--cyan);
  letter-spacing: .04em; }
.tk-gate-dim { color: var(--tx-dim); }
.tk-gate-note { margin: 4px 14px 10px; font-size: var(--fs-body); color: var(--tx-dim); line-height: 1.5; }

/* breakpoint: detail-tab side-rail collapse (1099.98px — asset tabs only) */
@media (max-width: 1099.98px) {
  .tk { grid-template-columns: 1fr; }
}
</style>
