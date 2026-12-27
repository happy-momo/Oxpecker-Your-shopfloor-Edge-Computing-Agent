<script setup lang="ts">
// QaPanel — the ONE QA surface, hosted by the global drawer / dock (App
// shell, 420px; spec §5.4). Owns: asset context bar (Reka Select when no
// assetId prop), the per-asset thread, the input row (Enter send /
// Shift+Enter newline) and the allow_stale override switch (input border turns
// warn while degraded mode is on).
//
// Three message states (spec §5.4 — the two refusals MUST look different):
//  * answer        → violet left bar + violet eyebrow "AI 解读" + mono
//                    provenance line `依据快照 HH:mm · trust N% · provider`
//                    (trust/% come from the snapshot the answer was BUILT
//                    from — stores/qa.ts already extracts it).
//  * gate_refused  → gray deterministic card + lock icon + human reason
//                    ("无新鲜快照（N 分钟未更新）…") + 允许旧数据重答 button.
//  * provider_failed → warn-bordered card, distinct copy "模型服务不可用…".
// The store (stores/qa.ts) classifies kinds from the backend error codes;
// this component only renders them. Threads persist per asset (localStorage).
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Lock, RefreshCw, SendHorizonal } from '@lucide/vue'
import {
  SelectContent, SelectItem, SelectItemText, SelectRoot, SelectTrigger,
  SelectValue, SelectViewport,
} from 'reka-ui'
import { useRuntime, type AssetCard } from '../stores/runtime'
import { useQaStore, type QaMsg } from '../stores/qa'
import { trustMeta, trustLabel as trustLabelRaw, type TrustLevel } from '../theme/meta'
// async: marked + dompurify only load when a markdown answer actually renders
const MarkdownView = defineAsyncComponent(() => import('./MarkdownView.vue'))
import EmptyState from './EmptyState.vue'
import InfoTip from './InfoTip.vue'

const props = defineProps<{
  assetId?: string
}>()

const rt = useRuntime()
const qa = useQaStore()
const { t } = useI18n()

// ----------------------------------------------------------- asset context --
// The drawer passes the current asset (fixed context); an unpinned drawer with
// no asset offers the Reka Select. Both paths read the same store thread per
// asset id.
const assets = computed<AssetCard[]>(() => rt.assets)
const internalAssetId = ref(props.assetId || assets.value[0]?.asset_id || '')
// dropdown filter: name/ID substring search so large fleets stay navigable
const assetFilter = ref('')
const filterableAssets = computed(() => {
  const q = assetFilter.value.trim().toLowerCase()
  if (!q) return assets.value
  return assets.value.filter((a) =>
    a.name.toLowerCase().includes(q) || a.asset_id.toLowerCase().includes(q))
})
const assetId = computed<string>(() => props.assetId || internalAssetId.value)
watch(() => props.assetId, (v) => { if (v) internalAssetId.value = v })

const card = computed<AssetCard | null>(() => rt.assetById(assetId.value) || null)
const assetName = computed(() => card.value?.name || assetId.value)

// ------------------------------------------------------------------ thread --
const messages = computed<QaMsg[]>(() =>
  assetId.value ? qa.messagesFor(assetId.value) : [])
const busy = computed(() => !!assetId.value && qa.isBusy(assetId.value))
const gateRefusal = computed(() => !!assetId.value && !!qa.lastGateRefusal[assetId.value])

const listEl = ref<HTMLElement | null>(null)
function scrollToEnd(): void {
  nextTick(() => listEl.value?.scrollTo({ top: listEl.value.scrollHeight }))
}
watch([messages, () => messages.value.length], scrollToEnd, { deep: true })

// -------------------------------------------------------------- allow_stale --
const allowStale = ref(false)

// ------------------------------------------------------------------ input --
const input = ref('')

function onEnter(e: KeyboardEvent): void {
  if (e.shiftKey) return            // Shift+Enter → newline (textarea default)
  e.preventDefault()
  send()
}

