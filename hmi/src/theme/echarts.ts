// Shared ECharts deep-space observatory theme so charts and badges speak the
// same palette. Registered as a side-effect import of MetricChart.vue — the
// only registration point; every chart uses the "ea-obs" theme name.
// Palette constants live in chartColors.ts (pure, no echarts import) so SVG
// consumers like MetricSpark don't pull the echarts runtime into the entry
// chunk. echarts/core only: registerTheme lives on the core entry, so pulling
// the full 'echarts' bundle here would ship every chart type (~900KB).
import * as echarts from 'echarts/core'
import { CHART_COLORS as COLORS } from './chartColors'

echarts.registerTheme('ea-obs', {
  backgroundColor: 'transparent',
  color: [COLORS.cyan, COLORS.ok, COLORS.warn, COLORS.crit, COLORS.text],
  textStyle: { color: COLORS.text },
  axisPointer: {
    lineStyle: { color: COLORS.line2 },
    crossStyle: { color: COLORS.line2 },
    label: { backgroundColor: COLORS.bg3 },
  },
  legend: { textStyle: { color: COLORS.text } },
  grid: { left: 8, right: 16, top: 30, bottom: 8, containLabel: true },
  categoryAxis: {
    axisLine: { lineStyle: { color: COLORS.line } },
    axisTick: { show: false },
    axisLabel: { color: COLORS.text, fontSize: 10 },
    splitLine: { show: false },
  },
  valueAxis: {
    axisLine: { show: false },
    axisTick: { show: false },
    axisLabel: { color: COLORS.text, fontSize: 10 },
    splitLine: { lineStyle: { color: 'rgba(20,36,58,0.6)' } },
  },
  dataZoom: {
    backgroundColor: 'rgba(16,29,48,0.35)',      // --bg3 @ 0.35
    dataBackgroundColor: 'rgba(70,226,219,0.15)', // --cyan @ 0.15
    fillerColor: 'rgba(70,226,219,0.10)',         // --cyan @ 0.10
    handleColor: COLORS.cyan,
    textStyle: { color: COLORS.text },
  },
  tooltip: {
    backgroundColor: 'rgba(13,22,38,0.82)',        // --glass @ 0.82
    borderColor: COLORS.line2,
    textStyle: { color: COLORS.textHi, fontSize: 12 },
  },
  line: { lineStyle: { width: 2 } },
})
