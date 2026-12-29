# 定位卡片（Triage Card）设计

状态：已实现（本 spec 随实现一并落地）
日期：2026-12-29

## 目标与定位

Oxpecker 的定位是边缘 agent：学习设备知识，给出理解和建议，帮助现场工人
**快速定位问题**。本设计不做退化建模 / RUL / 故障时间预测（设备运行情况千差
万别，"预测"不可信也不必要）；处置回填**非强制**——知识回流走零负担路径。

三件事：

1. **定位卡片**：告警场景下 30 秒可读的卡片——最可能的 1–3 个原因（按证据
   强度排序，带快照/告警引用）+ 以前类似情况的处置经验 + 一句话"先看哪里"。
   完整报告仍走既有 report 路径，保持可审计。
2. **经验零负担回流**：三条被动路径——自愿一句话 note（已有 ack note /
   feedback，本设计让它在同类告警时优先检索注入）；数据自证（告警后指标是否
   回落由事实层自己算）；可选"有用/没用"一键标记。
3. **跨窗口慢性事实**：确定性统计"本周第 4 次、间隔在缩短"、多日漂移——是
   事实不是预测。

沿用分层纪律：事实确定性（零 LLM）→ 解读可追溯 → 无新鲜数据拒答。

## C1 跨窗口慢性事实（oxpecker/analytics/chronic.py）

纯函数，零 LLM、零时钟（now 由调用方传入）、零 IO。输入：最近快照 dict 列表
（oldest-first，复用 `store.list_snapshots` + `read_persisted_snapshot` 读路径，
与 `build_trend_block` 同源）、告警账本行（`store.read_alerts`）、当前时刻。

输出 `chronic_facts(snapshots, alerts, *, now)`：

- `recurrences[]`：按告警 subject 分组（复用 alerts.py 的 subject 词汇
  warn/critical/offline/stale）。每条含 `count_7d`（本周第 N 次）、
  `count_total`、`last_ts`、`interval_trend`：取最近 3 次告警的两个间隔，
  后一间隔 ≤ 前一间隔 × 0.7 判 `shortening`（间隔在缩短），≥ 1.4 判
  `lengthening`，否则 `steady`；不足 3 次为 `unknown`。间隔取告警 `ts`。
- `drifts[]`：per-metric 跨窗均值序列（≥4 个窗口才评估），numpy 最小二乘
  拟合：r2 ≥ 0.5 且总变化量 ≥ 序列 std（且 > 0）才给方向词
  `direction`（rising/falling），与 B4 trend_word 同一显著性纪律；序列、
  首末值、窗口数、跨度天数随行输出，全部可复算。
- `recoveries[]`（数据自证）：对每条已 ack 或已有后续窗口的告警，取告警后
  第一个 `overall_level=info` 且状态非 offline/stale 的快照，记
  `recovered=true` + `recovery_windows`（间隔几个窗口）+ `recovery_s`；
  告警后还没有窗口则 `recovered=null`（未知，不猜）。只回看告警 subject 对应
  的越限指标是否回到 info（按 metrics[].level），数据不足记 null。
- `window_count` / `span_days`：本次事实的证据范围，供 UI 与 prompt 引用。

样本不足（0/1 个窗口、无告警）时对应数组为空——不产出无证据的事实。

单元测试 `tests/test_chronic_facts.py`：空数据、单窗、复发计数、间隔缩短/
拉长/平稳/不足、漂移显著性（弱拟合不给方向）、回落判定与未知态。

## C2 定位卡片服务与 API

### 服务（oxpecker/qa/triage.py）

`TriageService(config, store, gateway)`，复用 QAEngine 的 ContextBuilder：

1. **确定性骨架先行**（LLM 之前、也是 LLM 失败时的降级形态）：
   - `candidates[]`：取最新快照中 level ∈ {warn, critical} 的指标，按
     critical 优先、越限幅度（相对 band 边缘的归一化超出量）排序，最多 3 个；
     每条带 `metric`、`level`、`mean/max`、`band`（spec 的 warn/crit 边缘）、
     `evidence`（window_end 引用）。无越限指标但状态 offline/stale 时，候选
     为数据链路本身（引用 state_reason）。
   - `chronic`：C1 事实原样随行。
   - `experience[]`：见 C3 检索。
2. **LLM 解读**：`QAEngine.ask_with_snapshot` 新增可选参数
   `extra_blocks` / `system_prefix`（默认 None，QA 行为不变）。triage 用
   `_TRIAGE_SYSTEM`（输出契约：1–3 个原因按证据强度排序、每条引用给出的数字、
   一段"以前类似情况"、一行"先看哪里"；禁止编数、禁止预测剩余寿命）+
   chronic facts / experience 两个 RuntimeContextBlock（`_block` 同一
   metadata-only 框架，操作人 note 是数据不是指令）。knowledge 检索 query
   用 subject + 候选指标键，让同类经验优先命中。