function send(q?: string): void {
  const question = (q ?? input.value).trim()
  if (!assetId.value || !question || busy.value) return
  input.value = ''
  qa.ask(assetId.value, question, allowStale.value)
}

/** gate refusal "允许旧数据重答": retry the user's last unanswered question
 * with allow_stale forced on (the deterministic refusal already identified it) */
function retryAllowStale(): void {
  const t = messages.value
  for (let i = t.length - 1; i >= 0; i--) {
    if (t[i].role === 'user') {
      allowStale.value = true
      send(t[i].text)
      return
    }
  }
}

function clearThread(): void {
  if (assetId.value) qa.clearThread(assetId.value)
}

// ------------------------------------------------------------- provenance --
/** "HH:mm:ss" from the snapshot the answer was built from (epoch ms ref).
 * Seconds matter: the collection window boundary carries them, and at a 30s
 * monitor interval a minute-granular stamp can mislead by a whole window. */
function snapClock(ts?: number): string {
  if (!ts) return '—'
  const d = new Date(ts)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

/** snapshot staleness: age (ask-time − window_end) beyond ⅓ of the data
 * freshness budget means the answer describes a materially older plant.
 * dataFreshnessS comes from the runtime store (config data_freshness_s). */
const STALE_DIVISOR = 3
function staleMinutes(m: QaMsg): number | null {
  if (!m.ref) return null
  const staleAfterMs = (rt.dataFreshnessS * 1000) / STALE_DIVISOR
  const ageMs = (m.ref.fetchedAt || Date.now()) - m.ref.ts
  if (ageMs <= staleAfterMs) return null
  return Math.round(ageMs / 60000)
}

/** trust vocabulary full|partial|low|none → design-system % (meta.ts labels) */
function trustLabel(trust: string): string {
  const key = trust === 'full' ? 'high' : trust === 'partial' ? 'medium' : 'low'
  return trustLabelRaw(key as TrustLevel)
}
function trustColor(trust: string): string {
  const key = trust === 'full' ? 'high' : trust === 'partial' ? 'medium' : 'low'
  return trustMeta[key as TrustLevel].color
}

/** message wall-clock "x 分钟前" — mono suffix on every bubble */
function ago(ts?: number): string {
  if (!ts) return ''
  // consume the store's 1s reactive clock so ages tick (bare Date.now() would
  // freeze until some other reactive dep happens to re-render this row)
  void rt.nowSec
  const s = Math.max(0, Math.round((rt.nowSec * 1000 - ts) / 1000))
  if (s < 60) return t('common.justNow')
  if (s < 3600) return t('common.minutesAgo', { n: Math.round(s / 60) })
  return t('common.hoursAgo', { n: Math.round(s / 3600) })
}

function kindOf(m: QaMsg): string {
  return m.kind || 'answer'
}
</script>

<template>
  <div class="qp">
    <!-- ─── asset context bar ────────────────────────────────────────────── -->
    <div class="qp-ctx">
      <span class="qp-ctx-k">{{ $t('navTitles.asset') }}</span>
      <!-- fixed asset passed by the shell; otherwise selectable -->
      <span v-if="props.assetId" class="qp-ctx-name mono">{{ assetName }}</span>
      <SelectRoot v-else v-model="internalAssetId" @update:open="(o: boolean) => { if (o) assetFilter = '' }">
        <SelectTrigger class="qp-select" :aria-label="$t('qa.selectAsset')">
          <SelectValue :placeholder="assetId || $t('qa.selectAsset')" />
        </SelectTrigger>
        <SelectContent class="qp-select-pop" position="popper" :side-offset="4">
          <!-- stopPropagation shields the filter input from reka's typeahead
               nav — but Escape must REACH reka to close the popup, so only
               swallow non-Escape keys -->
          <div
            class="qp-pop-filter"
            @keydown="(e: KeyboardEvent) => { if (e.key !== 'Escape') e.stopPropagation() }"
          >
            <input
              v-model="assetFilter"
              class="qp-pop-filter-input"
              type="search"
              inputmode="search"
              :aria-label="$t('asset.filterAssets')"
              :placeholder="$t('asset.filterPlaceholder', { n: assets.length })"
            >
            <button
              v-if="assetFilter" type="button"
              class="qp-pop-filter-clear"
              :aria-label="$t('asset.clearFilter')"
              @click="assetFilter = ''"
            >×</button>
          </div>
          <SelectViewport class="qp-pop-viewport">
            <SelectItem
              v-for="a in filterableAssets" :key="a.asset_id"
              :value="a.asset_id" class="qp-select-item"
            >
              <SelectItemText>{{ a.name }}</SelectItemText>
            </SelectItem>
            <div v-if="!filterableAssets.length" class="qp-pop-no-match">{{ $t('asset.noAssetsMatch', { q: assetFilter.trim() }) }}</div>
          </SelectViewport>
        </SelectContent>
      </SelectRoot>

      <button
        v-if="messages.length"
        type="button"
        class="qp-clear"
        :aria-label="$t('qa.clearAria')"
        @click="clearThread"
      >{{ $t('qa.clear') }}</button>
    </div>

    <!-- ─── thread ───────────────────────────────────────────────────────── -->
    <div ref="listEl" class="qp-thread">
      <div v-if="!messages.length" class="qp-empty">
        <EmptyState
          :label="$t('qa.deviceQa')"
          :hint="$t('qa.emptyHint')"
        />
      </div>

      <div
        v-for="(m, i) in messages"
        :key="i"
        class="qp-msg"
        :class="`qp-msg-${m.role}`"
      >
        <!-- user: right-aligned plain bubble -->
        <div v-if="m.role === 'user'" class="qp-bubble-user">
          <span class="qp-text">{{ m.text }}</span>
        </div>

        <!-- AI: three-state rendering -->
        <div v-else class="qp-ai" :class="`qp-ai-${kindOf(m)}`">
          <!-- answer: violet bar + eyebrow + markdown + mono provenance -->
          <template v-if="kindOf(m) === 'answer'">
            <div class="qp-eyebrow">{{ $t('qa.modelAnswer') }}</div>
            <div v-if="m.degraded" class="qp-degraded-note">
              <span class="qp-degraded-badge">{{ $t('qa.degradedBadge') }}</span>
              <span v-if="m.degradedReason === 'numeric_contradiction'">{{ $t('qa.numericContradiction') }}</span>
            </div>
            <div class="qp-answer-body">
              <MarkdownView :source="m.text" />
            </div>
            <div v-if="m.ref" class="qp-prov mono">
              <span>{{ $t('qa.basedOnSnapshot') }} {{ snapClock(m.ref.ts) }}</span>
              <span
                v-if="staleMinutes(m) !== null"
                class="qp-prov-stale"
              >{{ $t('qa.snapshotStale', { min: staleMinutes(m) }) }}</span>
              <span :style="{ color: trustColor(m.ref.trust) }">{{ $t('qa.trust') }} {{ trustLabel(m.ref.trust) }}<InfoTip term="trust" /></span>
              <span>{{ m.ref.provider || '—' }}</span>
            </div>
          </template>

          <!-- gate_refused: GRAY deterministic card + lock + human reason -->
          <template v-else-if="kindOf(m) === 'gate_refused'">
            <div class="qp-refuse-head">
              <Lock :size="14" :stroke-width="1.5" />
              <span>{{ $t('qa.gateRefusedHead') }}</span>
            </div>
            <p class="qp-refuse-text">{{ $t('qa.gateRefusedBody') }}</p>
            <button
              type="button"
              class="qp-retry"
              :disabled="busy"
              @click="retryAllowStale"
            >{{ $t('qa.retryWithOlder') }}</button>
          </template>

          <!-- provider_failed: WARN-bordered card, distinct copy -->
          <template v-else>
            <div class="qp-refuse-head qp-refuse-head-warn">
              <RefreshCw :size="14" :stroke-width="1.5" />
              <span>{{ $t('qa.providerFailedHead') }}</span>
            </div>
            <p class="qp-refuse-text">{{ m.text }}</p>
          </template>

          <span v-if="m.ts" class="qp-when mono">{{ ago(m.ts) }}</span>
        </div>
      </div>

      <div v-if="busy" class="qp-msg qp-msg-ai">
        <div class="qp-ai qp-ai-thinking">
          <span class="qp-eyebrow">{{ $t('qa.modelAnswer') }}</span>
          <span class="qp-thinking-text">{{ $t('qa.thinking') }}</span>
        </div>
      </div>
    </div>

    <!-- ─── input row ────────────────────────────────────────────────────── -->
    <div class="qp-input-row" :class="{ 'qp-input-warn': allowStale }">
      <textarea
        v-model="input"
        class="qp-input"
        rows="2"
        :placeholder="allowStale
          ? $t('qa.stalePlaceholder')
          : $t('qa.inputPlaceholder')"
        :disabled="busy || !assetId"
        @keydown.enter="onEnter"
      />
      <button
        type="button"
        class="qp-send"
        :disabled="busy || !input.trim() || !assetId"
        :aria-label="$t('qa.sendAria')"
        @click="send()"
      >
        <SendHorizonal :size="15" :stroke-width="1.5" />
      </button>
    </div>

    <div class="qp-opts">
      <label class="qp-stale">
        <input v-model="allowStale" type="checkbox" class="qp-check">
        <span>{{ $t('qa.allowStale') }}</span>
      </label>
      <span v-if="gateRefusal" class="qp-gate-hint">{{ $t('qa.gateHint') }}</span>
    </div>
  </div>
</template>

<style scoped>
.qp { display: flex; flex-direction: column; height: 100%; min-height: 0; }

/* ── asset context bar ── */
.qp-ctx { display: flex; align-items: center; gap: 10px; padding: 0 0 10px;
  border-bottom: 1px solid var(--line); flex-shrink: 0; }
.qp-ctx-k { font-size: var(--fs-meta); letter-spacing: .08em; color: var(--tx-dim); }
.qp-ctx-name { font-size: var(--fs-body); color: var(--tx-hi); }
.qp-select { display: inline-flex; align-items: center; gap: 8px;
  border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx-hi);
  font-size: var(--fs-body); padding: 6px 12px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; min-width: 160px; transition: var(--motion); }
