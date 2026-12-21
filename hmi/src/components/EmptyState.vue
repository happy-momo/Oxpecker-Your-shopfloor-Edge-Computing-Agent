<script setup lang="ts">
// EmptyState — centered eyebrow-style caption + one "what to do" line (spec §2:
// 空状态不用插画，一句人话，如「暂无告警 — 全场判定正常」). An optional default
// slot hosts a CTA (重试 button on error states).
defineProps<{ label: string; hint?: string }>()
</script>

<template>
  <div class="es">
    <span class="es-label">{{ label }}</span>
    <span v-if="hint" class="es-hint">{{ hint }}</span>
    <slot />
  </div>
</template>

<style scoped>
.es { display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 6px; padding: 30px 16px; text-align: center;
  animation: es-in var(--dur-2) var(--ease-out); }
/* quiet settle when an empty state replaces a skeleton — no illustration, but
   the caption still arrives softly instead of popping in */
@keyframes es-in { from { opacity: 0; transform: translateY(4px); }
  to { opacity: 1; transform: none; } }
.es-label { font-size: var(--fs-body); letter-spacing: 1.5px;
  color: var(--tx); font-weight: 600; }
.es-hint { max-width: 65ch; font-size: var(--fs-body); color: var(--tx-dim); }
.es :slotted(button) { margin-top: 6px; border: 1px solid var(--line-2); background: var(--bg2);
  color: var(--tx); font-size: 12px; padding: 7px 20px; border-radius: var(--r-pill);
  cursor: pointer; min-height: 32px; transition: var(--motion); }
.es :slotted(button:hover) { border-color: var(--cyan-dim); color: var(--tx-hi);
  transform: translateY(var(--hover-lift)); box-shadow: var(--shadow-sm); }
.es :slotted(button:active) { transform: scale(0.96); }
</style>
