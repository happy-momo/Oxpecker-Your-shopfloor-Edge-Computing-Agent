<script setup lang="ts">
// AppRail — the 52px observatory navigation column (spec §2) + its <900px
// bottom tab-bar form (touch targets ≥44px, spec §8). It receives connection
// and alert state as props and reports navigation intent through emits.
//
// Desktop: icon buttons 32px, active = --bg2 fill + 1px inset cyan-25% border +
// cyan icon; optional DEMO flag on top; bottom block = LIVE conn + unacked-alert
// badge (crit red when >0) + two-line EDGE ADVISER wordmark.
// Narrow: same entries as a bottom bar (icons 44px+), no wordmark.
import { computed } from 'vue'
import { Gauge, Activity, BellRing, MessagesSquare, ScrollText, Settings } from '@lucide/vue'
import { RAIL_NAV } from '../router'
import { i18n, currentLocale } from '../i18n'
import LocaleSwitch from './LocaleSwitch.vue'
import type { Conn } from '../stores/runtime'
import ConnStatus from './ConnStatus.vue'

type RailIcon = 'overview' | 'assets' | 'alerts' | 'qa' | 'audit' | 'settings'

const props = withDefaults(
  defineProps<{
    alertsUnacked: number
    conn: Conn
    demo?: boolean
    lastEventAt?: number
    /** current route name ('asset-detail' folds onto the 'asset' entry) */
    current?: string
  }>(),
  { demo: false, lastEventAt: undefined, current: '' },
)

const emit = defineEmits<{
  (e: 'navigate', routeName: string): void
  (e: 'openQa'): void
}>()

const ICONS: Record<RailIcon, typeof Gauge> = {
  overview: Gauge,
  assets: Activity,
  alerts: BellRing,
  qa: MessagesSquare,
  audit: ScrollText,
  settings: Settings,
}

// reactive re-render on locale switch: entries rebuild when locale changes
const localeRef = computed(() => currentLocale())
const entries = computed(() =>
  RAIL_NAV.map((n) => ({
    name: n.name,
    label: i18n.global.t(n.labelKey),
    icon: ICONS[n.icon],
    // 'qa' is the drawer opener (never navigates); the rest are routes
    isQa: n.icon === 'qa',
  })),
)

// badge: crit red whenever there is at least one unacked alert (spec §5.7)
const badgeN = computed(() => (props.alertsUnacked > 99 ? '99+' : props.alertsUnacked || ''))
const badgeHot = computed(() => props.alertsUnacked > 0)

// active entry: the current route folded onto its rail entry (the asset detail
// route has its own name, but the rail highlights the single 资产 icon)
const activeName = computed(() => {
  const cur = props.current
  if (cur === 'asset-detail') return 'asset'
  return cur
})

/** component vocabulary → ConnStatus's prop vocabulary */
const connProp = computed<'online' | 'reconnecting' | 'connecting'>(() =>
  props.conn === 'online' ? 'online'
    : props.conn === 'reconnecting' ? 'reconnecting'
      : 'connecting',
)

function onEntry(name: string, isQa: boolean) {
  if (isQa) emit('openQa')
  else emit('navigate', name)
}
</script>

<template>
  <nav class="rail" :aria-label="localeRef && $t('rail.menu')">
    <div class="rail-top">
      <span v-if="demo" class="demo-flag" :title="$t('demo.banner')">DEMO</span>
      <LocaleSwitch class="rail-locale" />
    </div>

    <div class="rail-entries">
      <button
        v-for="e in entries"
        :key="e.name"
        type="button"
        class="rail-btn"
        :class="{ active: e.name === activeName }"
        :aria-current="e.name === activeName ? 'page' : undefined"
        :aria-label="e.label"
        :title="e.label"
        @click="onEntry(e.name, e.isQa)"
      >
        <component :is="e.icon" class="rail-ic" :size="17" :stroke-width="1.5" />
        <span v-if="e.name === 'alerts' && badgeHot" class="rail-badge mono">{{ badgeN }}</span>
      </button>
    </div>

    <div class="rail-foot">
      <ConnStatus :conn="connProp" :last-event-at="lastEventAt" class="rail-conn" />
      <span class="wordmark" aria-hidden="true"></span>
    </div>
  </nav>
</template>

<!-- desktop layout; the narrow bottom-tab form lives in the unscoped block below -->
<style scoped>
.rail {
  width: 60px;
  display: flex;
  flex-direction: column;
  align-items: stretch;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.015), rgba(255, 255, 255, 0)),
    var(--bg0);
  border-right: 1px solid var(--line);
  flex-shrink: 0;
  min-height: 0;
}

.rail-top { position: relative; display: flex; flex-direction: column; align-items: center;
  padding: 10px 0 6px; }
