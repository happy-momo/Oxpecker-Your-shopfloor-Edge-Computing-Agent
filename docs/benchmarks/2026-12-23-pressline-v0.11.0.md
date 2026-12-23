# 冲压线质量证据 — v0.11.0 实测报告（2026-12-23）

`oxpecker benchmark --llm` 在开发工作站上的一次完整真跑归档。矩阵与延迟表为
`benchmark-report.md` 原文；运行环境与诚实披露为本归档补充。

## 运行环境（可复现三要素）

- **版本**: Oxpecker 0.11.0（仓库 checkout，`simulation/pressline` 同版本）
- **模型**: Ollama `qwen3.5:4b`（preset `ollama-qwen`，temperature 0.1，
  routine 通道 timeout 300s / max_tokens 2048）——本地生产质量档，非云端模型
- **命令**: `oxpecker benchmark <config> --llm --cases 1
  --scenarios healthy,wear,crash,story,network,estop --seeds 42,7,2026`
  （默认每场景 1800s × 60s 窗口 × 8 设备 = 4320 窗口）
- **LLM 抽样**: 分层 153 例（incident + nominal），判读为确定性关键词规则，
  reviewer 仅兜底；LLM 层耗时约 90 分钟（单卡本地推理）
- **确定性层**: 同 seed 重跑逐字节一致（固定回放纪元 2026-01-01 UTC）；
  LLM 层温度 0.1 但非贪心解码，回答文本不保证逐字复现——矩阵统计口径可复现

## 结果总览

- **引擎层（矩阵 A）**: 误报率 FPR **0.0%**（0/3027），漏报率 FNR **13.2%**
  （79/600），precision 100%
- **LLM 层（矩阵 B）**: FPR **1.7%**（2/115），FNR **5.6%**（1/18），
  与引擎层一致率 **96.9%**
- **检测延迟**: die_crash / overheat 60–120s（1–2 个窗口）；wear 渐进劣化
  180–780s（越阈需要时间，液压站磨损斜坡最缓）

### 漏报去哪了（引擎层 79 个 FN 全量归因）

全部是 **wear 渐进劣化的越阈前窗口**：hydraulic 61（story 34 + wear 27）、
press_op20 15（story 9 + wear 6）、robot_out overheat 3。故障已注入但信号尚未
越过 warn 带——引擎按带判级，不做无证据的预言。crash（突发崩刃）三 seed 全部
60s 内检出，recall 100%。

### LLM 层 3 个错例（诚实列举）

- FP×2：crash/press_op20 与 network/press_op20 的首窗口（均为健康设备），
  模型把正常波动解读出报警意味——引擎层同窗口均判 nominal
- FN×1：story/press_op20 wear 越阈早期窗口，模型判读偏保守

## 本次证据生产暴露并修复的两个真缺陷

1. **crash 崩刃信号不可检**（`simulation/pressline/model.py`）：原崩刃特征是
   每冲次约 1s 的窄脉冲，1s 设备采样下每冲次只落 1 个孤立超带样本，被引擎
   persist≥3 连续段过滤正当抹掉——真值 fault 而引擎永远 nominal。修复为
   持续基线抬升（电流 +160A、振动 +2.2mm/s）+ 保留冲次尖峰；healthy 零误报
   不变，crash 三 seed 全部 60s 检出（上表）。
2. **真值标注瞬时探针缺陷**（`oxpecker/eval/benchmark.py`）：原按窗口结束时刻
   探针判 planned，急停 [30,150) 与窗口 [120,180) 的跨界窗口被误标 nominal，
   重启瞬态被记成 12 个"误报"。修复为**区间重叠判定**（与调度器逐 tick 判
   planned 的语义对齐）。本报告数字为修复后口径：LLM 回答基于快照指标（修复
   不触碰指标，离线复算证实 overall_level 零变化），故复用同批真实回答离线
   重标注，未重跑 LLM；修复后的 harness 直接运行即得同口径结果。

