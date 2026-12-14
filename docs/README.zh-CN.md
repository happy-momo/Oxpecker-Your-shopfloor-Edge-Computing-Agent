<div align="center">

<picture>
  <img width="512" height="360" alt="cover-oxpecker" src="https://github.com/user-attachments/assets/9b3ffdf9-aa03-41ed-9560-f452dd70e7fd" />
</picture>

# Oxpecker 中文说明

### 拒绝幻觉测量值的工业 LLM Agent。

**先用代码测量，再让 LLM 解释；数据不可信时，诚实拒绝。**
*Measure with code. Explain with an LLM. Refuse when the data can't be trusted.*

*设备本来就在产生数据。Oxpecker 把它变成可信的自然语言答案——
在无风扇边缘 PC 上运行，每个数字都可审计。*

[English](../README.md) · [为什么是 Oxpecker](#为什么是-oxpecker) · [快速开始](#快速开始) · [系统截图](#看它跑起来) · [技术架构](#技术架构) · [部署](#部署) · [设计文档](../DESIGN.md)

[![CI](https://img.shields.io/github/actions/workflow/status/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent?style=flat-square&label=release&color=0E9C97)](https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/releases)
[![Tests](https://img.shields.io/badge/tests-494%20passing-2ea44f?style=flat-square)](../tests/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](../LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../pyproject.toml)
[![Backend](https://img.shields.io/badge/Backend-FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)](../oxpecker/server/app.py)
[![HMI](https://img.shields.io/badge/HMI-Vue%203-42B883?style=flat-square&logo=vuedotjs&logoColor=white)](../hmi/)
[![Deploy](https://img.shields.io/badge/Deploy-Docker%20%7C%20systemd-2496ED?style=flat-square&logo=docker&logoColor=white)](../deploy/README.zh-CN.md)

**⭐ 如果你也认为“可信优先的工业 AI”值得做，点个 Star——它决定我们
下一步的方向，也让更多工程师发现这个项目。**

</div>

## 看它跑起来

一条命令，不需要模型账号、不需要厂内网络——离线演示自带五台设备的
机群：实时曲线、告警、问答、审计链路一应俱全：

```bash
docker run -p 8000:8000 ghcr.io/happy-momo/oxpecker:latest
# 浏览器打开 http://localhost:8000
```

| **设备总览** | **告警中心** |
|---|---|
| <img src="screenshots/overview.zh-CN.png" alt="Oxpecker 演示模式设备总览" width="100%"> | <img src="screenshots/alerts.zh-CN.png" alt="Oxpecker 演示模式告警中心" width="100%"> |

<img src="screenshots/asset-detail.zh-CN.png" alt="Oxpecker 演示模式资产详情——实时曲线、确定性判定、独立的 AI 解读" width="100%">

*截图来自预置数据的离线演示，数值为合成数据。界面支持简体中文与
English——[更多截图见下文](#系统截图)。*

| **事实** | **可信度** | **模型解读** | **系统运维** |
|---|---|---|---|
| NumPy 确定性快照 | 数据新鲜度与质量门禁 | 有界上下文、按任务路由 | FastAPI · Vue 3 · CLI |

> [!IMPORTANT]
> Oxpecker 用于辅助分析与观测，**不是安全控制器**。请由专业人员验证结果，并保持 PLC 联锁、保护跳闸和现场安全规程独立有效。

<img src="readme-hero-zh-CN.svg" alt="Oxpecker 工程图谱——证据先于推理" width="100%"/>

## 为什么是 Oxpecker

大多数工业 LLM 演示以同样的方式失败：原始时序直接进提示词，模型自信作答，
却没人能分辨答案背后的数据是否完整、新鲜、甚至是否存在。

Oxpecker 把**事实**与**解释**解耦：

- **事实由计算产生，不由生成产生。** 确定性 numpy 引擎把每个采集窗口转化为
  可审计的 `AnalyticsSnapshot`——统计量、超限区间、趋势、覆盖率、新鲜度。
  数字不经任何模型之手。
- **LLM 只负责解释。** 解释读取快照；它永远不能改写、编造或"生成"测量值。
- **数据质量门禁模型调用。** 缺失或过期数据在模型调用**之前**就中止流程，
  并记录原因。**诚实拒绝是特性**——在车间里，一个会说"我现在没有可信数据"
  的 Agent，比一个永远有答案的 Agent 更有价值。

**啄牛鸟停在犀牛背上，替它守望。** 它不操控犀牛——它观察，危险来临时第一个
尖叫。这正是本 Agent 对设备保持的契约：呈现观测事实、标注数据质量信号、
发出可检查的告警。

### 与常见方案对比

| | 原始时序直接喂 LLM | Grafana / SCADA 看板 | **Oxpecker** |
|---|---|---|---|
| 数字从哪里来 | 模型生成（可能幻觉） | 确定性 | **确定性 numpy——模型永远碰不到测量值** |
| 数据过期/缺失时 | 照样自信作答 | 面板留白，无解释 | **在模型调用前拒绝，原因入审计记录** |
| 自然语言答案 | ✅ 但不可信 | ❌ 只有图表 | ✅ 状态行、深度报告、问答——全部以快照为据 |
| 每次回答的成本 | 每个窗口都过模型 | 无模型成本 | **事实层零 token；例行工作交给免费本地 7B 模型** |
| 可审计性 | 最多留下提示词日志 | 面板历史 | **快照 JSON + 追加式审计账本 + git 版本化知识** |
| 了解每台设备 | ❌ | ❌ | ✅ 每资产 `MEMORY.md`、操作员反馈、质量门禁 |

Oxpecker 与现有 SCADA/Grafana 体系互补——在已有遥测之上叠加解读与知识层，
且永不向厂内写入。

## 适合谁 / 不适合谁

**适合：**

- 自动化与工艺工程师：希望在现有厂内遥测（OPC UA / Modbus / MQTT / REST）之上
  获得自然语言状态行和每日报告。
- 边缘 AI 开发者：在制造与 OT 环境构建 LLM Agent——在这里，幻觉出的测量值
  比"没有答案"更危险。
- 运维团队：需要**可审计**的观测能力——快照 JSON 作为事实依据、追加式审计
  账本、版本化知识——而不是黑盒。
- 工业观测平台开发者：想在普通边缘硬件上评估"连接器 → 确定性分析 →
  门禁 LLM → HMI"架构的团队。

**不适合：**

- **安全关键控制**。Oxpecker 永远不写 PLC，绝不能替代联锁、保护跳闸或急停。
- **高速闭环控制**。本系统是"窗口分析 + LLM 解读"，不是毫秒级控制回路。
- **合规级计量**。模型生成的叙述是需要人工复核的解释；快照才是事实依据，
  两者都应由专业人员验证。

## Agent 实际做什么

Oxpecker 在边缘主机上按资产运行一个闭环：

```
接入 → 采集 → 确定性分析 → 可信度门禁 → LLM 解读 → 报告 / 告警 / 学习
```

1. **接入** —— 通过 5 种内置连接器之一从厂内网络拉取采集窗口：
   `simulator`、`REST`、`MQTT`、`OPC UA`、`Modbus TCP`。
2. **确定性分析** —— numpy 引擎把原始窗口转化为结构化
   `AnalyticsSnapshot`：统计量、超限区间、趋势、覆盖率、样本数、数据新鲜度。
   **快照中的原始指标和数据范围元信息由代码计算，不由模型生成。**
   报告叙述由模型生成，仍须对照快照并由专业人员判断。
3. **先做数据质量分类，再做读取门禁** —— 确定性分析会在快照中记录样本充足性、
   覆盖率、新鲜度和连续空窗口状态。问答或报告解读前，读取门禁会在最新快照
   缺失、过期或低于质量线时拒绝——唯一的例外是携带确定性 warn/critical 判定的
   单薄窗口：降级放行并附带明确的低置信标注，真实告警不会被覆盖率判定吞掉。
   新鲜但被标记为 partial 的快照不会被默默提升为健康状态；解读会携带其
   可信度和数据状态。学习闭环则通过单独的 soft/strict 策略决定能否更新
   `MEMORY.md`。
4. **解读** —— 只对通过门禁的快照，LLM 负责把事实讲清楚：例行状态、定时
   深度报告、工程问答。注入上下文的是快照、设备档案和检索到的知识，**永远
   不是原始时序**。
5. **学习** —— 每日定时任务把"这台设备实际怎么跑"（实际上下限、故障先兆、
   维护效果）蒸馏进该资产的 `MEMORY.md` 知识库，并通过 git 与操作员反馈进行修订。
6. **服务** —— FastAPI REST + SSE + 浏览器 HMI（总览、告警、审计、资产详情、
   配置编辑），外加 CLI 和完全离线的演示模式。

### 数据不可信时会发生什么

| 数据状况 | 行为 |
|---|---|
| 快照新鲜、样本和覆盖率充足 | 确定性分析 + 解读；解读带有快照数据范围元信息 |
| 快照新鲜，但覆盖率低或样本不足 | 读取门禁拒绝——**除非**确定性层已算出真实 warn/critical 判定，此时降级放行并附带明确的低置信标注；学习门禁按配置的 soft/strict 策略处理 |
| 没有快照或最新快照已过期 | 问答和深度报告读取门禁会在调用模型前**拒绝**并记录原因 |

连续空窗口会被分类为 insufficient/offline 并留下记录。它们不等同于缺失/过期
快照导致的读取门禁拒绝；操作员应先检查明确的状态与可信度元信息，再采取行动。
这就是可审计性的来源：快照 JSON 是测量事实的依据，报告中的数据范围元信息由
代码写入。请对照这些事实复核模型撰写的解释；生成的叙述本身不是经过验证的测量值。

### 设计层面的性能与成本

不引用依赖硬件与模型选择的跑分数字，Oxpecker 的性能故事是结构性的、可在
代码中验证的：

- **零 token 事实抽取。** 事实层（统计/超限/趋势/覆盖率）全部由 numpy 完成，
  不调用模型——同一窗口的成本与配什么 LLM 无关。
- **小上下文，而非原始数据。** 注入的只有压缩后的快照 JSON、设备档案和
  有上限的知识片段（`history_max_chars` 约束）。7B 级本地模型即可承担例行工作。
- **任务级 Provider 路由 + 自动降级。** 例行监控走免费的本地 Ollama；深度
  报告走更强的在线模型；网络/API 失败时网关自动回退本地模型，并在输出上盖
  `degraded: true` 章——你永远知道某份报告是哪一级模型写的（合规友好）。
- **跑得动普通边缘硬件。** 纯 Python + numpy，事实层无需 GPU；有界事件总线、
  按保留上限管控的存储（快照、审计账本、告警、归档报告、反馈、任务台账
  全部按配置上限剪枝或压实），为无风扇工控机设计。

## 功能一览

**协议与采集**

- 通过 **5 种内置连接器**接入厂数据——`simulator`（漂移+故障注入）、`REST`
  拉取、`MQTT`、`OPC UA`、`Modbus TCP`——共用统一的异步采集接口。
- 自定义数据源只需实现 `DataSource.pull(window_start, window_end)` 和
  `aclose()`，并在工厂中注册。

**确定性观测与信任闸门**

- 全部在 numpy 中完成：按窗口计算统计量、阈值区间超限、趋势、覆盖率、
  样本数与新鲜度。
- 每个窗口都有状态判定：`healthy / partial / insufficient / unknown / offline /
  planned_downtime`，可信度等级由确定性逻辑推导（不由 LLM 判断）。
- 缺失或过期快照的问答与深度报告，在调用模型**之前**即拒绝，拒绝原因写入
  审计账本。
- 识别配置的计划停机窗口——预期中的空窗口不会被误报为故障。

**AI 编排（基于 [nanobot](https://github.com/HKUDS/nanobot)）**

- 按任务路由到正确的模型层级：例行监控走本地模型，深度报告走更强的在线模型。
- 超时或 API 失败时自动降级，输出盖 `degraded: true` 章并标记实际使用的
  Provider。
- 只注入有边界的上下文：压缩后的快照 JSON、设备档案、有上限的知识片段——
  永远不是原始时序。

**服务与运维**

- FastAPI 承载浏览器 HMI（REST + SSE）：设备总览、资产详情、可确认的告警
  中心、审计日志、配置编辑——可设 PIN 保护，适配桌面和移动布局。
- HMI 支持简体中文和英文切换；首次访问优先匹配受支持的浏览器语言，
  操作员选择会保存在当前浏览器。
- CLI 运维：一次性采集/巡检/报告/学习/问答/反馈命令，覆盖脚本化、现场联调
  与 CI 场景。
- 深度报告、学习与回顾评估按 cron 调度——web 模式、无头 `oxpecker serve`
  与 CLI 三种形态下行为完全一致。
- 单容器 Docker Compose 或裸机 systemd（含加固 unit）部署；按保留上限管控
  存储，适配无风扇工控机。

**可审计知识闭环**

- 把每台设备的实际运行行为蒸馏进 git 版本化的 `MEMORY.md` 知识库——实际上下限、
  故障先兆、维护效果。
- 操作员反馈与告警确认记录进学习闭环。
- 通过可配置的 soft/strict 学习门禁，把低质量输入挡在"已验证知识"之外。
- 可选的回顾评估循环，量化学到的知识是否真的改善了回答。
- 离线评估完整产品面：演示模式预置工作区并使用模拟网关——无需模型账号，
  无需厂内网络。

## 快速开始

环境要求：Python 3.11+；只有需要 LLM 解读时才需要在线模型账号或本地
[Ollama](https://ollama.com)。采集、确定性分析和离线演示不需要模型账号。
只有构建或开发 HMI 时才需要 Node.js/npm。

### 30 秒一键部署（Linux 边缘主机）

```bash
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent
bash deploy/install.sh
```

脚本自动探测部署形态（有 Docker → Compose，否则裸机 systemd），生成随机
HMI PIN 与凭据加密密钥，以模拟器数据源启动服务、健康检查并打印访问地址与
PIN。重复执行幂等。选项（`--docker`、`--systemd`、`--demo`、`--port`）与
后续接真实设备见[部署指南](../deploy/README.zh-CN.md)。

### 60 秒离线体验（任意系统，自包含）

```bash
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent
python3 -m venv .venv
source .venv/bin/activate        # POSIX（Windows：.venv\Scripts\activate）
pip install -e .
cd hmi && npm ci && npm run build && cd ..   # 浏览器 HMI（需 Node.js）
oxpecker web config.demo.json --demo
```

浏览器打开 `http://localhost:8000`。演示模式预置工作区并使用模拟网关——
不需要模型账号，也不需要厂内网络。先评估完整产品面，再换入真实配置。
不需要浏览器界面时可跳过 `npm` 那行（`/docs` 的 API 仍可用；根页面会显示
构建指引）。

### 开发者 / 定制安装

#### 1. 安装

```bash
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
# 浏览器 HMI 前端（可选但推荐）：
cd hmi && npm ci && npm run build && cd ..
```

#### 2. 配置

```bash
cp config.sample.json config.json
$EDITOR config.json   # assets / metrics / sources / providers / 信任阈值
oxpecker setup config.json
```

仓库自带的样例是完整的模拟器配置。单资产配置的结构如下（数据源在顶层，
通过资产 ID 关联）：

```jsonc
{
  "workspace": "workspace",
  "monitor_interval_s": 30,        // 采集周期，按资产
  "data_freshness_s": 1800,        // 超过此年龄的快照将无法通过读取门禁
  "coverage_threshold": 0.8,       // 低于此值的新鲜快照被标为 "partial"
  "hmi_pin": "请替换为高强度 PIN",
  "assets": [
    {
      "asset_id": "pump1",
      "name": "给料泵",
      "kind": "pump",
      "window_s": 60,              // 分析窗口
      "metrics": [
        {
          "key": "temperature",    // 必须与数据源输出的字段名一致
          "unit": "degC",
          "norm_max": 70,
          "warn_max": 75,
          "crit_max": 85,
          "persist": 5,            // 连续越限样本数达到该值才计数
          "min_samples": 30        // 低于此值该指标判 INSUFFICIENT，绝不报"正常"
        }
      ]
    }
  ],
  "sources": [
    { "kind": "simulator", "asset_id": "pump1" }
  ]
}
```

以上仅展示配置结构。建议从 [`config.sample.json`](../config.sample.json)
复制并修改。`providers` 引用的模型预设必须存在于 `defaults.config_path`
指定的 nanobot 运行时配置文件（通常是 `nanobot.runtime.json`）中。不要把模型
凭据或部署 PIN 提交到版本库。支持的 Provider 见
[nanobot 文档](https://github.com/HKUDS/nanobot)。可直接复制的 Provider
配置（本地 Ollama 与在线 API）见 [LLM 接入指南](llm-setup.md)。

#### 3. 运行

```bash
# 单窗口采集、确定性分析并归档快照：
oxpecker run config.json pump1

# 常驻调度循环 + 浏览器 HMI（:8000）：
oxpecker web config.json --host 0.0.0.0 --port 8000
```

`oxpecker run` 采集一个窗口、完成分析并归档，不需要 LLM。`web` 命令启动周期
采集、cron 任务、API 和 HMI。浏览器打开 `http://localhost:8000` 可使用总览、
资产详情、告警、工程问答、审计和设置页面。生产模式需要先构建 SPA。服务对
网络开放前，必须配置非默认 `hmi_pin` 并在前置反向代理终止 TLS，详见
[部署章节](#部署)。
通过导航栏顶部的语言切换按钮选择 `zh-CN` 或 `en-US`；选择会保存在当前浏览器。

**下一步：**[接入第一台真实设备](tutorials/connect-your-first-device.md)
（Modbus TCP 分步教程 + OPC UA 证书）· [LLM 接入](llm-setup.md) ·
[故障排查](troubleshooting.md)。

## 系统截图

截图于 2026-12-10 从预置的离线演示工作区采集，桌面视口为 1600 × 1000。
数值、趋势和告警均为模拟数据；设备名称和描述来自演示配置。截图用于展示产品界面，
不代表真实设备状态或生产部署。中文界面见上方[看它跑起来](#看它跑起来)，
下面是同一产品的 English 界面。

### English interface

| **01 / FLEET OVERVIEW** | **02 / ALERT CENTER** |
|---|---|
| <img src="screenshots/overview.png" alt="Oxpecker demo fleet overview in English" width="100%"> | <img src="screenshots/alerts.png" alt="Oxpecker demo alert center in English" width="100%"> |

**03 / ASSET DETAIL —** Per-metric live trends and threshold bands alongside the
current assessment, AI interpretation, and active alerts.

<img src="screenshots/asset-detail.png" alt="Oxpecker demo asset detail in English, with live charts and alert context" width="100%">

总览呈现设备状态、覆盖率、趋势和待处理事项；告警中心支持筛选与确认，确认备注
会作为操作员反馈保留。资产详情将单项指标的证据与确定性判定、AI 解读分开呈现。

## CLI 参考

所有命令的第一个参数都是配置文件路径：

| 命令 | 用途 |
|---|---|
| `oxpecker setup config.json` | 校验配置，生成各资产 `ASSET.md` 档案 |
| `oxpecker run config.json <asset>` | 采集、分析并归档一个窗口的快照 |
| `oxpecker monitor config.json <asset>` | 例行状态（路由到例行/本地 Provider） |
| `oxpecker report config.json <asset>` | 深度报告（路由到强/在线 Provider） |
| `oxpecker learn config.json [asset]` | 学习：把运行历史蒸馏进 `MEMORY.md` |
| `oxpecker eval config.json [asset]` | 执行一次回顾评估 |
| `oxpecker ask config.json <asset> "问题"` | 基于快照 + 知识库的工程问答 |
| `oxpecker feedback config.json <asset> "备注"` | 把操作员反馈写入学习闭环 |
| `oxpecker serve config.json` | 调度循环（无 HMI） |
| `oxpecker web config.json [--demo]` | 调度 + FastAPI HMI |

## 技术架构

```mermaid
flowchart LR
  subgraph Edge["边缘主机"]
    DS["设备与数据源<br/>Simulator · REST · MQTT<br/>OPC UA · Modbus TCP"] --> ING["连接器<br/>统一异步采集"]
    ING --> SUP["Supervisor<br/>按资产调度与互斥"]
    SUP --> ANA["确定性引擎 (numpy)<br/>统计 · 阈值 · 趋势 · 覆盖率"]
    ANA --> SNAP["AnalyticsSnapshot<br/>结构化事实 JSON"]
    SNAP --> GATE{"数据质量分类<br/>+ 缺失/过期读取门禁"}
    GATE -->|最新快照存在且新鲜| LLM["LLM 网关<br/>nanobot SDK · 任务路由"]
    GATE -->|缺失或过期| DENY["记录拒绝原因<br/>不调用模型"]
    LLM --> USE["报告 · 问答 · 学习"]
    SNAP --> STORE["工作区<br/>快照 · 报告 · MEMORY.md<br/>告警 · 审计账本"]
    USE --> STORE
    SUP --> BUS["有界事件总线"]
    BUS --> API["FastAPI<br/>REST + SSE"]
    API --> UI["Vue 3 HMI"]
  end
```

- **事实层**（`oxpecker/analytics/`）：numpy 引擎，完全确定性。
- **可信度门禁**（`oxpecker/analytics/gates.py`）：状态分级、新鲜度、计划停机。
- **AI 编排**（`oxpecker/llm/`）：nanobot SDK 封装、带预算的上下文构建、
  Provider 路由与降级。
- **业务服务**（`oxpecker/report/`、`oxpecker/qa/`、`oxpecker/learn/`）：
  报告生成与 HTML 导出、问答引擎、学习闭环。
- **服务端与 HMI**（`oxpecker/server/`、`hmi/`）：FastAPI REST/SSE + Vue 3 SPA。
- **核心**（`oxpecker/core/`）：调度器、资产仓库、记忆服务、审计账本、
  凭据保险库、事件总线。

[DESIGN.md](../DESIGN.md) 深入记录了"确定性事实 + LLM 解读"的理由、双模型
降级策略与学习闭环。

### 组件协同与数据流

系统采用单向事实链路：连接器返回样本，分析引擎生成快照，下游读取方才可解释
快照。模型不会生成或改写测量事实。调度器协调资产和 cron 任务；API 与 CLI
复用同一组业务服务。

| 组件 | 职责 | 主要目录 |
|---|---|---|
| 配置与资产注册表 | 校验资产、指标、数据源、Provider 和信任阈值 | `oxpecker/config/` |
| 数据接入连接器 | 将模拟器/REST/MQTT/OPC UA/Modbus 数据统一为带时间戳的样本 | `oxpecker/ingest/` |
| 分析引擎与可信度门禁 | 计算指标，并判定样本量、覆盖率、新鲜度和设备状态 | `oxpecker/analytics/` |
| Supervisor | 按资产串行化任务；采集窗口并触发定时作业 | `oxpecker/core/scheduler.py` |
| LLM 网关与上下文 | 按任务选择 Provider，限制上下文，并标记降级状态 | `oxpecker/llm/` |
| 业务服务 | 报告、问答、历史学习和知识回顾评估 | `oxpecker/report/`、`oxpecker/qa/`、`oxpecker/learn/`、`oxpecker/eval/` |
| 工作区与事件总线 | 保存快照、报告、反馈、告警和审计记录；分发实时事件 | `oxpecker/core/` |
| API 与 HMI | 提供 REST 操作、SSE 实时更新和操作员界面 | `oxpecker/server/`、`hmi/` |

每台资产的数据保存在配置的工作区中：

```text
workspace/
└── assets/<asset_id>/
    ├── ASSET.md                 # 生成的资产档案
    ├── MEMORY.md                # 可修订的设备学习知识
    ├── snapshots/<window>.json  # 确定性事实记录
    ├── reports/<date>/          # report.md + snapshot.json
    ├── runlog.jsonl             # 追加式任务/审计记录
    ├── alerts.jsonl             # 告警状态与确认
    └── feedback.jsonl           # 操作员反馈
```

### 任务执行时序

每个启用资产按 `monitor_interval_s` 周期采集。深度报告、学习和回顾评估仅在
各自配置的 cron 时隙触发——以有界并发信号量约束的后台任务形式派发，
长耗时 LLM 调用不会阻塞采集节拍。HMI 手动采集、报告和学习任务与调度器
共享每资产互斥锁，避免任务重叠；只读问答则使用最新快照新鲜度门禁。

<details>
<summary><strong>展开：任务执行时序图</strong></summary>

```mermaid
sequenceDiagram
  autonumber
  participant S as Supervisor
  participant C as 数据源连接器
  participant A as 分析引擎
  participant G as 可信度门禁
  participant W as 工作区
  participant L as LLM 网关
  participant P as 模型 Provider
  participant B as 事件总线
  participant API as FastAPI
  participant UI as HMI
  participant Q as 问答/报告/学习服务

  loop 每个 monitor_interval_s 周期，每台启用资产
    S->>C: pull(window_start, window_end)
    C-->>S: 带时间戳样本或空数据/错误
    S->>A: analyze(samples, asset thresholds)
    A-->>S: AnalyticsSnapshot（事实 + 覆盖率/状态）
    S->>W: 归档快照和运行结果
    S->>B: 发布快照并派生/发布告警变化
    B-->>API: 快照/告警事件
    API-->>UI: SSE 实时更新
    UI-->>UI: 更新设备卡片与实时视图
    opt 深度报告或学习 cron 时隙到期
      S->>S: 派发后台任务（任务信号量 + 每资产锁）
      Note over S,Q: fire-and-forget——采集节拍从不阻塞在 LLM 调用上，任务稍后自行跑完
      Q->>G: 检查快照新鲜度或学习策略
      alt 快照新鲜且质量策略通过
        Q->>L: 任务 + 快照 + 有界资产/历史上下文
        L->>P: 按任务路由模型请求
        P-->>L: 模型解读
        L-->>Q: 结果 + Provider/降级元数据
        Q->>W: 归档报告/知识与审计记录
      else 瘦窗口（样本不足/低覆盖）但携带真实告警
        G-->>Q: 降级放行，标注原因
        Q->>L: 连同告警一起解读，答案附低置信前缀
        L-->>Q: 结果标记 degraded
        Q->>W: 审计降级放行（告警可达而非被门禁吞掉）
      else 缺失/过期或不可用快照，或学习策略拒绝
        G-->>Q: 明确拒绝原因
        Q->>W: 记录门禁/无数据结果，不调用模型
      end
    end
    opt 评估 cron 时隙到期
      S->>S: 派发评估后台任务（同一种有界派发）
      Q->>L: 回答抽样的历史快照并评审判定
      L-->>Q: 评估结果
      Q->>W: 归档评估台账与审计记录
    end
  end

  opt 操作员发起问答或报告任务
    UI->>API: REST 问答/任务请求
    API->>Q: 分发至问答/报告服务
    Q->>G: 解读前验证快照的新鲜度
    G-->>Q: 通过、降级放行（带标注）或明确拒绝
    Q->>L: 交互优先通道上的模型调用
    L-->>Q: 答案 + Provider 元数据
    Q-->>API: 结果/任务状态
    API-->>UI: REST 响应 + SSE 任务进度
  end
```

</details>

状态分类与读取门禁判断都是确定性的。快照缺失或过期时，问答和深度报告会在
调用模型前停止并记录原因。新鲜但数据单薄、且确定性层已算出真实 warn/critical
判定的快照会**降级放行**：告警连同明确的低置信标注到达操作员，而快照自身的
状态与可信度保持诚实。其他新鲜但可信度低的快照仍保留其状态、覆盖率和
可信度信息；默认学习策略可以将低质量输入标注为低可信，而非当作已验证知识。
执行解读时，模型收到压缩快照及受限上下文，而不是原始时序数据。操作员发起的
请求（问答、手动报告/学习）走网关的交互优先通道，不会被排队的后台 LLM 任务
卡住。

## 部署

**发布镜像单容器**（amd64/arm64 双架构，无需 clone 仓库）：

```bash
# config.json：从仓库复制 config.sample.json（或自行编写）
docker run -d --name oxpecker --restart unless-stopped \
  -p 8000:8000 \
  -v ./config.json:/app/config.json \
  -v ./data:/data \
  ghcr.io/happy-momo/oxpecker:0.8.9
curl -fsS http://localhost:8000/api/health
```

镜像已内置构建好的 HMI；`OXPECKER_WORKSPACE=/data` 已预设，所有状态落在
挂载卷上。生产环境请固定版本号 tag；`latest` 跟随最新稳定版。

**Docker Compose**（有容器运行时的网关/工控机推荐）：

```bash
cd deploy
cp ../config.sample.json config.json
$EDITOR config.json  # 配置 hmi_pin、资产、数据源、Provider 和门禁阈值
# 如通过 HMI 管理连接器凭据，在部署环境/.env 注入 OXPECKER_CREDENTIAL_KEY；
# 不要提交该密钥。
docker compose up -d          # 直接拉取 ghcr.io/happy-momo/oxpecker:<版本>
# docker compose up -d --build  # 改为从本地代码构建
curl -fsS http://localhost:8000/api/health
```

**裸机 systemd**（无 Docker 的老工控机）：见
[`deploy/README.zh-CN.md`](../deploy/README.zh-CN.md)，附加固过的
`deploy/oxpecker.service`，工作区落在 `/var/lib/oxpecker`。

Compose 将 `deploy/data` 挂载到容器 `/data`，并把 `OXPECKER_WORKSPACE` 指向该
卷。升级时应保留并备份**工作区**、配置和 Provider 凭据：工作区包含快照、报告、
知识、告警状态、反馈与审计记录。Oxpecker 本身提供 HTTP；非 localhost 访问时
应配置强 PIN、TLS 反向代理，并限制网络访问范围。写保护策略说明：无 PIN 时
写与扫描端点仅对 loopback 调用者放行，**且仅当服务绑定在 loopback 地址上**——
任何网络暴露的部署（包括同机反向代理）都必须设置 `hmi_pin`。内置 demo 配置
豁免（模拟器 + mock 网关，无真实暴露面），`OXPECKER_ALLOW_OPEN_HMI=1` 是
文档化的显式逃生口。完整的
[部署与联调指南](../deploy/README.zh-CN.md)包含健康检查、连接器联调、TLS/SSE 代理、
升级和恢复步骤。

## 开发

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"   # 运行时 + 与 CI 一致的质量门禁工具
pytest -q
ruff check oxpecker/ && mypy oxpecker/   # 推送前两项必须零告警

cd hmi
npm ci
npm run typecheck
npm test
npm run build
```

全套测试无需现场硬件：模拟器连接器和模拟网关覆盖确定性管线、门禁、
服务端与端到端流程。HMI 开发服务器会把 API 和 SSE 请求代理到 8000 端口的后端：

```bash
# 终端 1（仓库根目录）
oxpecker web config.demo.json --demo --host 127.0.0.1 --port 8000

# 终端 2
cd hmi && npm run dev
# 浏览器打开 http://localhost:5173/dist/
```

### 二次开发扩展点

- **新增数据连接器：** 在 `oxpecker/ingest/` 实现
  `DataSource.pull(window_start, window_end)` 和 `aclose()`，在工厂中注册，
  并使用假数据或本地数据增加确定性测试。
- **新增或调整分析：** 在 `oxpecker/analytics/` 计算事实并写入
  `AnalyticsSnapshot`；不要让 LLM 计算测量值。
- **新增解读任务：** 复用问答/报告/学习服务并通过 `LLMGateway` 路由；
  任何 Provider 调用前检查最新快照门禁，并保留 Provider/降级元数据。
- **调整 API 或界面：** 在 `oxpecker/server/` 增加有类型约束的 FastAPI 路由，
  并通过 `hmi/src/api/` 和 runtime store 调用；实时任务和遥测使用 SSE，而非轮询。
- **保持可审计性：** 拒绝和失败都记录原因；通过模拟器与 mock gateway 覆盖行为。
  详见 [`CONTRIBUTING.md`](../CONTRIBUTING.md) 的架构约束。

## 路线图

Oxpecker 是一个**理念先行的 MVP**：架构与"信任先行"契约已完成。以下是
接下来的方向——是计划，不是承诺，也不附带时间表：

- 更多现场协议（Siemens S7、EtherNet/IP、MQTT Sparkplug B）
- 门禁的流式/边界场景覆盖；按指标的门禁策略
- 扩大评估数据集并持续跟踪解读质量
- HMI PIN 之外的认证模型（按用户角色、审计身份）

## 参与贡献与社区

- **缺陷报告、复现案例、使用场景与建议：** 请先提交 issue，流程见
  [`CONTRIBUTING.md`](../CONTRIBUTING.md)。
- **新手任务：** 打了 [`good first issue`](../../issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
  标签的 issue 为新贡献者准备了入门范围。
- **提问与想法：** [GitHub Discussions](../../discussions)。
- **安全问题：** 按 [SECURITY.md](../SECURITY.md) 私下报告——切勿开公开 issue。
- **社区准则：** [行为准则](../CODE_OF_CONDUCT.md)（Contributor Covenant v2.1）。
- **觉得 Oxpecker 有用？** 向相关 Awesome 列表（边缘计算、工业 AI、LLM Agent）
  投递一行条目，能帮更多构建者发现本项目——欢迎 PR。

## 支持项目

一个 ⭐ **Star** 是成本最低的“继续做下去”——它影响上面的路线图，也让
面临同样问题的工程师更容易发现这里。如果你在真实设备上试用了
Oxpecker，欢迎到 [Discussions](../../discussions) 聊聊——部署故事
（哪怕匿名化的）会直接影响下一批连接器与门禁的优先级。

## 许可

MIT —— 见 [LICENSE](../LICENSE)。

基于 [nanobot](https://github.com/HKUDS/nanobot) Python SDK 构建模型 Provider
抽象与上下文注入。Oxpecker 不修改 nanobot 源码。
