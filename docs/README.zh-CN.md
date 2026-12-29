<div align="center">

<img src="pixel-loop.gif" alt="Oxpecker 车间信任闭环——CNC、窑炉、泵机、传送带分别通过 OPC UA、Modbus TCP、MQTT、REST 向同一个边缘 Agent 输送样本；确定性事实经过信任门禁，本地 LLM 负责解释，答案送达安灯旁的操作员，一键质量投票让 QUALITY 条生长，SELF 心跳灯与磁盘预算量规监控 agent 自身，反馈汇入版本化知识账本，BACKUP 出口坞把学到的知识送出盒子，每一步都写入审计流水" width="960"/>

<img src="cover.png" alt="Oxpecker 封面——啄牛鸟立于犀牛背上，周围是工厂遥测世界：机械臂、传送带、仪表盘与六边形知识图谱" width="960"/>

# Oxpecker

<img src="readme-hero-zh-CN.svg" alt="先证据，后推理——工业信号经 numpy 计算为确定性事实，通过信任门禁后才以受限上下文进入 LLM；每一步结果都写入审计" width="1200"/>

**车间边缘计算 Agent —— 面向 OPC UA、Modbus TCP、MQTT、REST 工业遥测的 LLM 观测系统。**

确定性测量 · 数据信任门禁 · 有据解读 · 逐资产知识沉淀 · 全链路审计