.qp-select:hover { border-color: var(--cyan-dim); }
.qp-select:active { transform: scale(0.98); }
.qp-select:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
/* the popper popup AND its slot children live in the global block at the
   bottom of this file — see the comment there. Reka renders these elements
   through its own components (SelectViewport etc.), so scoped data-v attrs
   are not guaranteed on any of them. */
.qp-clear { margin-left: auto; border: 0; background: none; color: var(--tx-dim);
  font-size: var(--fs-meta); cursor: pointer; padding: 4px 8px; min-height: 34px;
  border-radius: var(--r-pill); transition: var(--motion); }
.qp-clear:hover { color: var(--tx-hi); background: var(--bg2); }
.qp-clear:active { transform: scale(0.96); }

/* ── thread ── */
.qp-thread { flex: 1; min-height: 0; overflow-y: auto; display: flex;
  flex-direction: column; gap: 14px; padding: 12px 2px; }
.qp-empty { margin: auto 0; }

.qp-msg { display: flex; flex-direction: column;
  animation: qp-msg-in var(--dur-2) var(--ease-out); }
/* each new bubble settles in — the chat reads as a conversation, not a dump */
@keyframes qp-msg-in { from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: none; } }
.qp-msg-user { align-items: flex-end; }
.qp-bubble-user { max-width: 82%; background: var(--bg2);
  border: 1px solid var(--line-2); border-radius: var(--r-m);
  padding: 8px 12px; }
