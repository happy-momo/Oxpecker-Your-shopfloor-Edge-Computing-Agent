// TERM_INFO — the authoritative vocabulary behind the HMI's domain terms.
// Each entry's text is grounded in the backend's ACTUAL computation; the
// comment above every term cites the exact code that defines it, so future
// edits can re-verify the copy against the implementation (绝对正确契约:
// 描述事实必须来自项目与代码，改代码必须同步改这里).
//
// Sources (as of 0.8.2):
//   - oxpecker/analytics/gates.py: trust_from_state / classify_snapshot_state
//   - oxpecker/analytics/engine.py: _compute_coverage / _overall_level / metric level ladder
//   - oxpecker/config/model.py: coverage_threshold / max_empty_windows / data_freshness_s / min_samples / persist
//   - hmi/src/theme/meta.ts: stateMeta/levelMeta/trustMeta label spelling

export interface TermInfo {
  title: string
  lines: string[]
}

export const TERM_INFO: Record<string, TermInfo> = {
  // gates.py:127-135 trust_from_state — the only trust mapping, applied to
  // the snapshot's classified state; the HMI renders its output vocabulary
  // (meta.ts trustMeta: full→高可信 / partial→中可信 / low/none→低可信).
  trust: {
    title: '可信度（trust）',
    lines: [
      '衡量当前数据是否足以支撑 AI 解读的确定性判定，由设备状态决定，与阈值告警无关。',
      '后端映射（gates.py trust_from_state）：正常 → 高可信（full）；数据不足（覆盖率低于阈值）→ 中可信（partial）；样本不足 → 低可信（low）；离线/过期/未知 → 低可信（none）。',
      '可信度不达标时，AI 解读会被读取门禁拦截，页面显示数据事实而不给出解读。',
    ],
  },

  // engine.py:487-500 _compute_coverage — coverage = sanitized samples /
  // expected, expected = window_s / sample_freq_s; config coverage_threshold
  // (default 0.8) is what flips healthy → partial.
  coverage: {
    title: '覆盖率（coverage）',
    lines: [
      '本采样窗口内实际收到的样本数 ÷ 期望样本数。期望样本数 = 窗口时长 window_s ÷ 采样频率 sample_freq_s。',
      '覆盖率低于配置阈值（默认 80%，config 中 coverage_threshold）时设备状态为「数据不足」，可信度降为中可信。',
      '重复样本与窗口外样本会在计算前剔除，不会虚增覆盖率（engine.py sanitize）。',
    ],
  },

  // gates.py:92-124 classify_snapshot_state precedence chain
  state: {
    title: '设备状态（state）',
    lines: [
      '按优先级判定：计划停机 > 离线（连续空窗 ≥ 3，max_empty_windows）> 过期（数据年龄超过 data_freshness_s，默认 3600s）> 数据状态。',
      '正常（healthy）= 状态良好且覆盖达标；数据不足（partial/insufficient）= 有数据但覆盖率低于阈值或样本过少。',
      '离线/过期时判定冻结，只显示数据事实；未知 = 无任何数据。',
    ],
  },

  // engine.py:296-300 band ladder + L260-266 coverage gate before band logic
  level: {
    title: '指标等级（level）',
    lines: [
      '指标值相对阈值带的判定：越出严重带 → 严重（critical）；越出警告带 → 警告（warn）；带内 → 正常（info）。',
      '判定采用持续性规则（persist，默认 1）：连续越界才算，瞬时毛刺不触发。',
      '样本数低于 min_samples 时等级为「数据不足」而非正常——稀疏数据永不显示为正常。',
    ],
  },

  // gates.py freshness helpers + config data_freshness_s default 3600
  dataAge: {
    title: '数据年龄',
    lines: [
      '最新采样窗口结束时刻距现在的时长。超过 data_freshness_s（默认 3600 秒）即判定为过期（stale），显示为警告色。',
      '过期状态下判定冻结：AI 不再解读，等待新数据恢复。',
    ],
  },

  // report/badge.py front-matter + ScopeBadge.vue provenance block
  dataScope: {
    title: 'DATA-SCOPE 数据范围',
    lines: [
      '报告引用的机器生成事实范围（样本数、覆盖率、时间窗、Provider、数据源、降级标记），由确定性分析层生成，非 AI 结论。',
      '低可信/不完整/已降级数据的报告会在页脚标注提示，结论需谨慎。',
    ],
  },
}

export type TermKey = keyof typeof TERM_INFO