[English](../README.md) · [快速开始](#快速开始) · [10 分钟上手](quickstart.zh-CN.md) · [学习手册](learning-guide.zh-CN.md) · [工作原理](#工作原理) · [操作手册](manual.md) · [部署](#部署) · [设计文档](../DESIGN.md)

[![CI](https://img.shields.io/github/actions/workflow/status/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent?style=flat-square&label=release&color=0E9C97)](https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent/releases)
[![Tests](https://img.shields.io/badge/tests-861%20collected-2ea44f?style=flat-square)](../tests/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](../LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../pyproject.toml)
[![Backend](https://img.shields.io/badge/Backend-FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)](../oxpecker/server/app.py)
[![HMI](https://img.shields.io/badge/HMI-Vue%203-42B883?style=flat-square&logo=vuedotjs&logoColor=white)](../hmi/)
[![Deploy](https://img.shields.io/badge/Deploy-Docker%20%7C%20systemd%20%7C%20Windows-2496ED?style=flat-square&logo=docker&logoColor=white)](../deploy/README.zh-CN.md)

</div>

---

Oxpecker 是一个自托管的边缘 Agent：盯着工业设备，用自然语言回答关于它们的
问题——同时不让语言模型碰到任何测量值。numpy 引擎计算每一个数字；信任门禁
决定数据配不配得到一个答案；LLM 只解释门禁放行的内容。它跑得动无风扇工控机，
说 OPC UA / Modbus TCP / MQTT / REST 四种协议，本地 Ollama 或在线 API 皆可
驱动，并把每个决定——包括每一次拒绝——写进追加式审计账本。

> [!IMPORTANT]
> Oxpecker 用于辅助分析与观测，不是安全控制器。它永不向厂内写入。请由专业
> 人员验证结果，并保持 PLC 联锁、保护跳闸和现场安全规程独立有效。

## 快速开始

**目标机上一条命令。** Linux（`deploy/install.sh`）与 Windows
（`deploy\install.ps1`）安装器自动探测 Docker、否则走原生安装，生成 HMI PIN
与凭据加密密钥，以冲压线演示启动服务（原生安装可加 `--with-sim` /
`-WithSim` 同时后台运行独立 OPC UA 仿真器）、健康检查并打印访问地址：

```bash
# Linux 边缘主机
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent
bash deploy/install.sh --with-llm     # 可选：连同 Ollama 和模型一起部署
```

```powershell
# Windows 工控机
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -WithLLM
```

**离线体验完整产品——不需要模型账号，不需要厂内网络：**

```bash
docker run -p 8000:8000 ghcr.io/happy-momo/oxpecker:latest
# 浏览器打开 http://localhost:8000
```

镜像自带八台设备的汽车覆盖件冲压线演示——拆垛机、2000t 拉延主压机、
800t 压机 ×3、穿梭输送机、卸料机器人与液压泵站。entrypoint 自动拉起内置的
[冲压线仿真器](../simulation/README.md)，agent 通过**与生产部署完全一致的
真实 OPC UA 链路**采集：实时曲线、确定性判定、可确认的告警、问答、
知识页、审计日志一应俱全。界面支持简体中文与 English。

| 设备总览 | 告警中心 |
|---|---|
| <img src="screenshots/overview.zh-CN.png" alt="Oxpecker 设备总览——状态卡片、覆盖率、趋势" width="100%"> | <img src="screenshots/alerts.zh-CN.png" alt="Oxpecker 告警中心——筛选与确认，备注留作操作员反馈" width="100%"> |

<img src="screenshots/asset-detail.zh-CN.png" alt="Oxpecker 资产详情——指标实时曲线、确定性判定、独立的 AI 解读" width="100%">

*截图来自预置数据的离线演示，数值为合成数据。英文界面截图见
[English README](../README.md#quick-start)。*

**第一次来？** [10 分钟快速上手](quickstart.zh-CN.md)带你走完演示产线——
第一次投票、第一次自身告警、第一次知识导出。[学习手册](learning-guide.zh-CN.md)
再把每个概念配上一个动手练习和一个验证点。

## 它解决什么问题

把原始时序直接喂给 LLM，得到的是没人能验证的自信答案：数据完整吗？新鲜吗？
到底存在吗？在车间里，幻觉出来的测量值比"没有答案"更危险。

Oxpecker 把两件事分开：

- **测量是代码的事。** 每个采集窗口都变成 `AnalyticsSnapshot`——统计量、
  阈值区间超限、趋势、覆盖率、样本数、新鲜度——全部由 numpy 确定性计算。
  数字不经任何模型之手。
- **解释是模型唯一的事。** LLM 读取快照和该设备的知识文件，不能改写、编造
  或"生成"测量值。
- **信任门禁站在两者之间。** 缺失或过期的数据在模型调用**之前**就被拦下，
  原因入档。拒绝是被文档化的行为，不是错误分支。

| | 原始时序 → LLM | Grafana / SCADA | **Oxpecker** |
|---|---|---|---|
| 数字从哪里来 | 模型生成（可能幻觉） | 确定性面板 | **numpy——模型永远不算测量值** |
| 数据过期/缺失 | 照样自信作答 | 面板留白 | **模型调用前拒绝，原因入审计** |
| 自然语言答案 | 有，但不可信 | 无 | **状态行、深度报告、问答——全部以快照为据** |
| 每窗口成本 | 全量时序过模型 | 无模型成本 | **事实层零 token；两个本地 4B 模型分担快速问答与深度思考** |
| 可审计性 | 最多留提示词日志 | 面板历史 | **快照 JSON + 追加式账本 + git 版本化知识** |
| 了解每台设备 | 否 | 否 | **逐资产 `MEMORY.md`、操作员反馈、质量门禁** |

Oxpecker 与现有 SCADA/Grafana 体系互补：在已有遥测之上叠加解读与知识层。

### 什么时候不该用 Oxpecker

诚实的选型比推销更重要。以下场景请选别的工具：

- **只需要仪表盘和阈值告警。** Grafana + 告警规则或 Node-RED 已经做得很好，
  且零 LLM 成本。Oxpecker 的价值在于有人需要*解读*遥测——状态行、深度报告、
  自然语言问答、逐设备记忆——而不只是画图。
- **需要全厂级历史分析或 ML 训练。** 这是面向一条产线/一个单元的边缘
  agent；跨厂分析请把数据送往历史库/数据湖。
- **需要开箱即用的多用户认证、RBAC 或合规报表。** HMI 是单一共享 PIN
  （单席位设计）；逐用户角色在路线图上，尚未交付。
- **设备说 S7 或 EtherNet/IP。** 当前连接器为 Modbus TCP、OPC UA、MQTT、
  REST/HTTP；其余在路线图上。
- **需要硬实时控制或安全功能。** Oxpecker 只做咨询建议、对设备只读；
  联锁与安全永远留在 PLC。

当前版本的已知局限：Modbus 冻结值看门狗是 opt-in（`frozen_after_s`），
对应该持续变化的寄存器请显式开启；决定单盒子实用设备数的是 LLM 吞吐而非
调度器（本地 4B 模型约消化 2.4 问/分钟，见
[容量标定](benchmarks/2026-12-23-single-instance-capacity.md)）；
一个实例盯一个工作区——超过约 40 台设备请按产线拆实例。

## 工作原理

边缘主机上，按资产运行闭环：

```
接入 → 采集 → 分析（numpy）→ 门禁（信任判定）→ 解读（LLM）→ 报告 / 告警 / 学习
```

1. **接入。** 四种内置连接器——`REST`、`MQTT`、`OPC UA`、`Modbus TCP`——
   共用统一异步接口。凭据存加密保险库，绝不出现在配置响应或日志里。
   演示与演练由外部[冲压线仿真器](../simulation/README.md)说标准 OPC UA
   供数——演示链路即部署链路。
2. **分析。** 确定性引擎归档快照并给窗口定性：`healthy / partial /
   insufficient / unknown / offline / planned_downtime`。可信度由代码推导，
   不由 LLM 判断。
3. **门禁。** 问答或深度报告前，读取门禁检查快照的存在性、新鲜度、覆盖率
   和样本充足性。一个刻意的例外：单薄窗口若已携带确定性 warn/critical
   判定，则**降级放行**并附明确的低置信标注——真实告警不会被覆盖率判定吞掉。
4. **解读。** 按任务路由 Provider：交互问答与例程摘要走快速非 thinking
   本地模型（秒级），学习与深度报告走 thinking 模型——本地或在线皆可。
   超时或 API 失败时网关自动回退本地，并盖 `degraded: true` 章、
   标记实际使用的 Provider。上下文有界：压缩快照、设备档案、按相关性
   排序的知识片段，全部受声明式上下文总闸约束——永远不是原始时序。
5. **学习。** 定时任务把观察到的行为——实际运行上下限、故障先兆、维护
   效果——蒸馏进 git 版本化的逐资产 `MEMORY.md`。可配置的 soft/strict 学习
   门禁把低质量输入挡在已验证知识之外；回顾评估循环量化学到的知识是否真的
   改善了回答。
6. **服务。** FastAPI REST + SSE 承载 Vue 3 浏览器 HMI（总览、资产详情、
   告警中心、审计日志、配置编辑，中英双语），外加面向脚本化和现场联调的 CLI。
7. **监控自身。** 限速自检审计 agent 自己的心跳、LLM 队列与模型成功率；
   工作区磁盘预算只抽稀最老快照、绝不动学到的知识。agent 事故以需单独
   签名确认的自身告警呈现，与机器告警分开。

数据不可信时门禁的行为：

| 数据状况 | 行为 |
|---|---|
| 快照新鲜、样本与覆盖率充足 | 分析 + 解读，附数据范围元信息 |
| 新鲜但单薄（低覆盖/少样本） | 拒绝——除非已有确定性 warn/critical 判定，则降级放行并附低置信标注 |
| 无快照或已过期 | **任何模型调用之前拒绝**，原因写入审计账本 |

### 运行时序

一个监控周期，加一次操作员提问——两条路径由同一套门禁把关：

```mermaid
sequenceDiagram
    autonumber
    participant DEV as 设备
    participant ING as 连接器
    participant SCH as 调度器
    participant ANA as numpy 引擎
    participant WS as 工作区
    participant API as FastAPI + HMI
    participant GATE as 读取门禁
    participant LLM as LLM 网关
    participant OP as 操作员

    loop 每个监控周期
        SCH->>ING: 轮询资产
        ING->>DEV: 读取（OPC UA / Modbus / MQTT / REST）
        DEV-->>ING: 原始样本
        ING->>ANA: 窗口样本
        ANA->>WS: 归档 AnalyticsSnapshot
        ANA-->>SCH: 状态 + 可信度
        SCH->>WS: 追加审计行
        SCH-->>API: 事件总线 → SSE 推送
    end

    OP->>API: 提问该资产
    API->>GATE: 检查快照 + 新鲜度 + 覆盖率
    alt 数据可信
        GATE->>WS: 取有界上下文（快照 + MEMORY.md 片段）
        GATE->>LLM: 按任务路由请求
        LLM-->>API: 有据回答 + 证据 + Provider 元信息
        API-->>OP: 附数据范围的答案
    else 缺失 / 过期 / 单薄
        GATE->>WS: 记录拒绝原因
        GATE-->>API: 拒绝——不调用模型
        API-->>OP: 带原因的拒绝
    end
    OP->>API: 反馈 / 确认
    API->>WS: 写入审计账本
    Note over WS: 定时学习将已验证事实蒸馏进 MEMORY.md
```

### 技术架构

```mermaid
flowchart LR
  subgraph Edge["边缘主机"]
    DS["设备与数据源<br/>REST · MQTT · OPC UA · Modbus TCP"] --> ING["连接器"]
    ING --> SUP["Supervisor<br/>按资产调度与互斥"]
    SUP --> ANA["numpy 引擎<br/>统计 · 阈值 · 趋势 · 覆盖率"]
    ANA --> SNAP["AnalyticsSnapshot"]
    SNAP --> GATE{"信任门禁"}
    GATE -->|新鲜且充足| LLM["LLM 网关<br/>任务路由 · 降级"]
    GATE -->|缺失或过期| DENY["记录拒绝原因<br/>不调用模型"]
    LLM --> USE["报告 · 问答 · 学习"]
    SNAP --> STORE["工作区<br/>快照 · MEMORY.md · 审计账本"]
    USE --> STORE
    SUP --> BUS["有界事件总线"]
    BUS --> API["FastAPI REST + SSE"]
    API --> UI["Vue 3 HMI"]
  end
```

| 层 | 职责 | 目录 |
|---|---|---|
| 事实层 | 逐窗口确定性分析 | `oxpecker/analytics/` |
| 信任层 | 状态分级、新鲜度、读取/学习门禁、计划停机 | `oxpecker/analytics/gates.py` |
| 编排层 | Provider 路由、有界上下文、降级元数据 | `oxpecker/llm/` |
| 业务层 | 报告 + HTML 导出、问答、学习、评估 | `oxpecker/report/` `qa/` `learn/` `eval/` |
| 核心层 | 调度器、资产仓库、凭据保险库、审计账本、事件总线 | `oxpecker/core/` |
| 服务层 | REST/SSE API + 浏览器 HMI | `oxpecker/server/`、`hmi/` |

每台资产的状态就是工作区里的普通文件——快照是 JSON，知识是 Markdown，
账本是追加式 JSONL：

```text
workspace/assets/<asset_id>/
├── ASSET.md                 # 生成的资产档案
├── MEMORY.md                # 可修订的设备学习知识
├── snapshots/<window>.json  # 确定性事实记录
├── reports/<date>/          # report.md + snapshot.json
├── runlog.jsonl             # 追加式任务/审计记录
├── alerts.jsonl             # 告警状态与确认
└── feedback.jsonl           # 操作员反馈
```

任务时序、工作区细节、配置参考、API 与日常运维见[操作手册](manual.md)；
架构取舍的完整论证见 [DESIGN.md](../DESIGN.md)。

## 产品能力

**数据接入** —— 四种连接器统一异步接口；HMI 引导的点位发现（扫描 → 建议 →
确认）覆盖 OPC UA 与 Modbus；加密凭据保险库带连接测试；Modbus 可选冻结值
看门狗（`frozen_after_s`）标记"服务器仍应答但寄存器不再变化"的静默设备；
自定义数据源只需实现
`DataSource.pull(window_start, window_end)` + `aclose()`。

**信任与审计** —— 确定性窗口定性；模型调用前拒绝的读取门禁；降级放行标注；
计划停机窗口；追加式审计账本覆盖成功、拒绝与失败，含 Provider 和 token 用量。

**AI 编排**（基于 [nanobot](https://github.com/HKUDS/nanobot) SDK）——
按任务路由 Provider；自动本地回退并盖 `degraded: true` 章；有界上下文注入；
交互优先通道让操作员的提问永不排在批量任务后面；故障 Provider 熔断。

**知识闭环** —— 逐资产 `MEMORY.md` 与保守冲突策略；操作员反馈和告警确认
汇入学习；soft/strict 学习门禁；回顾评估对照历史快照给回答质量打分。
全部学习成果可以打成一份**知识包**整包带走（设置页导出/恢复）：合并只
追加新反馈，覆盖恢复是双重确认的灾难恢复——盒子坏了换硬件，知识不丢；
快照与凭据按设计排除。

**建议质量，可量化** —— 每张定位卡片落运行账本；工人一键投 有用/没用。
`/api/stats` 与设置页“定位质量”从这些账本聚合诚实的数字：卡片命中率
（含降级交付）、诚实拒答单列、有用率只计**显式投票**——沉默不是认可——
全量、按资产、按 ISO 周（最近 8 周）。无新存储，无黑箱。

**质量证据** —— `oxpecker benchmark` 离线重放冲压线仿真、经真实分析引擎
产出双混淆矩阵（确定性引擎层零 LLM + 真实模型判断层）与逐故障检测延迟；
同 seed 重跑逐字节一致。实测 4320 窗口（6 场景 × 3 seeds，本地 `qwen3.5:4b`，
153 例 LLM 抽样）：引擎层误报率 **0.0%**、漏报率 13.2%（全部为渐进磨损的
越阈前窗口；突发崩刃 60s 内检出、recall 100%）；LLM 层与引擎一致率 96.9%。
完整报告见 [docs/benchmarks/](benchmarks/)。另有实测的
[单实例容量标定](benchmarks/2026-12-23-single-instance-capacity.md)
回答"一个盒子最多看几台设备"：观测面 80 资产每 60s tick 仅耗 <1.5s——
决定各硬件档实际设备数的是 LLM 解读通道，不是调度器。

**系统运维** —— 浏览器 HMI（可设 PIN，桌面 + 移动布局，中英双语）；告警
确认备注留作反馈，HMI 确认必填操作员署名（浏览器记住整班，审计记
`hmi:<名字>`）；HMI 可配置告警 webhook 通道（通用 JSON POST，模板接入
企微/钉钉/邮件网关，密钥入加密保险库，重试+审计+测试发送，无头模式同样
推送）；报告/学习/评估的 cron 调度在 web、无头、CLI 三种形态下
行为一致；按保留上限管控的存储适配无风扇工控机，另有全局工作区**磁盘
预算**只剪枝可再生快照；**自监控**把 agent 事故（调度停滞、队列积压、
成功率坍塌、预算超支）发成不被全场确认清掉的自身告警；Linux
（Docker/systemd）与 Windows（Docker/原生 venv）一键安装器；可选
`--with-llm` 连同 Ollama 部署并自动拉取配置的模型；升级/回滚兼容性每次
发版由自动化演练测试覆盖，部署指南附可直接照做的演练流程。

## 部署

**发布镜像**（amd64/arm64 双架构，无需 clone 仓库）：

```bash
docker run -d --name oxpecker --restart unless-stopped \
  -p 8000:8000 \
  -v ./config.json:/app/config.json \
  -v ./data:/data \
  ghcr.io/happy-momo/oxpecker:0.14.0
curl -fsS http://localhost:8000/api/health
```

**Docker Compose** —— `deploy/docker-compose.yml` 拉取发布镜像、持久化
`deploy/data`，并提供可选 `llm` profile
（`docker compose --profile llm up -d`）：Ollama 容器随服务启动、模型自动拉取。

**裸机** —— Linux 用加固过的 systemd unit；Windows 工控机走 `install.ps1`
原生 venv 路径，含登录自启。

安全模型：默认"可信局域网 + PIN bearer"。任何网络暴露的部署都必须设置
`hmi_pin`；TLS 在反向代理终止（SSE 需要 `proxy_buffering off` 和长读超时——
部署指南里有可直接复制的 nginx/Caddy 配置）。无 PIN 时写端点仅对 loopback
放行，且仅当服务绑定在 loopback 地址上。

完整指南：[deploy/README.zh-CN.md](../deploy/README.zh-CN.md)——安装器、
逐协议联调清单、TLS、升级与回滚。

## 文档

| 指南 | 内容 |
|---|---|
| [文档索引](README.md) | 按任务组织的全部文档——从这里开始 |
| [快速上手（10 分钟）](quickstart.zh-CN.md) · [English](quickstart.md) | 跑起演示，五站导览：投票 → 质量数字 → 自身告警 → 知识导出 |
| [学习手册](learning-guide.zh-CN.md) · [English](learning-guide.md) | 六章，每个概念配动手练习与验证点 |
| [操作手册](manual.md) | 核心概念、配置参考、CLI/API、工作区、日常运维 |
| [接入第一台真实设备](tutorials/connect-your-first-device.zh-CN.md) | Modbus TCP 分步教程、点位发现、OPC UA 证书、上线清单 |
| 连接器教程 | [OPC UA](tutorials/connect-opcua.zh-CN.md) · [MQTT](tutorials/connect-mqtt.zh-CN.md) · [REST/HTTP](tutorials/connect-rest.zh-CN.md) |
| [接口参考](api-reference.md) | 静态端点表与认证/保护级别（运行时版在 `/docs`） |
| [LLM 接入](llm-setup.md) | 本地 Ollama 与在线 API 的 Provider 配置与验证 |
| [部署指南](../deploy/README.zh-CN.md) | 一键安装器、Docker/systemd/Windows、TLS、联调 |
| [故障排查](troubleshooting.md) | 按症状索引：连接器、Provider、反代、Windows |
| [DESIGN.md](../DESIGN.md) | 确定性事实 + LLM 解读的论证、降级策略、学习闭环 |
| [更新记录](../CHANGELOG.md) · [贡献指南](../CONTRIBUTING.md) · [安全政策](../SECURITY.md) | 版本演进、流程、私下报告 |

### CLI

所有命令的第一个参数都是配置文件路径：

| 命令 | 用途 |
|---|---|
| `oxpecker setup config.json` | 校验配置，生成 `ASSET.md` 档案 |
| `oxpecker run config.json <asset>` | 采集、分析并归档一个窗口（无需 LLM） |
| `oxpecker monitor config.json <asset>` | 例行状态行（例行/本地 Provider） |
| `oxpecker report config.json <asset>` | 深度报告（强/在线 Provider） |
| `oxpecker learn config.json [asset]` | 把运行历史蒸馏进 `MEMORY.md` |
| `oxpecker eval config.json [asset]` | 执行一次回顾评估 |
| `oxpecker benchmark config.json [--llm]` | 离线质量基准：混淆矩阵 + 检测延迟 |
| `oxpecker ask config.json <asset> "问题"` | 基于快照 + 知识的问答 |
| `oxpecker feedback config.json <asset> "备注"` | 记录操作员反馈 |
| `oxpecker serve config.json` | 调度循环（无 HMI） |
| `oxpecker web config.json [--demo]` | 调度 + FastAPI HMI |

后端运行时，交互式 API 文档在 `/docs`（OpenAPI JSON 在 `/openapi.json`）。

## 开发

```bash
python3.11 -m venv .venv && source .venv/bin/activate   # Windows：.venv\Scripts\activate
pip install -e ".[dev]"
pytest -q
ruff check oxpecker/ && mypy oxpecker/    # 推送前两项必须零告警

cd hmi && npm ci && npm run typecheck && npm test && npm run build
```

全套测试无需现场硬件——进程内真实 OPC UA 服务器（冲压线仿真器）与 mock
网关覆盖管线、门禁、服务端与端到端流程。HMI 开发：一个终端跑
`python -m simulation.pressline`，:8000 跑 `oxpecker web config.demo.json --demo`，
`hmi/` 里 `npm run dev`（代理 API/SSE，打开 `http://localhost:5173/dist/`）。

扩展点：新连接器进 `oxpecker/ingest/`（工厂注册）；新事实进
`oxpecker/analytics/`（绝不让 LLM 算测量值）；新解读任务经 `LLMGateway`
路由、先过信任门禁、保留 Provider/降级元数据。架构约束见
[CONTRIBUTING.md](../CONTRIBUTING.md)。

## 路线图

方向，不是承诺：

- 更多现场协议：Siemens S7、EtherNet/IP、MQTT Sparkplug B
- 按指标的门禁策略；信任门禁的流式边界场景
- 更大的评估数据集与解读质量跟踪
- HMI PIN 之外的按用户角色与审计身份

## 社区

缺陷与用例走 issue（[流程](../CONTRIBUTING.md)），提问与部署故事走
[Discussions](../../discussions)，入门任务看
[`good first issue`](../../issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)。
安全问题按 [SECURITY.md](../SECURITY.md) 私下报告，切勿开公开 issue。
如果 Oxpecker 在你的技术栈里挣得一席之地，点个 Star 能让更多工程师发现它——
而在 Discussions 里讲一个（哪怕匿名化的）部署故事，会直接影响下一批连接器
与门禁的优先级。

## 许可

MIT —— 见 [LICENSE](../LICENSE)。基于
[nanobot](https://github.com/HKUDS/nanobot) Python SDK 构建 Provider 抽象与
上下文注入；Oxpecker 不修改 nanobot 源码。