.qp-text { font-size: 12.5px; color: var(--tx-hi); line-height: 1.6;
  white-space: pre-wrap; overflow-wrap: anywhere; }

/* AI block: LEFT 2px violet bar (violet = AI voice, spec §1.1) */
.qp-ai { position: relative; max-width: 92%; padding: 8px 12px 6px 14px;
  background: var(--bg1); border: 1px solid var(--line);
  border-left: 2px solid var(--violet); border-radius: var(--r-m); }
.qp-eyebrow { font-size: var(--fs-eyebrow); letter-spacing: 2px; text-transform: uppercase;
  color: var(--violet); font-weight: 600; margin-bottom: 6px;
  font-family: var(--font-mono); }
.qp-answer-body { min-width: 0; }
.qp-degraded-note { display: flex; align-items: flex-start; flex-wrap: wrap; gap: 6px 10px;
  margin: 0 0 8px; color: var(--warn); font-size: var(--fs-meta); line-height: 1.55; }
.qp-degraded-badge { flex-shrink: 0; border: 1px solid currentColor; border-radius: var(--r-m);
  padding: 1px 7px; font-weight: 600; }
.qp-prov { display: flex; gap: 12px; flex-wrap: wrap; margin-top: 8px;
  padding-top: 6px; border-top: 1px solid var(--line); font-size: var(--fs-meta);
  color: var(--tx-dim); font-variant-numeric: tabular-nums; }

