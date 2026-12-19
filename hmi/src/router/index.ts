import { watch } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import { i18n, currentLocale } from '../i18n'
import type { RouteLocationGeneric, RouteRecordRaw } from 'vue-router'

// Route table per the new IA (spec §4): 5 top-level pages + the asset detail
// page. The old /reports /knowledge /assets /feedback /monitor /asset-hub
// top-level entries are gone (their content lives inside asset detail tabs, the
// alerts page, or the QA drawer). The catchall keeps legacy deep-links from
// dying in a router-warning void: it renders NotFound (blank panel) so a
// bookmarked old URL at least paints the shell.
//
// QA has NO route: the rail's 问答 entry opens the global drawer (AppRail
// emits open-qa, never navigates) — a pin button on the drawer docks it as a
// non-modal side panel for ask-while-watching. A separate fullscreen /qa view
// was unreachable dead code and has been removed.
//
// Every view is a lazy import. The view FILES exist as minimal placeholders
// (Task 4 step 1: 占位视图先建 views/*.vue 最小骨架逐个 Task 填充) — later
// tasks fill them in (Overview T5, AssetDetail T6/T7, Qa T8, Alerts T9,
// Audit/Settings T10).

/** The 6 rail entries in display order; AppRail renders from this list. */
export const RAIL_NAV: Array<{
  name: string
  /** i18n key under rail.* — AppRail renders it through t() */
  labelKey: string
  icon: 'overview' | 'assets' | 'alerts' | 'qa' | 'audit' | 'settings'
}> = [
  { name: 'overview', labelKey: 'rail.overview', icon: 'overview' },
  { name: 'asset', labelKey: 'rail.asset', icon: 'assets' },
  { name: 'alerts', labelKey: 'rail.alerts', icon: 'alerts' },
  { name: 'qa', labelKey: 'rail.qa', icon: 'qa' },
  { name: 'audit', labelKey: 'rail.audit', icon: 'audit' },
  { name: 'settings', labelKey: 'rail.settings', icon: 'settings' },
]

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'overview',
    component: () => import('../views/Overview.vue'),
    meta: { titleKey: 'navTitles.overview' },
  },
  {
    // no default param: the rail's entry lands here and the view picks the
    // first asset from the runtime store — a client-side guess must not bake a
    // fake :assetId into the URL
    path: '/asset',
    name: 'asset',
    component: () => import('../views/AssetDetail.vue'),
    meta: { titleKey: 'navTitles.asset' },
  },
  {
    path: '/asset/:assetId',
    name: 'asset-detail',
    component: () => import('../views/AssetDetail.vue'),
    meta: { titleKey: 'navTitles.asset' },
  },
  {
    path: '/alerts',
    name: 'alerts',
    component: () => import('../views/Alerts.vue'),
    meta: { titleKey: 'navTitles.alerts' },
  },
  // /qa (fullscreen Qa.vue) removed 0.8.2: it was unreachable from the UI
  // (the rail opens the drawer instead) — the catchall renders NotFound for
  // any stale bookmark.
  {
    path: '/audit',
    name: 'audit',
    component: () => import('../views/Audit.vue'),
    meta: { titleKey: 'navTitles.audit' },
  },
  {
    path: '/settings',
    name: 'settings',
    component: () => import('../views/Settings.vue'),
    meta: { titleKey: 'navTitles.settings' },
  },
  // ─── legacy deep-link redirects (0.4.x bookmarks) ──────────────────────────
  // The IA collapsed 11 pages into 5 + asset tabs; old bookmarks must land on
  // the nearest replacement instead of the near-blank NotFound panel.
  { path: '/monitor', redirect: { name: 'asset' } },
  { path: '/monitor/:assetId', redirect: (to: RouteLocationGeneric) =>
      ({ name: 'asset-detail', params: { assetId: to.params.assetId } }) },
  { path: '/asset-hub', redirect: { name: 'asset' } },
  { path: '/asset-hub/:assetId', redirect: (to: RouteLocationGeneric) =>
      ({ name: 'asset-detail', params: { assetId: to.params.assetId } }) },
  { path: '/reports', redirect: { name: 'asset' } },
  { path: '/knowledge', redirect: { name: 'asset' } },
  { path: '/feedback', redirect: { name: 'asset' } },
  { path: '/assets', redirect: { name: 'asset' } },
  { path: '/runlog', redirect: { name: 'audit' } },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('../views/NotFound.vue'),
    meta: {},
  },
]

export const router = createRouter({
  history: createWebHistory('/dist/'),
  routes,
})

// document.title per page — one central hook instead of per-view boilerplate.
// Title text is locale-dependent: afterEach renders it from the route's
// titleKey and the locale watcher re-renders it when the operator switches.
function applyTitle(): void {
  const key = router.currentRoute.value?.meta?.titleKey as string | undefined
  document.title = key ? `${i18n.global.t(key)} · Oxpecker` : 'Oxpecker'
}
router.afterEach(applyTitle)
watch(currentLocale, () => applyTitle())

// Stale-chunk guard: after an image rebuild the open tab still references the
// previous bundle's hashed chunks — lazy route imports 404 and navigation
// silently dies (live-journey finding). Reload once onto the target route; the
// sessionStorage flag bounds it to a single attempt so a genuinely broken
// build surfaces the error instead of looping.
router.onError((error, to) => {
  const msg = error instanceof Error ? error.message : String(error)
  if (/Failed to fetch dynamically imported module|Importing a module script failed|Unable to preload CSS/i.test(msg)) {
    const key = 'oxpecker_chunk_reload'
    if (sessionStorage.getItem(key) !== to.fullPath) {
      sessionStorage.setItem(key, to.fullPath)
      window.location.assign(router.resolve(to).href)
    }
  }
})
router.afterEach(() => {
  sessionStorage.removeItem('oxpecker_chunk_reload')
})