.demo-flag { writing-mode: vertical-rl; text-orientation: upright;
  font-family: var(--font-mono); font-size: 8px; letter-spacing: 1px; font-weight: 600;
  background: var(--crit); color: var(--bg0);
  border-radius: var(--r-s); padding: 5px 2px; margin-bottom: 6px; line-height: 1;
  box-shadow: 0 2px 10px rgba(255, 107, 94, 0.3); }

.rail-entries { display: flex; flex-direction: column; align-items: center; gap: 8px;
  padding: 12px 0; flex: 1; min-height: 0; overflow: hidden auto; scrollbar-width: none; }
.rail-entries::-webkit-scrollbar { display: none; }

.rail-btn { position: relative; width: 36px; height: 36px; flex-shrink: 0;
  display: inline-flex; align-items: center; justify-content: center;
  border: 1px solid transparent; border-radius: var(--r-pill); background: transparent;
  color: var(--tx-dim); cursor: pointer; padding: 0; appearance: none;
  -webkit-tap-highlight-color: transparent; transition: var(--motion); }
.rail-btn:hover { background: var(--bg2); color: var(--tx); }
.rail-btn:active { transform: scale(0.96); }
.rail-btn.active, .rail-btn[aria-current="page"] { background: var(--cyan-dim);
  color: var(--cyan); box-shadow: inset 0 0 0 1px rgba(70, 226, 219, 0.18), var(--shadow-glow-cyan); }

.rail-badge { position: absolute; top: 0; right: 0; min-width: 16px; height: 16px;
  padding: 0 4px; border-radius: var(--r-pill); background: var(--crit); color: var(--bg0);
  font-size: var(--fs-eyebrow); line-height: 16px; font-weight: 600; text-align: center;
  font-variant-numeric: tabular-nums; pointer-events: none;
  box-shadow: 0 1px 4px rgba(255, 107, 94, 0.4); }

.rail-foot { display: flex; flex-direction: column; align-items: center; gap: 8px;
  padding: 8px 0 12px; }
.rail-conn { max-width: 100%; }
.rail-conn :deep(.cs-label) { display: none; }
.rail-conn :deep(.cs-age) { display: none; }
.rail-conn :deep(.cs) { padding: 3px 6px; }
.rail-conn :deep(.cs-dot) { width: 6px; height: 6px; }
.wordmark { display: flex; flex-direction: column; align-items: center; gap: 2px;
  font-family: var(--font-mono); font-size: 6.5px; letter-spacing: .14em;
  color: var(--tx-dim); text-transform: uppercase; user-select: none; line-height: 1;
  margin-top: 2px; white-space: nowrap; }
.wordmark::before { content: 'EDGE'; }
.wordmark::after { content: 'ADVISER'; }
</style>

<style>
/* bottom tab-bar form <900px — an unscoped block because the mode class lives
   on App.vue's .shell (AppRail cannot media-query its own parent), while the
   media query itself must live in the component per the Task 4 brief.
   Touch targets 44px+ (spec §8). */
/* breakpoint: tablet→stack (project-wide 899.98px; phone grid = 699.98px,
   detail-tab side rail = 1099.98px; do not invent new widths) */
@media (max-width: 899.98px) {
  .mode-bottom .rail {
    width: 100%;
    height: 58px;
    order: 2;
    flex-direction: row;
    align-items: stretch;
    border-right: none;
    border-top: 1px solid var(--line);
  }
  /* rail-top stays IN the bar: absolute bottom:100% resolved against .shell
     (the nearest positioned ancestor) and stranded DEMO + locale above the
     viewport — unreachable on every phone/tablet. In-flow left cluster; the
     entries flex-grow into the middle, rail-foot closes the right edge. */
  .mode-bottom .rail-top { position: static; padding: 0 0 0 8px;
    flex-direction: row; gap: 6px; align-items: center; flex-shrink: 0; }
  .mode-bottom .demo-flag { writing-mode: horizontal-tb; text-orientation: initial;
    margin-bottom: 0; padding: 2px 5px; font-size: var(--fs-eyebrow); }
  .mode-bottom .rail-entries { flex-direction: row; justify-content: space-around;
    padding: 0 4px; overflow: visible; }
  .mode-bottom .rail-btn { width: 44px; height: 44px; align-self: center; }
  .mode-bottom .rail-btn .rail-ic { width: 20px; height: 20px; }
  .mode-bottom .rail-foot { flex-direction: row; padding: 0 8px; gap: 6px;
    align-items: center; }
  .mode-bottom .wordmark { display: none; }
  .mode-bottom .rail-conn { display: none; }
}

/* phone: 98px cluster + 6×44px icons + foot no longer fit 390px — drop the
   spacer idea, tighten gaps/padding, icons stay at the 44px touch minimum */
@media (max-width: 699.98px) {
  .mode-bottom .rail-top { padding-left: 6px; gap: 4px; }
  .mode-bottom .rail-entries { padding: 0 2px; gap: 0; }
  .mode-bottom .rail-foot { padding: 0 6px 0 0; }
}
</style>
