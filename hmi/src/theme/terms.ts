// TERM_INFO — the authoritative vocabulary behind the HMI's domain terms.
// Each entry's text is grounded in the backend's ACTUAL computation; the
// comment above every term cites the exact code that defines it, so future
// edits can re-verify the copy against the implementation (绝对正确契约:
// 描述事实必须来自项目与代码，改代码必须同步改这里).
//
// The user-facing copy lives in i18n locales under terms.* (zh + en); this
// module only declares WHICH terms exist and the key layout. When you change
// a computation cited below, update BOTH locale files' terms.<key> entries.
//
// Sources (as of 0.8.2):
//   - oxpecker/analytics/gates.py: trust_from_state / classify_snapshot_state
//   - oxpecker/analytics/engine.py: _compute_coverage / _overall_level / metric level ladder
//   - oxpecker/config/model.py: coverage_threshold / max_empty_windows / data_freshness_s / min_samples / persist
//   - hmi/src/theme/meta.ts: stateMeta/levelMeta/trustMeta label spelling

export interface TermInfo {
  /** i18n key for the tooltip heading (terms.<key>.title) */
  titleKey: string
  /** i18n keys for the explanation lines (terms.<key>.l1, l2, …) */
  lineKeys: string[]
}

// Term keys and their line counts — mirrors the terms.* blocks in
// locales/zh-CN.json and locales/en-US.json (keep all three in sync).
const TERM_LINES: Record<string, number> = {
  // gates.py trust_from_state — the only trust mapping, applied to the
  // snapshot's classified state (meta.ts trustMeta vocabulary).
  trust: 3,
  // engine.py _compute_coverage — sanitized samples / expected;
  // expected = window_s / sample_freq_s; coverage_threshold flips partial.
  coverage: 3,
  // gates.py classify_snapshot_state precedence chain
  state: 3,
  // engine.py band ladder + coverage gate before band logic
  level: 3,
  // gates.py freshness helpers + config data_freshness_s default 3600
  dataAge: 2,
  // report/badge.py front-matter + ScopeBadge.vue provenance block
  dataScope: 2,
}

export const TERM_INFO: Record<string, TermInfo> = Object.fromEntries(
  Object.entries(TERM_LINES).map(([key, n]) => [
    key,
    {
      titleKey: `terms.${key}.title`,
      lineKeys: Array.from({ length: n }, (_, i) => `terms.${key}.l${i + 1}`),
    },
  ]),
)

export type TermKey = keyof typeof TERM_INFO