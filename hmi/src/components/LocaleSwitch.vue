<script setup lang="ts">
// Language toggle — a bare text button so it fits both the 52px rail and the
// settings panel. State lives entirely in i18n.global.locale (no store).
import { computed } from 'vue'

import { currentLocale, setLocale, type Locale } from '../i18n'

const locale = computed(() => currentLocale())
function toggle() {
  const next: Locale = locale.value === 'zh-CN' ? 'en-US' : 'zh-CN'
  setLocale(next)
}
</script>

<template>
  <button
    class="locale-switch"
    :aria-label="$t('common.locale')"
    :title="$t('common.locale')"
    @click="toggle"
  >
    <span :class="{ active: locale === 'zh-CN' }">中</span>
    <span class="sep">/</span>
    <span :class="{ active: locale === 'en-US' }">EN</span>
  </button>
</template>

<style scoped>
.locale-switch {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  border: none;
  background: transparent;
  color: var(--ea-text-dim, #888);
  font: inherit;
  font-size: 11px;
  padding: 4px 6px;
  cursor: pointer;
  border-radius: 6px;
}
.locale-switch:hover {
  color: var(--ea-text, #ddd);
  background: var(--ea-surface-2, rgba(255, 255, 255, 0.06));
}
.locale-switch .active {
  color: var(--ea-accent, #7ee0a3);
  font-weight: 600;
}
.locale-switch .sep {
  opacity: 0.5;
}
</style>