/* gate_refused: GRAY deterministic card — NO violet bar, no AI voice */
.qp-ai-gate_refused { border-left: 2px solid var(--line-2); background: var(--bg2); }
.qp-refuse-head { display: flex; align-items: center; gap: 7px; font-size: var(--fs-meta);
  letter-spacing: .08em; color: var(--tx-dim); margin-bottom: 6px; }
.qp-refuse-text { margin: 0; font-size: var(--fs-body); color: var(--tx); line-height: 1.6; }
.qp-retry { margin-top: 9px; border: 1px solid var(--line-2);
  background: var(--bg1); color: var(--tx); font-size: var(--fs-body);
  padding: 5px 14px; border-radius: var(--r-pill); cursor: pointer; min-height: 34px;
  transition: var(--motion); }
.qp-retry:hover:not(:disabled) { border-color: var(--cyan-dim); color: var(--tx-hi); }
.qp-retry:active:not(:disabled) { transform: scale(0.96); }
.qp-retry:disabled { opacity: .5; cursor: default; transform: none; }

/* provider_failed: WARN-bordered — visually distinct from the gray gate card */
.qp-ai-provider_failed { border-left: 2px solid var(--warn);
  border-color: color-mix(in srgb, var(--warn) 45%, var(--line));
  background: color-mix(in srgb, var(--warn) 6%, var(--bg1)); }
.qp-refuse-head-warn { color: var(--warn); }

/* thinking */
.qp-ai-thinking { display: flex; align-items: center; gap: 10px; }
.qp-thinking-text { font-size: 12px; color: var(--tx-dim); }

.qp-when { margin-top: 6px; font-size: var(--fs-meta); color: var(--tx-dim); }

/* ── input row: warn border while allow_stale (degraded-mode affordance) ── */
.qp-input-row { display: flex; align-items: flex-end; gap: 8px; flex-shrink: 0;
  border: 1px solid var(--line-2); border-radius: var(--r-lg); background: var(--bg2);
  padding: 8px; box-shadow: inset 0 1px 2px rgba(2, 6, 12, 0.3);
  transition: border-color .2s var(--ease-out), box-shadow .2s var(--ease-out); }
