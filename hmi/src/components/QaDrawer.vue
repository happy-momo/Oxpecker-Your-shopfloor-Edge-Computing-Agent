<script setup lang="ts">
// QaDrawer — the global right-side QA surface (spec §4/§5.4, root fix A: it
// carries the current asset context so QA never loses `?asset=` again).
//
// Two forms share one QaPanel body:
//  * modal drawer (default) — Reka Dialog, 420px panel slides in from the
//    right with a dimmed backdrop (the one place backdrop-filter is allowed,
//    spec §1.1). Focused Q&A, closes on ESC/outside.
//  * pinned dock — the pin button (wide screens only, App.vue guards narrow)
//    switches to a NON-modal fixed panel: no overlay, ESC does not close it,
//    the shell's main content yields 420px (App.vue margin), and the panel
//    survives route changes. Built for "ask while watching the chart" — the
//    modal overlay hiding the very data you want to ask about was the pain.
//    Switching forms re-mounts QaPanel: threads live in the pinia store
//    (localStorage), only the input draft and the allow-stale toggle reset
//    (a safe default) — acceptable for an explicit, rare action.
import { DialogPortal, DialogRoot, DialogContent, DialogOverlay, DialogTitle,
  DialogDescription, DialogClose } from 'reka-ui'
import { Pin, PinOff, X } from '@lucide/vue'
import { onBeforeUnmount, ref, watch } from 'vue'
import QaPanel from './QaPanel.vue'

const props = withDefaults(defineProps<{
  open: boolean
  assetId?: string
  /** dock mode: non-modal, no overlay, shell yields space, survives routes */
  pinned?: boolean
}>(), { pinned: false })

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'update:pinned', pinned: boolean): void
}>()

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

function togglePin(): void {
  emit('update:pinned', !props.pinned)
}
</script>

<template>
  <!-- ─── pinned dock: plain fixed panel, no dialog semantics ─────────────── -->
  <aside
    v-if="props.pinned && rendered"
    class="qd-panel qd-dock"
    :aria-label="$t('qa.deviceQaPinned')"
  >
    <header class="qd-head">
      <div class="qd-titles">
        <span class="eyebrow">{{ $t('qa.deviceQa') }}</span>
        <span class="qd-title">{{ props.assetId || $t('qa.selectAsset') }}</span>
        <span class="qd-desc">{{ $t('qa.drawerDesc') }}</span>
      </div>
      <div class="qd-actions">
        <button
          type="button" class="qd-pin is-on" :aria-label="$t('qa.unpinAria')"
          :title="$t('qa.unpin')" @click="togglePin"
        >
          <PinOff :size="15" :stroke-width="1.5" />
        </button>
        <button type="button" class="qd-x" :aria-label="$t('qa.closePanel')" @click="emit('close')">
          <X :size="16" :stroke-width="1.5" />
        </button>
      </div>
    </header>

    <div class="qd-body">
      <QaPanel :asset-id="props.assetId" />
    </div>
  </aside>

  <!-- ─── modal drawer (default): Reka Dialog ─────────────────────────────── -->
  <DialogRoot v-else :open="props.open" @update:open="(open: boolean) => { if (!open) emit('close') }">
    <DialogPortal v-if="rendered">
      <DialogOverlay class="qd-ov" />
      <DialogContent
        class="qd-panel"
        :aria-describedby="undefined"
        @escape-key-down="emit('close')"
      >
        <header class="qd-head">
          <div class="qd-titles">
            <span class="eyebrow">{{ $t('qa.deviceQa') }}</span>
            <DialogTitle class="qd-title">
              {{ props.assetId || $t('qa.selectAsset') }}
            </DialogTitle>
            <DialogDescription class="qd-desc">
              {{ $t('qa.drawerDesc') }}
            </DialogDescription>
          </div>
          <div class="qd-actions">
            <button
              type="button" class="qd-pin" :aria-label="$t('qa.pinAria')"
              :title="$t('qa.pinTitle')" @click="togglePin"
            >
              <Pin :size="15" :stroke-width="1.5" />
            </button>
            <DialogClose class="qd-x" :aria-label="$t('qa.closeDrawer')">
              <X :size="16" :stroke-width="1.5" />
            </DialogClose>
          </div>
        </header>

        <div class="qd-body">
          <QaPanel :asset-id="props.assetId" />
        </div>
      </DialogContent>
    </DialogPortal>
  </DialogRoot>
</template>

<style scoped>
.qd-ov { position: fixed; inset: 0; background: rgba(2, 5, 10, 0.5);
  backdrop-filter: blur(4px); -webkit-backdrop-filter: blur(4px); z-index: 60;
  animation: qd-ov-in var(--dur-3) var(--ease-out); }

@keyframes qd-ov-in { from { opacity: 0; } to { opacity: 1; } }

.qd-panel {
  /* max-width 100% NOT 100vw: 100vw includes the scrollbar lane reserved by
     html's scrollbar-gutter:stable — on narrow viewports the over-constrained
     right-anchored box sticks out past the LEFT edge (same fix as TriageDrawer) */
  position: fixed; top: 0; right: 0; bottom: 0; width: 420px; max-width: 100%;
  display: flex; flex-direction: column;
  background: var(--glass-strong);
  backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px);
  border-left: 1px solid rgba(30, 53, 82, 0.6); outline: none; z-index: 61;
  box-shadow: -8px 0 40px rgba(2, 6, 12, 0.5);
  animation: qd-in var(--dur-3) var(--ease-spring); }

@keyframes qd-in { from { transform: translateX(48px); opacity: 0; }
  to { transform: none; opacity: 1; } }

@keyframes qd-out { from { transform: none; opacity: 1; }
  to { transform: translateX(48px); opacity: 0; } }

.qd-head { display: flex; align-items: flex-start; justify-content: space-between;
  gap: 10px; padding: 14px 16px; border-bottom: 1px solid var(--line-soft); flex-shrink: 0; }
.qd-titles { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.qd-title { margin: 0; font-size: 15px; font-weight: 600; color: var(--tx-hi);
  font-family: var(--font-mono); letter-spacing: 0.5px; }
.qd-desc { font-size: var(--fs-body); color: var(--tx-dim); line-height: 1.5; }

.qd-actions { display: flex; gap: 6px; flex-shrink: 0; }
.qd-pin, .qd-x { width: 34px; height: 34px; display: inline-flex;
  align-items: center; justify-content: center; border: 1px solid var(--line);
  border-radius: var(--r-pill); background: transparent; color: var(--tx-dim);
  cursor: pointer; padding: 0; transition: var(--motion); }
.qd-pin:hover, .qd-x:hover { background: var(--bg2); color: var(--tx-hi); }
.qd-pin:active, .qd-x:active { transform: scale(0.94); }
.qd-pin.is-on { color: var(--cyan, #35c9dd); border-color: var(--line-2);
  background: rgba(70, 226, 219, 0.08); }

.qd-body { flex: 1; min-height: 0; overflow: hidden auto; padding: 14px; }
</style>

<style>
/* data-state driven exit phase: the scoped block owns the open-state styles,
   this global block handles Reka's closed phase + reduced motion. */
.qd-panel[data-state="closed"] { animation: qd-out var(--dur-2) var(--ease-out) forwards; }

.qd-ov[data-state="closed"] { animation: qd-ov-out var(--dur-2) var(--ease-out) forwards; }
@keyframes qd-ov-out { from { opacity: 1; } to { opacity: 0; } }

@media (prefers-reduced-motion: reduce) {
  .qd-panel, .qd-ov { animation: none !important; }
}
</style>
