<script setup lang="ts">
// CoverageBar — sample coverage readout: mono % + 4px fill bar + optional
// sample count. Tone per the brief: >=80 cyan / >=50 warn / else crit.
//
// `coverage` accepts a 0–1 fraction (backend snapshot coverage is a fraction)
// or a 0–100 percentage — the thresholds apply to the percentage form.
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{ coverage: number; samples?: number }>(),
  { samples: undefined },
)

const pct = computed(() => {
  const v = Number(props.coverage) || 0
  const p = v <= 1 ? v * 100 : v
  return Math.round(Math.min(Math.max(p, 0), 100))
})
const color = computed(() =>
  pct.value >= 80 ? 'var(--cyan)' : pct.value >= 50 ? 'var(--warn)' : 'var(--crit)')
</script>

<template>
  <span class="cb mono" role="img" :aria-label="$t('coverage.ariaLabel', { pct })" :title="$t('coverage.title')">
    <span class="cb-track"><span class="cb-fill" :style="{ width: pct + '%', background: color }" /></span>
    <span class="cb-num" :style="{ color }">{{ pct }}<span class="cb-pct">%</span></span>
    <span v-if="samples !== undefined" class="cb-samples" :title="$t('coverage.samplesTitle', { n: samples })">{{ samples }}<span class="cb-unit"> {{ $t('coverage.samples') }}</span></span>
  </span>
</template>

<style scoped>
.cb { display: inline-flex; align-items: center; gap: 7px; min-width: 0; }
.cb-track { width: 44px; height: 5px; background: var(--bg3); border-radius: var(--r-pill);
  overflow: hidden; flex-shrink: 0; box-shadow: inset 0 1px 2px rgba(2, 6, 12, 0.5); }
.cb-fill { display: block; height: 100%; border-radius: var(--r-pill);
  transition: width .3s var(--ease-out); }
.cb-num { font-size: var(--fs-body); font-weight: 600; font-variant-numeric: tabular-nums; line-height: 1; white-space: nowrap; }
.cb-pct { font-size: var(--fs-meta); opacity: .85; }
.cb-samples { font-size: var(--fs-meta); color: var(--tx-dim); font-variant-numeric: tabular-nums; white-space: nowrap; }
.cb-unit { opacity: .9; }
</style>
