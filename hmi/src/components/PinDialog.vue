<script setup lang="ts">
import { ref, watch } from 'vue'
import {
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogOverlay,
  AlertDialogPortal,
  AlertDialogRoot,
  AlertDialogTitle,
} from 'reka-ui'
import { i18n } from '../i18n'

const props = defineProps<{
  open: boolean
  busy?: boolean
  authError?: string
}>()
const emit = defineEmits<{
  (e: 'cancel'): void
  (e: 'submit', pin: string): void
}>()

const pin = ref('')
const error = ref('')

watch(() => props.open, (open) => {
  if (open) {
    pin.value = ''
    error.value = ''
  }
})

function submit(): void {
  if (props.busy) return
  const value = pin.value.trim()
  if (!value) {
    error.value = i18n.global.t('pin.required')
    return
  }
  emit('submit', value)
}
</script>

<template>
  <AlertDialogRoot :open="open" @update:open="(v: boolean) => { if (!v) emit('cancel') }">
    <AlertDialogPortal>
      <AlertDialogOverlay class="pin-ov" />
      <AlertDialogContent class="pin-dialog">
        <AlertDialogTitle class="pin-title">{{ $t('pin.title') }}</AlertDialogTitle>
        <AlertDialogDescription class="pin-desc">
          {{ $t('pin.body') }}
        </AlertDialogDescription>
        <label class="pin-label">
          <span class="pin-field-label">PIN</span>
          <input
            v-model="pin"
            class="pin-input mono"
            type="password"
            autocomplete="current-password"
            inputmode="numeric"
            autofocus
            @input="error = ''"
            @keydown.enter.prevent="submit"
          />
        </label>
        <p v-if="error || authError" class="pin-error">{{ error || authError }}</p>
        <div class="pin-actions">
          <AlertDialogCancel as-child>
            <button type="button" class="pin-btn" :disabled="busy" @click="emit('cancel')">{{ $t('common.cancel') }}</button>
          </AlertDialogCancel>
          <button type="button" class="pin-btn pin-btn-primary" :disabled="busy" @click="submit">
            {{ busy ? $t('pin.verifying') : $t('common.confirm') }}
          </button>
        </div>
      </AlertDialogContent>
    </AlertDialogPortal>
  </AlertDialogRoot>
</template>

<style scoped>
.pin-ov { position: fixed; inset: 0; z-index: 79;
  background: rgba(2, 5, 10, 0.72); }
.pin-dialog { position: fixed; z-index: 80; left: 50%; top: 50%;
  width: 390px; max-width: calc(100vw - 32px); transform: translate(-50%, -50%);
  display: flex; flex-direction: column; gap: 10px; padding: 16px;
  background: var(--bg1); border: 1px solid var(--line-2); border-radius: var(--r-m);
  outline: none; }
.pin-title { margin: 0; font-size: 16px; color: var(--tx-hi); }
.pin-desc { margin: 0; font-size: var(--fs-body); line-height: 1.6; color: var(--tx); }
.pin-label { display: flex; flex-direction: column; gap: 5px; }
.pin-field-label { font-size: var(--fs-meta); color: var(--tx); font-weight: 600;
  letter-spacing: .08em; }
.pin-input { width: 100%; height: 40px; box-sizing: border-box;
  border: 1px solid var(--line-2); border-radius: var(--r-s);
  background: var(--bg2); color: var(--tx-hi); padding: 7px 10px; }
.pin-error { margin: 0; color: var(--crit); font-size: var(--fs-body); }
.pin-actions { display: flex; justify-content: flex-end; gap: 8px; }
.pin-btn { min-height: 36px; padding: 6px 12px; border: 1px solid var(--line);
  border-radius: var(--r-s); background: transparent; color: var(--tx); cursor: pointer; }
.pin-btn:disabled { opacity: .55; cursor: wait; }
.pin-btn-primary { border-color: rgba(59, 224, 216, .35); background: var(--cyan-dim);
  color: var(--cyan); }
</style>