.qp-input-row:focus-within { box-shadow: inset 0 1px 2px rgba(2, 6, 12, 0.3), 0 0 0 3px rgba(70, 226, 219, 0.12); }
.qp-input-warn { border-color: var(--warn); }
.qp-input-row:focus-within { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.qp-input-warn:focus-within { outline-color: var(--warn); }
.qp-input { flex: 1; border: 0; background: none; color: var(--tx-hi);
  font-size: 12.5px; font-family: inherit; resize: none; line-height: 1.5;
  min-height: 36px; outline: none; }
.qp-input::placeholder { color: var(--tx-dim); }
.qp-input:disabled { opacity: .55; }
.qp-send { display: inline-flex; align-items: center; justify-content: center;
  width: 36px; height: 36px; flex-shrink: 0; border: 1px solid var(--cyan-dim);
  background: var(--bg1); color: var(--cyan); border-radius: var(--r-pill);
  cursor: pointer; transition: var(--motion); }
.qp-send:hover:not(:disabled) { background: var(--bg3);
  box-shadow: var(--shadow-sm); }
.qp-send:active:not(:disabled) { transform: scale(0.94); }
.qp-send:disabled { opacity: .45; cursor: default; transform: none; }

.qp-opts { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 12px;
  padding-top: 8px; flex-shrink: 0; }
.qp-stale { display: inline-flex; align-items: center; gap: 7px; cursor: pointer;
  font-size: var(--fs-body); color: var(--tx-dim); min-height: 34px; }
.qp-check { accent-color: var(--warn); width: 16px; height: 16px; margin: 0; }
.qp-gate-hint { font-size: var(--fs-meta); color: var(--warn); }
</style>

<style>
/* ── popper container: GLOBAL block, scoped cannot reach it ──────────────
   reka teleports SelectContent to <body>, OUTSIDE this component's template
   — Vue scoped styles compile to `.qp-select-pop[data-v-xxx]` and the
   teleported root carries no data-v attribute, so a scoped rule NEVER
   matched (the popup rendered unstyled = transparent). Slot children (filter
   row / viewport / items) come from OUR template and keep their data-v
   attrs, so scoped styles DO reach those — only the container needs this. */
.qp-select-pop {
  border: 1px solid var(--line-2);
  background: var(--bg1);
  border-radius: var(--r-m);
  z-index: 70;
  min-width: var(--reka-select-trigger-width);
  box-shadow: var(--shadow-md);
  overflow: hidden;
  /* opacity-only entrance: reka positions poppers via an inline transform —
     a CSS transform animation would override it and make the popup jump */
  animation: qp-pop-in var(--dur-1) var(--ease-out);
}
@keyframes qp-pop-in { from { opacity: 0; } to { opacity: 1; } }
.qp-pop-filter { position: relative; display: flex; align-items: center;
  border-bottom: 1px solid var(--line); }
.qp-pop-filter-input { flex: 1; background: none; border: 0; color: var(--tx-hi);
  font-size: var(--fs-body); font-family: inherit; padding: 9px 28px 9px 12px;
  min-height: 36px; }
.qp-pop-filter-input:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: -2px; }
.qp-pop-filter-input::placeholder { color: var(--tx-dim); }
.qp-pop-filter-input::-webkit-search-cancel-button { display: none; }
.qp-pop-filter-clear { position: absolute; right: 4px; font-size: var(--fs-emphasis);
  color: var(--tx-dim); cursor: pointer; padding: 4px 8px; min-width: 30px; min-height: 30px;
  border: 0; border-radius: var(--r-pill); background: none; }
.qp-pop-filter-clear:hover { color: var(--tx-hi); background: var(--bg2); }
.qp-pop-viewport { max-height: 260px; overflow-y: auto; overscroll-behavior: contain; }
.qp-pop-no-match { padding: 14px 12px; font-size: var(--fs-body); color: var(--tx-dim);
  text-align: center; }
.qp-select-item { padding: 7px 12px; font-size: var(--fs-body); color: var(--tx);
  cursor: pointer; border-radius: var(--r-m); }
.qp-select-item[data-highlighted] { background: var(--bg2); color: var(--cyan); }
</style>
