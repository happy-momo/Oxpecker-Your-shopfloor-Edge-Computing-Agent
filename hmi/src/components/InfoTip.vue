<script setup lang="ts">
// InfoTip — inline terminology helper (usability pass): a small question-mark
// icon next to a domain term (trust / coverage / state …) that pops the term's
// authoritative explanation on hover. theme/terms.ts declares the key layout;
// the copy lives in i18n locales (terms.*) and is grounded in the backend's
// actual computation — see terms.ts comments for the code references.
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { TooltipContent, TooltipPortal, TooltipProvider, TooltipRoot, TooltipTrigger } from 'reka-ui'
import { CircleQuestionMark } from '@lucide/vue'
import { TERM_INFO } from '../theme/terms'

const props = withDefaults(
  defineProps<{
    /** which terms.ts entry to show */
    term: keyof typeof TERM_INFO
    /** hide the icon's border (dense rows still need the affordance) */
    bare?: boolean
  }>(),
  { bare: false },
)

const { t } = useI18n()
const title = computed(() => t(TERM_INFO[props.term].titleKey))
const lines = computed(() => TERM_INFO[props.term].lineKeys.map((k) => t(k)))
</script>

<template>
  <TooltipProvider :delay-duration="200">
    <TooltipRoot>
      <TooltipTrigger as-child>
        <button
          type="button"
          class="it"
          :class="{ 'it-bare': bare }"
          :aria-label="$t('common.explain', { title })"
        >
          <CircleQuestionMark :size="12" :stroke-width="1.75" />
        </button>
      </TooltipTrigger>
      <TooltipPortal>
        <TooltipContent class="it-tip" :side-offset="6">
          <span class="it-tip-title">{{ title }}</span>
          <span v-for="(l, i) in lines" :key="i" class="it-tip-line">{{ l }}</span>
        </TooltipContent>
      </TooltipPortal>
    </TooltipRoot>
  </TooltipProvider>
</template>

<style scoped>
.it {
  position: relative;
  /* lift the whole button (incl. its hit overlay) above later flex siblings —
     without this, neighbours paint over the bottom/right half of the overlay */
  z-index: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  flex-shrink: 0;
  border: 1px solid var(--line-2);
  border-radius: 50%;
  background: none;
  color: var(--tx-dim);
  cursor: help;
  vertical-align: middle;
}
/* the 16px circle keeps dense rows tight, but the HIT area extends to 24px
   (WCAG 2.5.8 minimum) via a transparent overlay — visual rhythm unchanged */
.it::after { content: ''; position: absolute; inset: -4px; border-radius: 50%; }
.it:hover { color: var(--cyan); border-color: var(--cyan-dim); }
.it:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.it-bare { border-color: transparent; }
</style>

<style>
/* portal content escapes the scoped boundary (ported to <body>) — global
 * block, theme tokens only (same pattern as FleetSpectrum's .spec-tip) */
.it-tip {
  z-index: 60;
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-width: 320px;
  padding: 8px 10px;
  background: var(--bg2);
  border: 1px solid var(--line-2);
  border-radius: var(--r-s);
  font-size: var(--fs-body);
  line-height: 1.6;
  color: var(--tx);
}
.it-tip-title { color: var(--tx-hi); font-weight: 600; }
.it-tip-line { color: var(--tx); }
</style>
