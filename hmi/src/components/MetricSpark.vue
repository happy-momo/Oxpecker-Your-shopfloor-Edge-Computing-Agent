<script setup lang="ts">
// MetricSpark — the compact per-metric trend row used by TabLive's overview
// mode (plan B: 概览→下钻). Hand-drawn SVG like Sparkline.vue, but bound to a
// MetricSpecMeta so it can also paint the MINI threshold bands behind the
// line: warn/crit zones as 12% alpha rects (denser than the chart's 7% —
// a 28px-tall row needs a stronger wash to stay legible), plus the newest
// point's end-dot colored by live level. No ECharts instance — 50 rows stay
// cheap; the full chart is only mounted on expand.
import { computed } from 'vue'
import { EA_COLORS } from '../theme/echarts'
import type { MetricSpecMeta } from '../theme/meta'
import type { AlertLevel } from '../theme/meta'

const props = withDefaults(
  defineProps<{
    points: number[]
    spec: MetricSpecMeta
    level?: AlertLevel
  }>(),
  { level: 'ok' },
)

const W = 100
const H = 28
const PAD = 3

// finite values only — a null/NaN hole would collapse the path
const vals = computed(() =>
  (props.points || []).filter((v) => typeof v === 'number' && Number.isFinite(v)))

// ------------------------------------------------------------- mini bands --
// Edges mirror MetricChart.buildAreas: sorted unique finite thresholds; the
// tone of each gap follows the band its midpoint sits in. The spark
// normalizes to its own min/max, so band rects are drawn in VALUE space and
// mapped with the same y() — one coordinate system for line + bands.
const edges = computed(() => {
  const s = props.spec
  const raw = [s.crit_min, s.warn_min, s.norm_min, s.norm_max, s.warn_max, s.crit_max]
  return [...new Set(raw.filter((v): v is number => typeof v === 'number' && Number.isFinite(v)))]
    .sort((a, b) => a - b)
})

function bandColor(mid: number): string {
  const s = props.spec
  if (s.crit_min != null && mid < s.crit_min) return EA_COLORS.critBand
  if (s.crit_max != null && mid > s.crit_max) return EA_COLORS.critBand
  if ((s.warn_min != null && mid < s.warn_min)
    || (s.warn_max != null && mid > s.warn_max)) return EA_COLORS.warnBand
  return EA_COLORS.okBand
}

// gaps between thresholds as {from,to,color} in value space
const gaps = computed(() => {
  const e = edges.value
  const out: Array<{ from: number; to: number; color: string }> = []
  for (let i = 0; i < e.length - 1; i++) {
    out.push({ from: e[i], to: e[i + 1], color: bandColor((e[i] + e[i + 1]) / 2) })
  }
  return out
})

const hasLine = computed(() => vals.value.length >= 2)
const single = computed(() => vals.value.length === 1 ? vals.value[0] : null)

// normalized value-space → svg y — shared by polyline AND band rects
const yFor = computed(() => {
  const a = [...vals.value, ...edges.value]
  if (a.length < 2) return (v: number) => H / 2
  const min = Math.min(...a)
  const max = Math.max(...a)
  const span = max - min
  if (span === 0) return (v: number) => H / 2
  return (v: number) => PAD + (1 - (v - min) / span) * (H - PAD * 2)
})

const pts = computed(() => {
  const a = vals.value
  if (a.length < 2) return ''
  const y = yFor.value
  const x = (i: number) => (i / (a.length - 1)) * (W - PAD * 2) + PAD
  return a.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ')
})

const end = computed(() => {
  const a = vals.value
  if (!a.length) return null
  return { x: (W - PAD * 2) + PAD, y: yFor.value(a[a.length - 1]) }
})

// line/dot color follows the LIVE level — an excursion turns the spark
// itself amber/red so the row reads at a glance
const stroke = computed(() => {
  if (props.level === 'crit') return EA_COLORS.crit
  if (props.level === 'warn') return EA_COLORS.warn
  return EA_COLORS.cyan
})

const bandRects = computed(() => {
  const y = yFor.value
  return gaps.value.map((g) => {
    const y1 = y(g.from)
    const y2 = y(g.to)
    return {
      x: PAD, y: Math.min(y1, y2), width: W - PAD * 2, height: Math.abs(y2 - y1),
      color: g.color,
    }
  }).filter((r) => r.height > 0.5)
})
</script>

<template>
  <svg class="mspark" :viewBox="`0 0 ${W} ${H}`" preserveAspectRatio="none" aria-hidden="true">
    <rect v-for="(r, i) in bandRects" :key="i"
      :x="r.x" :y="r.y" :width="r.width" :height="r.height" :fill="r.color" />
    <polyline
      v-if="hasLine"
      :points="pts"
      fill="none"
      :stroke="stroke"
      stroke-width="1.5"
      stroke-linejoin="round"
      stroke-linecap="round"
      vector-effect="non-scaling-stroke"
    />
    <circle v-if="hasLine && end" :cx="end.x" :cy="end.y" r="1.8" :fill="stroke" />
    <circle v-else-if="single !== null" :cx="W / 2" :cy="H / 2" r="1.8" :fill="stroke" />
  </svg>
</template>

<style scoped>
.mspark { display: block; width: 100%; height: 28px; }
</style>