## 报告原文（benchmark-report.md）

- 版本: 0.11.0
- 场景: healthy, wear, crash, story, network, estop
- Seeds: 42, 7, 2026
- 窗口: 4320 个 × 60s（每场景时长 1800s，设备 8 台）
- 真值分布: nominal=3528, fault=600, planned=102, data_fault=90
- 真值来源: `simulation/pressline/model.py` 的 fault_code/mode（seed 决定，纯函数）

### 矩阵 A — 确定性引擎层（零 LLM）

| TP | FP | FN | TN | 计分样本 | 豁免/不计分 | Precision | Recall | 误报率 FPR | 漏报率 FNR |
|---|---|---|---|---|---|---|---|---|---|
| 521 | 0 | 79 | 3027 | 3627 | 693 | 100.0% | 86.8% | 0.0% | 13.2% |

### 矩阵 B — LLM 判断层（真实模型）

| TP | FP | FN | TN | 计分样本 | 豁免/不计分 | Precision | Recall | 误报率 FPR | 漏报率 FNR |
|---|---|---|---|---|---|---|---|---|---|
| 17 | 2 | 1 | 113 | 133 | 20 | 89.5% | 94.4% | 1.7% | 5.6% |

- 模型 preset: ollama-qwen（实际 provider: ollama-qwen）
- 抽样: 153 例（分层：incident+nominal），与引擎层一致率 96.9%
- unclear/provider_failed 不入分母（诚实原则，同 eval 循环）

### 检测延迟（故障注入 → 首个告警窗口）

| 场景 | seed | 设备 | 故障 | 注入 t(s) | 延迟(s) | 故障窗口数 |
|---|---|---|---|---|---|---|
| crash | 7 | press_op30 | die_crash | 0 | 60 | 30 |
| crash | 42 | press_op30 | die_crash | 0 | 60 | 30 |
| crash | 2026 | press_op30 | die_crash | 0 | 60 | 30 |
| story | 7 | hydraulic | wear | 240 | 780 | 26 |
| story | 7 | press_op20 | wear | 60 | 240 | 29 |
| story | 7 | press_op30 | die_crash | 120 | 60 | 28 |
| story | 7 | robot_out | overheat | 180 | 120 | 27 |
| story | 42 | hydraulic | wear | 240 | 720 | 26 |
| story | 42 | press_op20 | wear | 60 | 240 | 29 |
| story | 42 | press_op30 | die_crash | 120 | 60 | 28 |
| story | 42 | robot_out | overheat | 180 | 120 | 27 |
| story | 2026 | hydraulic | wear | 240 | 720 | 26 |
| story | 2026 | press_op20 | wear | 60 | 240 | 29 |
| story | 2026 | press_op30 | die_crash | 120 | 60 | 28 |
| story | 2026 | robot_out | overheat | 180 | 120 | 27 |
| wear | 7 | hydraulic | wear | 0 | 600 | 30 |
| wear | 7 | press_op20 | wear | 0 | 180 | 30 |
| wear | 42 | hydraulic | wear | 0 | 600 | 30 |
| wear | 42 | press_op20 | wear | 0 | 180 | 30 |
| wear | 2026 | hydraulic | wear | 0 | 600 | 30 |
| wear | 2026 | press_op20 | wear | 0 | 180 | 30 |

### 每场景引擎层汇总

| 场景 | Precision | Recall | FPR | FNR | 计分样本 |
|---|---|---|---|---|---|
| healthy | — | — | 0.0% | — | 630 |
| wear | 100.0% | 81.7% | 0.0% | 18.3% | 630 |
| crash | 100.0% | 100.0% | 0.0% | 0.0% | 630 |
| story | 100.0% | 86.1% | 0.0% | 13.9% | 630 |
| network | — | — | 0.0% | — | 540 |
| estop | — | — | 0.0% | — | 567 |

> 复现：`oxpecker benchmark <config> --scenarios healthy,wear,crash,story,network,estop --seeds 42,7,2026`