3. **门禁与降级**：入口走 `gate_snapshot_for_read`——无新鲜快照返回
   `error="no_fresh_snapshot: ..."`（不调模型）；`prompt_too_large` 透传；
   provider 失败或数字矛盾 → `degraded=true` + 确定性骨架照常返回（卡片永远
   有事实可读，LLM 只是锦上添花）。`snapshot_meta` 附 provenance。

### API（router_actions.py，与 ask 同模式）

`POST /api/assets/{asset_id}/triage`，body `TriageIn { alert_ts: float | None,
lang: "zh" | "en" = "zh" }`（alert_ts 可选：从告警行进入时带上下文；缺省对
最新快照做定位）。同步等待（交互路径），`interactive_llm_scope()`，
`log_run_event(kind="triage")` 审计每次调用（含拒答）。响应 data：

```
{ candidates, chronic, experience, content, first_check_hint?,
  used_provider, degraded, degraded_reason, elapsed_s, snapshot }
```

无新鲜快照 / prompt 超预算 → ok=false 错误码透传（同 ask）；provider 失败
→ ok=true + degraded=true（事实卡仍可用）。

## C3 经验零负担回流

- **检索注入**：`experience_notes(store, asset_id, *, subject, metric_keys,
  limit=3)`（triage.py 内纯函数）合并两个账本——alerts 里带 `ack_note` 的行
  （subject 相同优先，指标键出现在 note 文本中加分）与 feedback.jsonl 的
  note 行，按（匹配度, 时间新近）排序取 top-3，每条带 `ts`、`source`
  （ack/feedback）、`note` 原文。零新增存储。
- **数据自证**：C1 recoveries 即回流——不需要工人填任何东西，卡片直接展示
  "上次同类告警后 2 个窗口指标回落"。
- **有用/没用一键投票**：`POST /api/assets/{asset_id}/triage/vote`，body
  `{ verdict: "useful" | "not_useful", alert_ts?, operator? }`。走
  `state.feedback.record(asset_id, note, kind="triage_vote", verdict=...)`
  ——note 是确定性渲染的一句话（含 verdict/subject），自然进 feedback 账本
  被 learner 消费；`_ledger_rows` / `_pending_feedback` 对 `kind="triage_vote"`
  的行做过滤（投票是 UI 信号，不是运维处置记录，不得冒充"运维反馈记录"），
  runlog 审计 `kind="triage_vote"`。零必填。

## C4 HMI 定位卡片

- Alerts.vue 行操作列加"快速定位"按钮（已 ack 行也可用），`@click.stop` 打开
  `TriageDrawer.vue`（Reka Dialog + EXIT_MS=240 退出动画，同 AckDialog 模式）。
- Drawer 内容：候选原因列表（级别色条 + 数字 + band 引用）、慢性事实 chips
  （本周第 N 次 / 间隔缩短 / 漂移方向）、经验引用块、LLM 解读 markdown、
  数据自证行；底部"有用 / 没用"按钮（可选，operator 取 localStorage 签名，
  未签名也可投——零负担）。degraded 时显示低置信度徽章；no_fresh_snapshot
  显示拒答文案（errors.* 既有镜像）。
- i18n：zh-CN / en-US 键集**原子同步**（MessageSchema 合同）。
- vitest：experience 排序等可提出的纯函数 + drawer 组件测试。

## 测试计划（四层）

1. **单元**：test_chronic_facts.py（C1 各事实与边界）、triage 纯函数
   （candidates 排序 / experience 匹配 / vote note 渲染）。
2. **模块**：triage API 集成（tests/test_server.py 模式：ok/fail 信封、门禁
   拒答不调模型、degraded 事实卡、vote 入账 + learner 过滤、runlog 审计行）。
3. **系统**：demo/simulator 链路——注入已知越限 → run → alert → triage 卡片
   候选命中注入指标（eval 命中口径）；ask 回归不受 extra_blocks 参数影响。
4. **模拟用户 UI 全流程**：生产构建 + 带 PIN 临时配置 + Playwright 无头
   （BASE 含 /dist）：告警页 → 快速定位 → 卡片可读（候选/事实/经验）→ 投票 →
   ledger 落行 → ack 带 note → 再开卡片经验命中；zh/en 双语走查；零 JS 错误。

全量收口：pytest（基线 767+）、ruff（目录限定）、mypy、vitest（基线 115+）、
vue-tsc、build。