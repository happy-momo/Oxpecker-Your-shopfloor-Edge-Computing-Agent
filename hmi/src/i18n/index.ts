// vue-i18n setup — browser-locale detection, localStorage persistence,
// and document title/lang sync.
//
// IMPORTANT (vitest): the unit tests run in a node environment with NO
// `localStorage`/`document`/`navigator`. Every browser API access below is
// guarded so importing this module in a test never throws.
import { createI18n } from 'vue-i18n'

import enUS from './locales/en-US.json'
import zhCN from './locales/zh-CN.json'

export type Locale = 'zh-CN' | 'en-US'

const STORAGE_KEY = 'ea_locale'

function storedLocale(): Locale | null {
  try {
    const s = localStorage.getItem(STORAGE_KEY)
    return s === 'zh-CN' || s === 'en-US' ? s : null
  } catch {
    return null // node env / storage disabled
  }
}

function browserLocale(): Locale | null {
  try {
    if (typeof navigator === 'undefined') return null
    const langs: string[] = navigator.languages?.length
      ? [...navigator.languages]
      : navigator.language
        ? [navigator.language]
        : []
    for (const l of langs) {
      if (l.toLowerCase().startsWith('zh')) return 'zh-CN'
      if (l.toLowerCase().startsWith('en')) return 'en-US'
    }
  } catch {
    /* noop */
  }
  return null
}

// Chinese-first plant operators get Chinese out of the box; everyone else
// (the open-source audience) gets English.
function detect(): Locale {
  return storedLocale() ?? browserLocale() ?? 'en-US'
}

// Message-schema generic gives compile-time key checking on both locales.
// Keep the locale JSON key sets identical — a missing key surfaces here as
// TS2719 (the two inferred schema types diverge) and cascades TS18046 across
// every i18n.global use.
type MessageSchema = typeof zhCN

export const i18n = createI18n<[MessageSchema], 'zh-CN' | 'en-US'>({
  legacy: false,
  locale: detect(),
  fallbackLocale: 'en-US',
  messages: { 'zh-CN': zhCN, 'en-US': enUS },
})

// Rerendered by the router afterEach + this watcher (title is locale-dependent).
let _titleForRoute: (() => void) | null = null
export function onLocaleChange(cb: () => void) {
  _titleForRoute = cb
}

export function setLocale(l: Locale) {
  (i18n.global.locale as unknown as { value: Locale }).value = l
  try {
    localStorage.setItem(STORAGE_KEY, l)
  } catch {
    /* node env / storage disabled */
  }
  if (typeof document !== 'undefined') {
    document.documentElement.lang = l
  }
  _titleForRoute?.()
}

export function currentLocale(): Locale {
  return (i18n.global.locale as unknown as { value: Locale }).value
}
