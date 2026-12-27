// Shared chart palette — PURE constants, no echarts import.
// MetricSpark (hand-drawn SVG) needs these colors without pulling the echarts
// runtime into the entry chunk; the ea-obs theme registration lives in
// theme/echarts.ts and is imported only by the ECharts consumer (MetricChart).
// All hex values are copied verbatim from src/theme/tokens.css (spec §1).

// tokens.css values (kept in sync by hand; tokens.css is the source of truth)
const COLORS = {
  textHi: '#E9F2FC',   // --tx-hi
  text: '#9FB4CC',     // --tx
  textDim: '#5C7189',  // --tx-dim
  line: '#14243A',     // --line
  line2: '#1E3552',    // --line-2
  bg2: '#0C1626',      // --bg2
  bg3: '#101D30',      // --bg3
  cyan: '#46E2DB',     // --cyan
  ok: '#3DDC97',       // --ok
  warn: '#F5B84C',     // --warn
  crit: '#FF6B5E',     // --crit
}

/** Theme-layer hex palette (canvas/SVG cannot read CSS custom properties).
 *  Only this theme layer may hardcode hexes (same-source contract with
 *  tokens.css — meta.ts does the same for badge colors). */
export const CHART_COLORS = COLORS

/**
 * Hex palette for ECharts option objects. Band tints are the spec-mandated
 * 7% alpha (§5.2: warn rgba(245,184,76,.07) / crit rgba(255,107,94,.07));
 * the fill under the line is a cyan wash.
 */
export const EA_COLORS = {
  textHi: COLORS.textHi,
  text: COLORS.text,
  textDim: COLORS.textDim,
  line: COLORS.line,
  line2: COLORS.line2,
  cyan: COLORS.cyan,
  ok: COLORS.ok,
  warn: COLORS.warn,
  crit: COLORS.crit,
  cyanArea: 'rgba(70,226,219,0.12)',
  okBand: 'rgba(61,220,151,0.05)',
  warnBand: 'rgba(245,184,76,0.08)',
  critBand: 'rgba(255,107,94,0.08)',
} as const