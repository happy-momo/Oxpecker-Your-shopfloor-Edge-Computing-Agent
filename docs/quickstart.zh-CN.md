# 快速上手 —— 10 分钟从零跑起一个车间边缘智能体

[English](quickstart.md) · [文档索引](README.md) ·
[操作手册](manual.md) · [学习手册](learning-guide.zh-CN.md)

这是最快且诚实的路径：把完整产品跑起来，走一遍演示产线，亲手触碰四条信任
闭环——测量、解读、反馈、知识。不需要工厂网络、不需要模型账号、不需要任何
硬件。你看到的一切都运行在**与生产完全相同的代码路径**上，唯一的区别是数据
源是仿真器。

> **时间预算：** 约 5 分钟看到活的 HMI，再花 5 分钟走完导览。如果你是要部署
> 到真实边缘主机，直接看[部署指南](../deploy/README.zh-CN.md)——一键安装器
> 会替你生成 PIN 和凭据加密密钥。

## 1. 跑起来（三选一）

### 路径 A —— Docker 一条命令（推荐）

```bash
docker run -p 8000:8000 ghcr.io/happy-momo/oxpecker:latest
# 打开 http://localhost:8000
```

镜像启动一条预置数据的八设备汽车冲压演示产线——拆垛机、2000t 拉伸压机、
三台 800t 压机、传送梭车、下料机器人、液压站——并自动运行内置的
[冲压线仿真器](../simulation/README.md)。agent 通过**与生产完全相同的真实
OPC UA 路径**采集数据；mock 网关承接 LLM 任务，无需任何模型账号即可体验解读。

### 路径 B —— 目标机器一键安装

```bash
# Linux 边缘主机
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent
bash deploy/install.sh --with-llm     # 可选：同时部署 Ollama + 模型
```

```powershell
# Windows 工控机
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -WithLLM
```

安装器自动检测 Docker，否则回退原生安装；生成 HMI PIN 与凭据加密密钥、
启动服务、做健康检查，最后打印访问地址**和 PIN**——把 PIN 记下来。

### 路径 C —— 开发者检出

```bash
python3.11 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
oxpecker web config.demo.json --demo
# 打开 http://localhost:8000
```

**验证启动**（任意路径）：`curl http://localhost:8000/api/health`——`status`
不是 `error`，调度器心跳在走。一个采集周期内，总览卡片就开始动起来。

## 2. 五站导览

### 第 1 站 · 总览：一眼看全机群

<img src="screenshots/overview.zh-CN.png" alt="Oxpecker 设备运行概况——状态卡片、覆盖率、趋势" width="100%">

八张卡片，一台设备一张。状态点由确定性引擎计算，绝不来自模型。点开
**液压站**——演示的故障场景就在它身上。

### 第 2 站 · 资产详情：事实与解读在视觉上分离

<img src="screenshots/asset-detail.zh-CN.png" alt="Oxpecker 资产详情——实时指标图、确定性判定、独立的 AI 解读" width="100%">

上方是带阈值带的实时图表；**确定性判定**（numpy 计算的状态、覆盖率、新鲜度）
与 **AI 解读**是两个独立的框。模型只负责解释，永远不计算测量值。在问答面板
提一个问题——答案会标注所依据的快照。对一台没有新鲜数据的设备提问，门禁会
**在模型调用之前拒答**，并展示原因。拒答是特性，不是故障。

### 第 3 站 · 告警：先确认，再定位

<img src="screenshots/alerts.zh-CN.png" alt="Oxpecker 告警中心——筛选、署名确认与处置备注" width="100%">

等一个演示故障出现（或停掉仿真器人为制造一个）。在告警行上：

1. **确认**——操作员署名必填（浏览器记住整班）；顺手写一句你做了什么。这句
   备注会成为运维反馈，汇入下一轮学习。
2. 点 **快速定位**——一张 30 秒回答"先看哪里"的卡片：按快照排序的最可能
   原因、来自知识账本的既往处置经验、以及一段解读。
3. 卡片底部回答 **"这张卡片有帮助吗？"**——一键 **有用** 或 **没用**。可选、
   零负担，而且只有显式投票才计入有用率：沉默永远不会被当作认可。

### 第 4 站 · 设置：看着你的投票变成数字

打开 **设置 → 定位质量**。第 3 站的投票已经在这里：卡片命中率、诚实拒答、
建议有用率——全量汇总、周趋势（最近 8 个 ISO 周）、按资产行，全部由已落盘
的定位运行账本与投票反馈计算。没有新存储，没有黑箱。

顺带看一眼**运行统计**面板：模型成功率、MTTA、磁盘占用——启用后还有工作区
磁盘预算量规与自检参数。agent 会监控自己：调度停滞、LLM 队列积压、成功率
坍塌、预算超支都会以友好名 **"Oxpecker 自身"** 在告警中心发出**自身告警**，
与机器告警分开、需单独签名确认。

### 第 5 站 · 设置：把知识带出盒子

打开 **设置 → 知识备份与恢复**。面板在启用 HMI PIN 后解锁——安装器路径（B）
会自动生成；离线演示路径（A/C）请在配置中设置 `"hmi_pin": "<你的PIN>"`
（路径 C 改 `config.demo.json`，路径 A 改挂载的 `config.json`）后重启。知识包
是产品积累下来的资产，属配置保护类：无 PIN 不导出，连读都不行。

点 **导出知识包**——一个 JSON 文件带走每台设备学到的 `MEMORY.md`、经验账本
与运维反馈。快照与凭据被有意排除：快照可再生，凭据归你的密钥管理流程。盒子
坏了换硬件，这个文件就能把知识恢复到新机器上。恢复提供**合并**（仅追加本地
没有的反馈）与**覆盖恢复**（灾难恢复——操作人签名**加上**输入确认词，双重
确认）两种方式。

## 3. 接下来去哪

| 你想… | 读 |
|---|---|
| 接入真实的 Modbus/OPC UA/MQTT/REST 设备 | [连接第一台设备](tutorials/connect-your-first-device.zh-CN.md) |
| 理解门禁、记忆与投票*为什么*这样设计 | [学习手册](learning-guide.zh-CN.md) |
| 跑一个真实的本地或在线模型 | [LLM 配置](llm-setup.md) |
| 部署到生产（TLS、投产清单、升级、回滚） | [部署指南](../deploy/README.zh-CN.md) |
| 查任意配置项或 API 端点 | [操作手册](manual.md) · [接口参考](api-reference.md) |
| 有东西坏了 | [故障排查](troubleshooting.md) |

*截图取自预置的离线演示，数值为合成数据。英文界面截图见
[English quick start](quickstart.md)。*