# Oxpecker — 更新记录 / Changelog

本文件记录 Oxpecker（车间边缘智能体 / shopfloor edge computing agent）的版本演进。

---

## 0.14.0 — 2026-12-29（质量量化基线 · 自监控与磁盘预算 · 知识备份恢复 · 升级回滚演练）

四项产品差距收口：建议质量有了可验证的数字，agent 开始监控自己，最值钱的
学习知识可以整包带走，跨版本数据兼容经过真实演练。

### 建议质量量化基线（W1）

- `/api/stats` 新增 `triage` 聚合：全量 totals + 按资产 + 按 ISO 周（最近 8 周），
  数据全部来自已落盘的 triage 运行账本与工人 triage_vote 反馈，无新存储。
- 口径诚实：命中率 = 交付卡片（含降级）÷ 全部请求；拒答是诚实行为单列；
  有用率只计显式投票，沉默不计作评价（无票显示 — 而非 0%）。
- Settings 新增“定位质量”面板：命中率/诚实拒答/有用率三格 + 周趋势 + 按资产行。

### 自监控与磁盘预算（W2）

- 新增 `core/selfmon.py`：调度器每 tick 限速自检——调度心跳停滞、LLM 队列积压、
  模型成功率坍塌（连续 2 次才告警，恢复清零，未确认去重 + 30min 重发冷却）。
- 自身告警落 `_system` 伪资产账本，subject="self"，走既有 notify webhook 通道；
  机器通道默认不收 agent 事故，通道显式订阅 self 主题 / _system 资产才推送。
- workspace 全局磁盘预算 `workspace_budget_mb`：超预算时 round-robin 抽稀最老
  快照（每资产至少留 1），永不碰 MEMORY/反馈/claims；知识主导仍超时发
  critical 自身告警而非删知识。预算判定读盘不走缓存，避免修剪后误判。
- Alerts 中心：自身告警行（友好名“Oxpecker 自身”、专属 self 芯片、无定位按钮）；
  全场确认不清 agent 事故，需单独签名确认；Settings 渲染预算占用/自检参数。
- 修复：安静盒子（无审计调用）成功率 None 崩溃健康检查；_system 告警被机器
  min_level 阶梯误拒。

### 知识备份与恢复（W3）

- 新增 `core/knowledge_backup.py` + `/api/workspace/knowledge.json` 导出与
  `/api/workspace/knowledge/restore` 恢复：MEMORY（双份）/claims/conflicts/
  feedback/learn_state/ASSET.md 整包带走，不含快照/审计/凭据。
- replace 覆盖（签名 + 确认词双确认）/ merge 追加（feedback 去重幂等，本地
  MEMORY 优先）；先全量校验后落盘（all-or-nothing），尺寸/条数/资产 id 防穿越。
- Settings 新增“知识备份与恢复”面板：导出下载 + 选包 + 双模式恢复；盒子坏了
  换硬件，学到的知识不丢。

### 升级与回滚演练（W4）

- 新增系统性演练测试：v1 旧拼写 workspace → 升级归一化 v2（幂等，二跑
  changed=0）→ 导出 → 混合 v1/v2 bundle 回滚恢复 → 落盘统一 v2，旧读路径兼容。

### 测试

- 新增 40 个 pytest（质量聚合/selfmon/备份恢复/升级演练），全套 861 测试绿；
  vitest 134 绿；ruff/mypy 干净。
- 新增 `tools/uat/run_ops_uat.py`：Playwright 驱动生产构建实页，模拟操作工走完
  四项旅程（投票→看数字、真实预算超支自告警→通道订阅→签名确认、导出→
  磁盘擦除→双确认恢复、旧版本包回滚），33 项硬断言全部通过。

---

## 0.13.0 — 2026-12-29（扫描即接入 · 四协议诊断一致性 · 配置陷阱护栏）

自 0.12.0 以来的连接器体验收口：四种协议共用同一套“地址→发现→勾选→测试→保存”
骨架，失败诊断全中文、可操作，手写配置不再静默踩进覆盖率减半的陷阱。

### 扫描即接入的轻量配置流

- 发现扫描统一四协议：OPC UA 浏览、MQTT 主题观察（前缀→通配，留空→全网）、
  REST 采样推断、Modbus 寄存器扫描；勾选点位后词典预填指标键/单位/阈值，
  实测标定采样频率，应用映射自动回填真实 Topic/路径；新增“仅采集”语义
  （没有阈值的指标不参与告警判定，不再被迫编造阈值）。
- OPC UA 扫描滤除 ns=0 服务器内部节点；测试探针免设备名；对话框去双层模糊
  （软件合成 Windows 上编辑不再掉帧）；Toast 置顶不再遮挡移动端操作。
- MQTT Topic 免填发现：扫描场景不再强制必填，留空观察全部主题并提示
  “应用映射后自动回填”；测试/保存仍需具体 Topic，空 Topic 报错给出
  可操作的中文指引（`cfg_mqtt_topic_invalid` / `ingest_mqtt_topic_empty`）。

### 四协议错误诊断一致性

- 连接器测试与发现扫描统一稳定错误码：MQTT/Modbus 连接失败按超时/拒连/
  认证/TLS 分类，REST 失败按 HTTP 状态细分；12 个测试诊断码 issue_codes/
  issue_params 平行数组，前端白名单插值 + 中英双语，旧客户端兼容英文原文。
- 审计/日志消毒：凭据与 URL 内嵌秘密不再进入错误文本；REST 失败 Toast 降噪。
- 测试失败面板首屏可见：失败态面板不再被 flex 压缩到 72px 内滚，
  关键错误行（含根因连接错误）无需滚动即可完整阅读；成功态保持紧凑。

### 配置陷阱护栏与测试稳定性

- 加载时护栏：缓冲型连接器（MQTT/OPC UA/Modbus）+ 默认 legacy 窗口组装 +
  巡检间隔小于分析窗口时，stderr 显式警告并指引 `"window_assembly": "watermark"`
  （不阻断加载）；随附配置均显式 watermark，不受影响。
- Modbus 仿真器静默设备启动时种入冻结镜像，消除全量负载下首 tick 零值竞态；
  前端按需分包（echarts/markdown 独立 chunk，主包 gzip ≈157kB）；
  死键清理、时钟锚定、依赖弃用告警清零（ruff/mypy 全绿）。

---

## 0.12.0 — 2026-12-23（多协议仿真 · Modbus 冻结看门狗 · 容量标定）

单点部署产品的三项质量收尾：接 Modbus 的用户不再拿到已知会漏报的观测面，
"一个盒子最多看几台设备"有实测答案，仿真产线覆盖全部 4 种协议。

### Modbus 冻结值看门狗（opt-in，默认关闭零行为变化）

- **背景**：Modbus 协议无设备时钟，寄存器冻结（设备静默但网关仍应答）时
  样本持续打新戳、引擎持续判 healthy——已知漏报面。新增可选参数
  `params.frozen_after_s`（0=关闭；有效范围 1..3600 秒）：连续读值完全
  不变超过阈值后，样本附 `frozen_s` 注解，值一变化立即复位；
  metric_errors 样本不参与判定。
- **全链路可见**：分析快照 `state_reason` 追加 `values_frozen={x}s`，
  HMI/报告/审计同源可见；保存时范围校验（router_configuration 与
  ModbusSource 同规则，错误码 `modbus_frozen_after_range`），
  GET 回显白名单同步（编辑往返不丢参数）。
- **测试三层**：单元（冻结注解/复位/默认关闭/6 组非法参数）+ 真实
  pymodbus 服务器集成（network 场景静默设备被标记、健康设备不受累，
  分析引擎 state_reason 断言）+ API 配置往返与保存拒绝。

### 单实例容量标定（实测 + 推荐硬件档）

- 新增 `scripts/capacity_probe.py`：走生产同源 `Supervisor.run_tick`
  （分片并行 pull→analyze→真实归档 I/O），4 指标/1Hz/60s 窗口合成负载，
  可注入设备读取延迟；LLM 层按设计拆分（信号量隔离已由 scale-out 回归证明）。
- 实测（28 核工作站）：5/10/20/40/80 资产 tick p95 =
  0.076/0.152/0.357/0.696/1.443s，healthy 100%——60s 周期下 80 资产仅占
  2.4% 预算；200ms 慢读取 20 资产 p95 0.917s。**观测面不是瓶颈，LLM
  解读消化率才是**（4b 单卡 ≈2.4 问/分钟）。结论文档
  `docs/benchmarks/2026-12-23-single-instance-capacity.md`：入门盒子 ≤10
  台、单卡 4b ≤8–10 台活跃设备、20–40 台配强模型、更多拆实例。

### 仿真器安全端点加固

- OPC UA SignAndEncrypt / REST TLS 的证书与私钥必须成对配置，只配一半
  此前静默退回明文——现在启动即报错；新增 `tests/test_pressline_security.py`
  4 项回归（加密会话真握手、TLS 真连接、半配置拒绝）。
- MQTT 集成测试时序脆弱性根治：断言窗口锚定数据自身时间戳而非墙钟
  （真实 broker 投递延迟 0.1–0.5s 会裁掉边界样本）。

### 发布卫生

- SECURITY.md 支持版本表从 0.8.x 修正为 latest release 口径；本版本起
  恢复 tag/镜像与 CHANGELOG 同步发布（v0.11.0 漏打 tag 一并补）。

### 仿真产线多协议数据接口（Modbus TCP / MQTT / REST）

- 冲压线仿真器新增 **3 种协议接口**（OPC UA / Modbus TCP / MQTT / REST 共 4
  种），全部复用同一确定性物理模型，数值同源；现有 OPC UA 默认行为零变化。
  CLI：`python -m simulation.pressline --protocol {opcua,modbus,mqtt,rest}`
  （默认端口 4840/5020/1883/8090；mqtt 支持 `--broker` 外部 broker 或
  `--with-broker` 内嵌 amqtt 一条命令演示；rest 支持 `--api-key` 鉴权）。
- **Modbus TCP**：pymodbus ≥ 3.13 SimDevice/SimData 新 API；`registers.py` 是
  寄存器布局单一事实源（unit_id 1..8、基址 ×100、int16+scale 有损量化、
  op20 电流 float32 双寄存器大端、mode/fault_code 状态字 + running coil）。
- **MQTT**：Sparkplug B 风格信封 topic `oxpecker/pressline/{asset_id}`，
  `timestamp` 为 epoch 秒（浮点，匹配连接器数字分支按秒解释）+
  `payload` 嵌套；断连 1s→30s 退避重连。
- **REST/historians**：内存 ring buffer（每设备 ≈ 2h@1Hz），
  `GET /api/assets/{id}/samples?start&end` 带 `data` 信封；400/404/401 错误
  契约齐全。网络静默语义四协议一致（寄存器冻结/停发布/停追加/时间戳停滞）。
- **混合 demo**：`config.demo.mixed.json` 把 8 资产分布到全部 4 种协议；
  `scripts/gen_demo_configs.py` 从 registers.py 生成 Modbus register_map，
  杜绝手抄错。
- **测试**：`tests/test_pressline_interfaces.py` 18 项——真 pymodbus server /
  真 amqtt broker / 真 aiohttp server × 生产连接器全链路（非 mock）+ 四协议
  等价性断言（Modbus 在量化容差内）；全量回归 675 绿。本机真机 E2E：四协议
  全链路 story 剧本（Modbus 崩刃告警 / MQTT 过热 critical / REST healthy /
  OPC UA 计划停机）验证通过。
- **依赖**：运行时依赖零变化；amqtt>=0.12 仅入 dev extras（测试/演示用
  broker，生产建议 mosquitto/EMQX）；连接器代码（oxpecker/ingest/）零改动。

---

## 0.11.0 — 2026-12-23（告警出口 · 质量证据 · 操作员署名）

夜班不开 HMI 也能收到告警、误报/漏报率可答、"谁确认的"可追责——三项 P0
能力一次交付，均为默认零行为变化的可选增强。

### 告警通知子系统（HMI 可配置的通用 JSON webhook）

- **出站通道**：`notification_channels[]` 配置 + Settings 页"告警通知"面板
  （NotificationManager.vue）：路由（min_level/assets/subjects）、启用开关、
  模板、超时/抑重、测试发送即时反馈。不做原生钉钉/企微卡片、不做 SMTP——
  模板接入企微（默认模板即可用）/钉钉（关键词模式）/邮件网关，手册给三套
  现成模板。
- **密钥纪律**：webhook URL 可能含 access_token，整体 Fernet 入 CredentialVault
  （`notify-<id>`），配置只存 `secret_ref` + 掩码回显；复用现有依赖零新增。
- **投递纪律**：模板占位符白名单 + JSON 转义防注入；2xx 即成功，非 2xx/超时
  重试 2 次（2s/8s），最终失败落审计（kind=notify）不阻塞告警管线；通道级
  cooldown 抑重；单通道异常隔离。
- **两条路径全覆盖**：web 的 publish_alert 与无头 serve 的 _ServeAlertSink 都
  fire-and-forget 推送；配置热更即时生效。API `/api/notifications` CRUD+test
  归入配置保护类（无 PIN 不开放），编辑留 notify_config 审计，删除清 orphan
  凭据。

### 质量证据包（oxpecker benchmark）

- 新 CLI `oxpecker benchmark`：离线重放冲压线仿真（纯函数 values，不起 OPC UA
  server）→ 真实分析引擎 → 逐窗口真值标注（seed 决定的 fault_code/mode，
  无需人工标注）。默认 6 场景 × 3 seeds × 30 分钟 = 4320 窗口。
- **双混淆矩阵**：A = 确定性引擎层（零 LLM、秒级，precision/recall/FPR/FNR
  + 逐故障检测延迟）；B = LLM 判断层（`--llm`，复用 QA 共享路径，确定性
  判读器 alarm/nominal/unclear，reviewer 仅兜底）。诚实原则沿用 eval 循环：
  Provider 失败不编分，unclear 不入分母。
- 产出 benchmark-report.json/.md（模型/preset/seed/版本可复现三要素齐全）；
  同 seed 重跑逐字节一致；独立临时 workspace 不污染生产数据。实测证据报告
  归档 docs/benchmarks/2026-12-23-pressline-v0.11.0.md（本地 qwen3.5:4b，
  4320 窗口 + 153 例 LLM 抽样：引擎层误报率 0.0%、漏报率 13.2% 全为渐进
  磨损越阈前窗口，崩刃 60s 内检出 recall 100%；LLM 层与引擎一致率 96.9%）。
- **真值标注区间重叠判定**：planned（急停/换模）改按窗口区间与停机区间
  重叠判定，不再按窗口结束时刻瞬时探针——跨界窗口（如急停 [30,150) vs
  窗口 [120,180)）的重启瞬态此前被误标 nominal 记成假误报；与调度器逐
  tick 判 planned 的语义对齐。

### 操作员署名（最小可行，无 RBAC）

- HMI 确认/反馈必填署名（浏览器 localStorage 记住整班，换班改一次）；API
  层 `operator` 可选保持 CLI/脚本兼容。告警行写 `ack_by`，审计 actor 记
  `hmi:<名字>`，反馈笔记加【名字】前缀进学习闭环；CLI feedback 加
  `--operator`。署名是审计增强不是身份认证（单席位 PIN 模型不变）。

### 其它

- **仿真器崩刃信号可检性修复**：crash 特征原为每冲次约 1s 的窄脉冲，在
  1s 设备采样下每冲次只落 1 个孤立样本，被 persist≥3 持续性过滤正当抹掉
  ——真值 fault 而引擎永远 nominal（benchmark 与真机验证同时暴露的漏报）。
  崩刃改为持续基线抬升（电流 +160A、振动 +2.2mm/s）+ 原有冲击尖峰，
  warn 带持续越带可检，healthy 场景零误报不变。
- 版本三方同步 0.11.0（`__init__`/pyproject/CHANGELOG）+ compose 镜像钉版。
- 新测试：test_notify（16）/ test_notifications_api（8）/ test_operator（9）/
  test_benchmark（28）；HMI vitest 补 operator 透传与署名校验。
- HMI 补齐 en-US 的 19 个 notify_* 错误文案（与 zh-CN 键集对齐）：此前缺键
  导致 vue-tsc 消息 schema 双类型分裂（TS2719 级联 88 个 TS18046），
  对齐后类型检查恢复全绿且保留键校验。

---

## 0.10.1 — 2026-12-22（LLM 生产参数定型：上下文总闸 + FTS 检索 + QA/例程分流 instruct）

真实硬件（RTX 2000 Ada Laptop 8GB）上的 AI 可靠性实测矩阵驱动的发布：
两个真实失败机制根治后，qwen3.5:4b（thinking）定为生产质量档，
qwen3:4b-instruct 定为交互速度档，最优参数固化进入库文件——clone 即最优。

### 输出预算与时限（87a37c6）

- **thinking 输出预算饥饿根治**：`nanobot.runtime.json` 的 ollama-qwen
  `max_tokens` 4096→8192。实测 4096 时 learn 把 3 轮截断续写全烧在思考链上
  然后撞 600s 看门狗（思考 token 计入输出预算）；8192 后单轮写完，
  同场景 389.7s→常规 99s。

### 三项优化（0a2ed96）

- **context_tokens=16384（三角色）**：补上上下文总预算预检总闸。此前
  providers 未配置（=0 时 preflight 直接跳过），MEMORY.md 增长可无声挤爆
  窗口。实测 learn 输入 9706 tokens，预检真实工作。
- **memory_index: off→fts**：知识检索升级为 SQLite FTS5 BM25 按问题相关性
  排序（无 FTS5 自动降级 keywords），检索更准、窗口更省。
- **QA/例程分流 instruct**：新增 ollama-instruct preset（qwen3:4b-instruct/
  4096/0.1），routine 角色改指向它（300s）；learn/report 保持 thinking
  （600s/8192）。实测 QA 6.5–17s vs thinking 33–178s，交互提速约 10×。
- **QA 交付纪律**：系统提示词明令正文直接给完整答案、禁止用 message()
  工具交付后只留回执——实测 instruct 偶发 22 字符空洞回执的根因（短答案
  低于 B9 恢复阈值漏网），修复后 3/3 实质回答。

### 一键部署链路补齐

- compose ollama-init / install.ps1 / install.sh 默认拉取列表改为
  `qwen3.5:4b qwen3:4b-instruct`（与 runtime preset 对齐，均为 Ollama 官方可拉 tag）。
- 新增 `deploy/docker-compose.gpu.yml`：NVIDIA 主机 opt-in GPU 直通 override
  （默认 CPU 可跑不强制要求 GPU）。

### 文档同步

- llm-setup 重写：双模型分工、8192/600s 实测下限、context_tokens/fts 说明、
  参考硬件与延迟表（8GB 显存，QA 6–20s，learn 1–5min）。
- manual：`timeout_s` 默认 240→300 纠正 + 单轮迭代预算语义；thinking 预设
  ≥8192 标注。双语部署指南：thinking 实测下限 600s/8192、GPU override、
  中文版 NANOBOT_STREAM_IDLE_TIMEOUT_S 默认 300→900 纠正。
- troubleshooting：空回答条目更新为两种机制（预算饥饿/工具交付回执）。
- 双语 README：“7B 级”纠正为实测的 4B 双模型分工；Tests 徽章 495→596。

### 缺陷修复

- **快照列表缓存 NTFS 隐匿真相**：`list_snapshots` 的 (mtime, size) 目录键
  在 Windows/NTFS 高负载下失效——目录 size 延迟更新、mtime 同 tick，带外
  删除被缓存掩盖（/stats 计数与 QA 读门禁都信任该列表）。改键为
  (st_mtime_ns, 目录项数)：100ns 分辨率 + scandir 廉价计数双保险，仍免
  glob+sort。全量测试从偶发 1–2 红到连续两轮 596 全绿。

### 兼容性

存量配置零改动可加载；新参数全部在 config.sample.json / runtime 模板层，
无代码行为变更（QA 提示词追加交付纪律除外）。镜像钉版同步 0.10.1。

---

## 0.10.0 — 2026-12-19（冲压线仿真数据源重构：内置 simulator 移除，全链路真实 OPC UA）

**破坏性变更**：内置 `simulator` 数据源类型整体移除（配置/HMI/错误码/测试）。
所有演示、仿真与测试改由独立冲压线 OPC UA 仿真器（`simulation/pressline`）
通过生产同源的真实 OPC UA 链路供数——演示链路与部署链路完全一致。

### 冲压线仿真器（simulation/pressline，新仓库根包）

- **纯物理模型**：汽车覆盖件冲压线 8 资产 ×5 设备类型（拆垛机/2000t 六连杆主压机/
  800t 压机 ×3/穿梭输送机/卸料机器人/液压泵站），整线 10 SPM 共享冲次钟；
  主压机电流呈 待机→下压→峰值→回程 循环波形，振动随冲次调制，油温随负载慢积分。
- **整线状态机与联动**：Auto/换模/急停/午休；OP20 停机时下游 starvation；
  SICAR 风格模式字/故障字（非官方实现，文档明示）与 S7-1500 风格字符串 NodeId。
- **故障剧本**：默认 story 时间线（OP40 换模→OP20 轴承磨损→OP30 模具崩刃→
  机器人伺服过热→液压站油温漂移）+ `--scenario`/`--seed` + 可写 LineControl
  节点运行时注入；OP50 慢 tick（1.5s）天然制造覆盖率缺口。
- **部署形态**：镜像内置仿真器（entrypoint 检测 demo 配置自动拉起，零配置
  `docker run` 即演示）；compose `sim` profile 独立仿真容器分布式演练；
  安装器 `--with-sim`/`-WithSim` 裸机后台仿真；CI 新增 sim-smoke 真实拉数冒烟。

### 后端与 HMI（breaking）

- 删除 `oxpecker/ingest/simulator.py` 与 `SourceKind.SIMULATOR`；配置校验/
  错误码（`cfg_simulator_*` 三码删除）/schemas 白名单/readiness 映射同步清理。
- `server/demo.py` 重写：播种只保留不依赖数据源的历史账本（alerts/runlog/
  feedback/冲压语境知识），快照与报告交给真实调度器从仿真器采集；
  press_op40 计划停机窗口每次启动重锚定。
- HMI 连接器选项删 simulator（api/ConfigurationManager/SourceScan/i18n 双语）。
- `config.demo.json` 重写为 8 冲压资产 ×8 OPC UA 源；`config.sample.json` 改为
  部署对接仿真器样例。

### 测试迁移（24 文件）

- session 级进程内**真实 asyncua 服务器 fixture**（随机端口/固定 seed），
  预热+窗口排空的部署形态时序；regime 语义改真实路径（fault/offline→死端口
  真实连接失败，spike→LineControl 注入，degrade→模型级 wear 断言）。
- 新增 `tests/test_pressline.py`：模型单测（波形/状态机/剧本/seed 复现）+
  服务器集成（NodeId/单位/SourceTimestamp/慢 tick 覆盖率/注入-清除/discovery）。
- 全量 576 项 pytest / ruff / mypy / vitest 26 项 / vite build 全绿。

### 部署形态实测修复（Playwright 用户旅程，agent+sim 双容器）

四段真实浏览器旅程（PIN 登录→配置管理器扫描/映射/保存→阈值在线编辑→
报告/QA→告警确认→审计 runlog→中英切换→三视口）发现并修复后全部复测通过：

- **单文件挂载写配置失败**（`-v ./config.json:/app/config.json` + 非 root 容器
  下 .tmp EACCES / 挂载点 replace EBUSY）：新增 `persist_config_json` 原子写→
  原位 truncate-write 回退（errno 分类，持锁+备份不变），资产 CRUD 与阈值
  PATCH 共用；4 项挂载回归测试。
- **阈值带校验误拒**：未设 warn_min 时单改 warn_max 被"区间重叠"拦截——
  band_check 双界全空参考带跳过；high-side-only 参考带主张 (-inf, max]，
  crit_min 任意位置不倒置（与上侧豁免镜像对称）；真正倒置需有界参考带。
- **HMI 六项**：数字输入 looseToNumber 致 `.trim()` 崩溃锁死保存门禁
  （String 强转防御）；告警页筛选 chips/select 语言切换残留旧文案
  （labelKey+渲染期 $t+locale 重挂）；审计页补资产选择器；no_snapshot 等
  门禁码裸码泄漏详情页（copy.ts 映射+双语）；保存/删除后 Overview 滞后
  ~40s（主动刷新，实测 ≤5.7s）；重建后旧标签页陈旧 chunk 导航失败
  （router.onError 限一次自愈 reload）。
- 急停/崩刃故障注入→三资产 critical 告警→清除→恢复，API 级演练验证通过。
- **零配置 docker run 冒烟两项修复**：config.demo.json 漏配
  `window_assembly: watermark`（legacy 全窗口拉取排空缓冲，覆盖率钉在
  0.5、全部卡片 partial）；计划停机只在空窗口路径生效——换模中的设备
  仍上报待机样本时非空分析路径判 healthy，run_once 补加配置声明优先的
  downtime 覆盖（OP40 开场即呈现 planned_downtime）。两项均有回归测试。

---

## 0.9.3 — 2026-12-18（HMI 全站精修：可读性/触控/键盘统一，会话过期恢复闭环）

Operate 模式全站 polish（读得清、点得准、窄屏不挤压），保留深色工业风、信息架构
与色彩语义，不改后端与 API 契约。另收口部署文档与发布链路：镜像标签对齐最新发布、
deploy README 双语补全部署说明，补发 v0.9.2 tag 修复 GHCR 缺 0.9.1/0.9.2 镜像的漏打问题。

### HMI 精修（hmi）

- **可读性变量落地全站**：`--fs-eyebrow/meta/body/emphasis` 与 `--focus-ring` 统一
  共享组件与全部视图的文字层级、焦点环，24px 按钮触控下限。
- **会话过期治理**：`http.ts` 统一 `handleUnauthorized`（request/downloadFile/
  downloadJsonFile 三路 401 一致触发重认证）；`runtime.authEpoch` 计数器——重 PIN
  成功后各视图自动重试失败读取，不再停留未授权错误态；新增 http.test.ts 5 项
  401 契约回归。
- **窄屏存量 bug 修复**：语言切换按钮 `bottom:100%` 相对 `.shell` 解析被顶出视口，
  改为底栏内静态左簇，390px 零溢出；手机端资产 tab 条细滚动条提示可滑。
- **InfoTip 命中区透明扩展至 24px**（WCAG 2.5.8），视觉不变；修复两处 SFC style
  多余括号（typecheck/vitest 不查、仅生产构建暴露）。
- 验证：typecheck / vitest 22 项 / 生产构建全绿；Playwright 三视口（1440/768/390）
  ×5 页面 +4 tab ×中英文实测零溢出、键盘焦点环完整、控制台无 JS 错误、
  401→重 PIN→自动恢复端到端复测通过。

### 部署与发布（deploy/docs）

- 镜像标签 5 处对齐最新发布（compose + 双语 README docker run 示例），compose
  加注释注明 tag 须跟随 CHANGELOG 首条。
- deploy README 双语补全：环境变量表（PORT/CREDENTIAL_KEY 含生成命令/
  OLLAMA_API_BASE 带 /v1 与 loopback 重写语义/STREAM_IDLE_TIMEOUT_S）、配置挂载
  有意读写说明（可改 :ro）、无配置挂载 demo 兜底警告、新增 §2.1 llm profile
  手动启用步骤。
- 补发 v0.9.2 tag：GHCR 现含 0.9.2/latest（0.9.1 镜像仍缺，按需用最新版即可）。
- `.gitignore` 收编本地安装的 agent skills（`.qoder/skills/`）。

---

## 0.9.2 — 2026-12-18（定性运维反馈确定性沉淀：反馈账本章节，R7 防编造不弱化）

ui_stress_v1 压测发现的核心学习缺口收口：11 轮学习 8 轮被 R7 `no_evidence_numbers`
拒绝——4B 模型回应纯定性操作员反馈（保养记录/生产节拍）时只新增无数字章节，整稿
被拒，反馈永远进不了 MEMORY.md。本版本把"反馈沉淀"从模型服从性改为系统确定性保证。
后端测试 557 项全绿（新增 17 项），ruff/mypy 双零告警。

### 确定性运维反馈账本（learn）

- **系统自有章节 `## 运维反馈记录`**：`merge_feedback_ledger` 把 feedback.jsonl 中尚未
  落地的记录逐字合并进 MEMORY.md（按 note 文本幂等去重、最新提交胜出，上限 20 条，
  单条 280 字符，多行 note 折叠为单 bullet 防伪造标题）；全量记录仍以 feedback.jsonl 为准。
- **全失败路径兜底**：验证拒绝 / provider 失败 / prompt 超限 / N7 门控 / 无快照——
  模型稿件被拒时操作员记录照常落在**未改动的**既有知识上，审计事件 `feedback_ledger`；
  知识闭环不再被幻觉模型饿死。
- **成功改写不丢账本**：模型输出先剥离其伪造的账本副本，再确定性重注入真实记录；
  `keep_md` 携带权威账本，模型改写无权删除已落地记录。
- **R7 精确豁免不弱化**：仅当本轮确有账本合并时豁免 `运维反馈记录` 这一个系统章节；
  其余新章节仍须锚定证据数字，无反馈时 R7 原样拦截无数字编造；R6 对账本时间戳
  数字掩码（簿记非断言），note 正文数字仍受校验。
- **prompt 纪律**：反馈衍生的新章节必须引用 EVIDENCE 数字，纯定性洞察并入既有章节；
  账本章节对模型不可见（prompt 剥离）且明令禁止模仿。
- **游标语义收紧**：`last_feedback_ts` 仅在记录确已落地（验证写入或账本兜底）后前进，
  失败轮次持续重注入直至落地。

---

## 0.9.1 — 2026-12-18（LLM 上下文预算统一、无状态会话、超时语义、确定性方向词与结构警示）

真实盲测环境（焊装线 OPC UA + 本地 Ollama）取证驱动的 patch 版本：五项 LLM 边界改进
（共享上下文预检 / ephemeral 会话 / 超时语义 / 确定性趋势方向词 / 报告结构警示）+
前批发现与学习缺陷收口。后端测试 540 项全绿（新增 19 项），ruff/mypy 双零告警。

### LLM 边界改进（盲测取证驱动）

- **共享上下文预检（A1）**：`estimate_tokens` / `fit_blocks` / `preflight_prompt` 下沉
  `llm/context.py`，report / QA / learn 三路统一预算纪律——事实块（asset-spec /
  analytics-snapshot）绝不裁剪，辅助块反向截断或丢弃；超限落审计 `prompt_too_large`
  （不再误计 provider_failed，也不双计门禁拒绝）。generator 保留兼容 re-export。
- **无状态会话（A2）**：`LLMGateway.run(..., ephemeral=True)` 透传 nanobot；report 与 QA
  走 ephemeral，会话库不再被单次问答灌历史（learn 有意保持有状态）。实测 session 增长
  全部来自 learn，report/QA 零持久化。
- **超时语义（A3）**：provider `timeout_s` 默认 120→240s；compose 设
  `NANOBOT_STREAM_IDLE_TIMEOUT_S=300`（nanobot 默认 90s 流空闲即放弃重试，是长报告
  231s+重试的真实根因）；示例配置 learn cron 与 report 错峰（`3-59/7`）。修复后实测
  报告 75s 完成、零超时。
- **确定性趋势方向词（B4）**：`numeric_evidence.trend_word` 由 slope/r²/窗长/std 确定性
  推导（上升 / 下降 / 波动（拟合弱）/ 趋势未知），注入证据行与快照投影，三路 prompt
  要求逐字引用——消除 LLM 自述方向与数据矛盾。实测 30 指标方向词逐字一致。
- **报告结构警示（B5）**：`verify.py` 新增六章节完整性 + 中文占比（CJK≥0.3）检查，产出
  `warnings`（missing_section:* / low_cjk_ratio），盖章进报告注释与 snapshot_doc 并经
  `list_reports` 透出——警示不阻断归档，诚实留痕。

### 缺陷修复（前批收口）

- **配置解析**：loader 识别 provider `context_tokens` 与 `learn_evidence_max_chars`
  （此前被静默丢弃，预算配置不生效）。
- **OPC UA 发现**：浏览时读取节点 EngineeringUnit 作为建议单位（discovery +
  discovery_suggest）。
- **learn 证据预算**：`build_evidence_pack` 按 `learn_evidence_max_chars` 整窗裁剪，
  feedback / conclusion 永不丢弃。
- **徽章口径**：badge 增加 scope_note，说明 sample_count 为指标×帧合计、coverage 按帧计。
- **HMI**：Audit 页 watch 资产列表修复 assetId 为空；SourceScan / TabSettings 交互修复；
  阈值编辑逻辑抽出 `thresholdField.ts`（含单测）；i18n 补齐。

### 工程

- 全库 lint 收口：修复存量 ruff 告警（未使用 import / datetime.UTC 别名 / 未使用变量 /
  缺失 `Any` 导入等，多数为 0.9.0 时旧版 ruff 未覆盖），ruff 0.17 + mypy 双零告警。

---

## 0.9.0 — 2026-12-15（产品化发布：Windows 一键部署、LLM 编排、验收缺陷收口、文档体系）

面向真实现场部署的 minor 版本：一键安装覆盖 Windows/Linux，本地推理可选一并编排；
验收实测发现的五项缺陷全部修复；文档从 MVP 叙事升级为产品叙事。后端测试 495 项收集
（Windows 本地 491 绿 + 4 项 opcua 扫描项仅 Linux CI），ruff/mypy 双零告警。

### 新能力

- **Windows 一键安装** `deploy/install.ps1`：自动探测 Docker Desktop / 原生 venv 双路径；
  生成 PIN 与 Fernet 密钥（无依赖 fallback）；隐藏进程启动 + 登录自启计划任务；幂等重跑。
  参数 `-Native/-Docker/-WithLLM/-Demo/-Port/-NoAutostart`。实测暴露并修复两个真实缺陷：
  PS 5.1 UTF8 BOM 破坏 json.load（改 WriteAllText 无 BOM）；安装器未复制 nanobot.runtime.json
  到生成配置旁（install.sh 存量缺陷同步修复）。
- **LLM 一并编排**：compose 新增 `llm` profile（ollama + ollama-init 拉模型容器，
  `OXPECKER_LLM_MODELS` 可配）；install.sh `--with-llm`（Docker 走 profile / systemd 装主机
  Ollama）；gateway 新增运行时配置物化：`OXPECKER_OLLAMA_API_BASE` 环境变量把 loopback
  apiBase 重写进工作区副本，原文件/远端网关不动（容器内访问主机 Ollama 零手改配置）。

### 缺陷修复（验收实测发现）

- **win32 事件循环**：Windows Proactor 策略下 MQTT/OPCUA 采集全灭——cli.py 与 conftest
  统一 Selector 策略。
- **LLMUsage 归一化**：无 `.get` 的对象使 learn 写审计崩溃——gateway.to_dict 归一化。
- **调度有界锁 + 去重**：后台 LLM 任务持锁拖停整个调度、cron 重复排队——scheduler
  有界锁 + in-flight 去重；cron 报告成功补写审计行（带 provider+tokens）。
- **HMI**：dev-proxy Origin 重写、PIN 锁定空状态、i18n 迁移收尾。

### 文档与品牌（产品化）

- **双语 README 重写**：去 MVP 定位/鸟寓言/star 乞求/外链封面；SEO 副标题覆盖四协议；
  可验证测试徽章；文档矩阵表。头部：像素车间动画 → 封面插画 → 标题 → 横幅图表。
- **three.js 像素车间 hero**（docs/hero/）：等距 voxel 场景，CNC/窑炉/泵机/传送带分走
  OPC UA/Modbus/MQTT/REST 汇入边缘 Agent；信任门禁拒绝、本地 LLM 机柜、安灯、审计台、
  知识账本闭环；确定性 8s 时间轴，可拖拽环绕。README 用同场景逐帧捕获的 48 帧 GIF；
  pages.yml 自动发布 docs/ 到 GitHub Pages（首次自启用）。
- **操作手册** docs/manual.md：双语 8 章——概念/全量配置参考（默认值以 config/model.py
  为准）/连接器契约（含 Modbus register_map）/环境变量/API 速览/审计知识存储安全。
- **运行时序图**：双语 README 新增 mermaid sequenceDiagram（监控循环 + 门禁分支问答路径）。
- CONTRIBUTING/DESIGN 产品定位同步。

---

## 0.8.9 — 2026-12-11（P1 收口：版本事实源、门禁闭环、告警缓存、store 线程安全）

全量分析后的四项 P1 修复批次。后端测试 493 项全绿（新增 7 项），ruff/mypy 双零告警。

### 正确性（P1）

- **`/api/version` 单一事实源**：此前读 `importlib.metadata`——editable 安装升版本后未重跑
  `pip install -e .` 时 dist-info 停在旧版，API 报的版本比实际运行的代码旧（本地测试因此红）。
  改为直接取运行代码的 `__version__`，元数据漂移不再影响 API。
- **告警热路径接入读缓存**：`server/alerts.py::_read` 每个调度 tick / HMI 轮询都全量重读重解析
  alerts.jsonl——是 0.8.6 缓存纪律唯一漏掉的热路径。改走 `store.read_alerts`（(mtime,size) 键）；
  append 变 size、ack 重写变 mtime/size，缓存必失效，dedup/ack 语义不变。

### 健壮性（P1）

- **AssetStore 跨线程锁**：`asyncio.to_thread`（analyze / _save_and_prune）的 worker 线程与事件循环
  并发读写 `_jsonl_rows`/`_file_cache`/`_dir_sizes` 及 ledger 读-改-写序列，此前仅靠路径隔离维持。
  新增 `threading.RLock` 结构性保证：append/rewrite/truncate 与三个缓存的检查-解析-回填全部持锁。
- **Windows 原子替换重试**：`os.replace` 目标文件被其他线程打开读取时 Windows 报 WinError 5
  （POSIX 无此问题）——新增 `_replace_retry` 有界退避重试，快照写入/ack 重写/截断不再因毫秒级
  共享冲突丢写。并发测试（多线程 append+truncate+缓存读）三轮连跑稳定。

### 工程化（P1）

- **质量门禁闭环**：pyproject 新增 `[project.optional-dependencies] dev`（pytest/pytest-asyncio/
  ruff/mypy）；CI lint job 补上 mypy（此前只跑 ruff，CHANGELOG 宣称的“双零”无 CI 强制）；
  CONTRIBUTING 同步 `pip install -e ".[dev]"` 与 lint 命令。

### 开源体验（同版本文档与发布批次）

- **一键部署上主 README**：Quick Start 顶部新增 30 秒 `deploy/install.sh` 路径；
  “60 秒离线体验”改为自包含命令序列（含 venv 与 HMI 构建），消除隐藏前置；
  手工流程降级为“开发者 / 定制安装”。中英 README 同步，新增 CI 状态 badge，
  Development 节对齐 dev extras 与 ruff/mypy 门禁。
- **发布镜像路径**：compose 默认 `ghcr.io/happy-momo/oxpecker:0.8.9`（保留本地
  `--build`）；主 README 新增免 clone 的 `docker run` 快速路径；升级/回滚改为
  改 image tag 的具体操作。v0.8.9 tag 触发双架构（amd64/arm64）镜像首发。
- **SPA 未构建引导页**：`oxpecker web` 未构建 HMI 时 `/` 从裸 JSON 提示改为
  自包含 HTML 引导页（构建命令 / Docker 镜像替代 / API 链接 / 期望路径），
  新增 tests/test_onboarding.py 覆盖；后端测试 494 项全绿。
- **部署指南双语化**：`deploy/README.md` 重写为英文，中文原版保留为
  `deploy/README.zh-CN.md` 互链；删除重复粘贴的配置代码块；中文 README 的
  部署链接全部指向中文版。
- **三篇自助教程**：`docs/troubleshooting.md`（症状→根因→处置，覆盖五连接器/
  模型空回答/配置错位/SSE 反代/写保护/Windows）；
  `docs/tutorials/connect-your-first-device.md`（Modbus TCP 分步 + 扫描-建议-确认
  三段式 + 凭据 vault + OPC UA 证书）；`docs/llm-setup.md`（Ollama 与在线 API
  双路线可抄配置，含 ${VAR} 环境变量注入与 /api/health 自检）。中英 README 挂链。
- **Windows 原子替换重试全路径收口**：全量测试间歇性抓到
  `memory_service._rewrite` 的 WinError 5（0.8.9 只覆盖了 asset_store 三条
  路径）。`_replace_retry` 推广到其余六处原子替换：memory claims 重写、
  凭据 vault、ledger 迁移、任务台账压实、配置写回（router_assets /
  router_configuration）。单测 15 连跑 + 全量三轮全绿，flaky 消除。
- **工程惯例补齐**：SECURITY.md 新增支持版本表与私有 advisory 直链（原有
  Scope/响应承诺/safe-harbor 保留）；pyproject 补齐 readme/keywords/classifiers/
  `[project.urls]`（仅备元数据，不发布 PyPI）；中英 README 贡献节挂
  SECURITY/行为准则链接。

---

## 0.8.8 — 2026-12-10（安全收口与服务图统一）

全面体检（代码质量、功能完整性、安全健壮性、测试覆盖四维并行审计）后的修复批次：3 项高危、3 项承诺缺口。后端测试 477 项全绿（新增 24 项），ruff/mypy 双零告警。

### 安全（P0）

- **快照详情接口任意文件读取（LFI）**：`read_persisted_snapshot` 曾把绝对路径直接透传
  `read_text`——一条 `GET /api/<any>/snapshots/<绝对路径>` 即可读出 config.json（含
  hmi_pin）。现无条件取 basename 并解析在 snapshots 目录内。
- **无 PIN + 非 loopback 绑定拒绝一切写请求**：同机反代拓扑下远端请求全部以 loopback
  源地址出现，旧豁免等于向远程开放全部写端点。写保护改为绑定地址感知（复用既有
  `hmi_host` 配置）：绑 0.0.0.0 且无 PIN 时写/扫描一律 403（反向代理拓扑必须设置
  hmi_pin）；demo 配置保留豁免；`OXPECKER_ALLOW_OPEN_HMI=1` 仍是显式逃生口。

### 功能修复（P0）

- **web 模式接入回顾评估闭环**：`eval_cron` 在部署主形态（`oxpecker web`）下从未触发——
  AppState 组装 Supervisor 时漏传 eval_engine，设置页却按 eval_cron 显示"已启用"。
  cli/server 统一走新的单一 ServiceGraph 工厂（`oxpecker/graph.py`），服务图只在一处
  组装、接线不可再漂移；Supervisor 同时注入共享 QAEngine，run_monitor 不再每 tick 重建。

### 功能完整性

- **报告归档纳入保留策略**：`max_reports`（默认 90）——`reports/<date>/` 此前永久累积，
  是磁盘承诺的最后一块无界面。
- **feedback 台账上限**：`max_feedback_rows`（默认 2000），并纳入 store 单写者纪律。
- **任务台账压实**：`.tasks.jsonl` 每次启动恢复后压实到最近 1000 行。
- **`runlog_enabled=false` 真正停写**：该开关原先只门控剪枝，审计账本照写。
- **移除 REST/MQTT 源的 `poll_interval_s` 死校验**：只有 PollingSource（opcua/modbus）
  真按该字段轮询，REST/MQTT 节拍由 `monitor_interval_s` 决定。

---

## 0.8.7 — 2026-12-09（正确性加固、告警可达性与工程化收口）

全量代码审查（FastAPI/SSE 后端、数据链路、HMI 关键路径、部署安全）后的修复批次：1 项部署阻断、5 项数据正确性、1 项告警可达性、4 项知识库防腐、以及一批工程化收口。后端测试 453 项全绿（新增 33 项），ruff/mypy 双零告警。

### 部署阻断（P0）

- **Docker 启动链修复**：CMD 使用了 CLI 不存在的 serve 参数（argparse 启动即退出）；HMI 前端 bundle 不在 site-packages 解析路径上。CI 增加"镜像必须真正启动"冒烟：`/api/health` 可达且 `/` 返回 SPA 页面而非"前端未构建"JSON 提示。
- **安全默认值反转**：无 PIN 且绑定非 loopback 地址的 web 服务直接拒绝启动（`OXPECKER_ALLOW_OPEN_HMI=1` 为文档化的显式逃生口）；写接口纳入 PIN 认证；阈值 PATCH 加配置锁。

### 数据正确性（P1）

- **save_snapshot 排序**：写入前按 ts 排序，乱序样本不再污染相邻窗口。
- **eval 台账 ts 键名**：与 stats 读取端对齐。
- **单节点/单寄存器故障隔离**：OPC UA / Modbus 拉取按节点逐一 try/except，部分失败在样本上以 `metric_errors` 列表随行，分析引擎在 `_state_reason` 中以 `node_read_errors_in=N samples` 显式计数——只有全部失败才抛错让重连退避机制看到真实断线。
- **watermark 设备时钟超前不再卡死**：`last_pull_end > now` 时排空 `[now, last_pull_end)` 区间而非零跨度空转。

### 告警可达性（MED-6）

- **真实告警不再被数据不足隐藏**：读门控（read gate）在快照虽 INSUFFICIENT / 低覆盖但确定性层已算出 warn/critical 判定（`has_real_alert`：指标越限或超限次数>0）时放行降级读，reason 标注 `degraded:<cause>`；答案前缀 `[数据置信度低：…]` 显式告知操作员。快照状态判定保持诚实——INSUFFICIENT 仍是 INSUFFICIENT，只是不阻断可达的告警。serve 模式将降级放行写入 runlog。

### 知识库防腐（P2-A）

- **无数字幻觉拦截（R7）**：learn 校验新增爆发级规则——所有新增小节引用的证据数字为零即拒收（定性小节合法，携转小节不重复审查）。
- **confidence 前缀不进台账**：`[confidence: low]` 戳只在记忆文件中，台账记录干净文本。
- **冲突排除统一**：`memory_conflict_policy != "off"` 时 legacy（naive）检索路径同样排除 contested/superseded 标题——台账不再是"记录了但从不执行"的摆设。
- **操作员反馈不进 prompt**：反馈行在 EVIDENCE 块内以数据呈现，learn 提示词明确其为待对齐的观察而非指令。

### 工程化（P2-B）

- **CLI**：`--version`（对接 SECURITY.md 报告入口）；`setup --noop` 移除；serve 循环支持有界测试。
- **配置**：未知顶层配置键在 stderr 警告（拼写错误不再静默失效）。
- **静态检查**：`[tool.ruff]`（E9/F/I/B/UP，oxpecker/ 范围）+ `[tool.mypy]` 起步配置，CI 增加 lint job；68 源文件 mypy 零告警（duck-typing 缝隙显式 `type: ignore` 并注释缘由）。
- **文档**：DESIGN.md §6 模块树改写为实际布局。

---

## 0.8.6 — 2026-12-07（读路径节流与网关治理可观测）

兑 0.8.4 可靠性加固留下的两笔观测债：热路径重复读盘/建索引，以及熔断与优先级通道的治理状态从未暴露。后端测试 420 项全绿（新增 17 项）。

### 读路径节流

- **A1 检索索引复用**：`ContextBuilder` 持 per-asset `MemoryService` 实例缓存——此前每次 QA/报告/学习都在函数内临时新建实例，FTS5/关键词索引每问一次重建一次（几十毫秒到秒级），per-asset 键控缓存后索引常驻；未知资产仍返回 None 不毒化缓存。`QAEngine`/`ReportGenerator` 构造时改为共享 builder：优先采纳注入的 `context_builder`，否则 `getattr(gateway, "ctx", None)`（LLMGateway 早已持有共享 builder），MockGateway/测试桩无 ctx 属性则自建——行为兼容。
- **A2 台账读缓存**：`AssetStore` 新增 `_cached_jsonl()`（(mtime, size) 二元组键）供 `read_runlog`/`read_alerts` 使用——追加必变 size、原子重写必变 mtime，缓存不会 stale；返回共享 list 的拷贝防调用方污染。`/api/stats`、`/api/metrics`（Prometheus 每 scrape 全量读盘）、`/api/overview` 的未确认告警计数全部改走 store 接口。`dir_size()` 新增 TTL 节流（默认 5s）：/stats 每页加载的 rglob 整树走免变成至多每 5s 一次。

### 网关治理可观测（B1+B2）

- **B1 熔断状态暴露**：`provider_health()` 接线到两处观测面：`/api/metrics` 新增 `oxpecker_llm_breaker_open`/`_consecutive_failures`/`_cooldown_seconds` 三组带 provider 标签的 gauge；`/api/stats` 新增 `llm.breaker` JSON 块。0.8.4 的熔断器至此真正可见——死 provider 处于冷却、半开探测、指数退避到第几轮，运维一眼可查。
- **B2 队列水位指标**：`_PrioritySemaphore.stats()` 暴露空闲许可数 + 等待队列按 lane（interactive/batch）分桶计数，`LLMGateway.queue_stats()` 转发；`/api/metrics` 新增 `oxpecker_llm_queue_waiters{lane=...}` 与 `oxpecker_llm_permits_free`，`/api/stats` 同步 JSON。交互请求排队积压（人等机器）在 Prometheus 告警规则里可以直接写阈值了。
- **防御性接线**：两处端点均用 `getattr(state.gateway, "provider_health", None)` 探测——MockGateway（demo 模式）只暴露 run()，拿不到治理方法时该组指标序列静默缺席（/metrics）/字段为 null（/stats），不 500。`render_metrics` 新参数带默认值，既有直接调用测试零改动通过。

### 兼容性

- 零新配置键零行为变化；缓存失效语义依赖 0.8.4 建立的 jsonl 单写路径纪律（追加/重写必经 `append_row`/`rewrite_rows`）与 0.8.5 的账本收编；配置热重载只编辑 assets/sources，memory_* 全局键不可变，per-asset 缓存无失效风险。

---

## 0.8.5 — 2026-12-07（N8 账本治理：claims/conflicts 无限增长与检索误伤修复）

兑0.8.4 兼容性节末尾留的债：`memory_claims`/`memory_conflicts` 账本无限增长，且检索排除语义存在误伤 bug。后端测试 403 项全绿（新增 7 项）。

### 根因（两个叠加 bug）

- **无界增长**：`record_claims` 每次学习把 MEMORY.md **所有 section** 重新追加一遍——而 MEMORY.md 是重写合并制（内容没变也照加），每写一次涨 N 行，两本账永无上限；
- **检索误伤（更隐蔽）**：`retrieve()` 按“任意一行命中即生效”判定 excluded/staled——同 heading 累积几十行后，一次历史 supersede 就把该话题**永久烧毁**（写得越多烧得越广，与账本增长互相放大）。

### 修法（v0.8.5 语义）

- **去重**：话题已有文本完全相同的 claim 行（取最新行，无论状态）则不再追加——防止重写同样内容洗白 contested 判定；
- **裁剪**：写入后原子重写为“每 (heading, status) 保留最新一行”——superseded 行是冲突见证（旧值是什么），active/contested 行是活断言，每话题各一行；超 `_CLAIM_LEDGER_CAP`（默认 200）丢最旧；
- **conflicts 封顶**：超 `_CONFLICT_LEDGER_CAP`（默认 50）丢最旧（预生长期依赖的旧部署在首次写入时自然收缩）；
- **检索最新行语义**：按 heading 取最新行判定 superseded/contested/stale——历史 supersede 换新值后话题恢复可检索，不再永久排除。

### 兼容性

- 零新配置键：两个 cap 是模块常量（同 eval 账本模式）；存量臃肿账本首次写入自动收缩；HMI knowledge 端点 / `build_conflict_block` / demo 种子读的还是同一文件同一种 v2 拼写，无需迁移；旧测试全部无改动通过。

---

## 0.8.4 — 2026-12-07（可靠性加固：账本单写路径与 LLM 网关治理）

针对评审确认的五个实际使用与性能问题：两条账本无限增长缺陷（含 v0.8.3 P4 计数器静默失效的诚实指认）、网关无熔断、交互请求排在后台任务后的优先级倒置、热路径逐请求读盘、知识检索太浅。后端测试 396 项全绿（新增 23 项）。

### 账本单写路径（问题 1：alerts/eval 无限增长）

- **根因（诚实指认自己埋的 bug）**：v0.8.3 的 `_jsonl_rows` 计数器只在首次 touch 计数一次；`alerts._append` 走裸 `open("a")`、`eval._append_eval_row` 自带全量重写，都不经 `append_row` → `cached <= keep` 恒真 → **截断永不发生**，两本账在长期运行部署上无界增长。docstring 里声称的“外部写入由 mtime/size 漂移检测懒重计”从未实现。
- 修法不是实现漂移检测（复杂且为谎言缝补），而是**单写路径纪律**：所有 jsonl 写入经 `AssetStore`——`append_row`（计数 +1，已有）+ 新增 `rewrite_rows`（tmp+`os.replace` 原子全量重写，写后计数 = len(rows)）。`alerts._append`/`_write`、`eval._append_eval_row` 全部改走 store，顺带修复 alerts ack 裸 `open("w")` 崩溃截账本的隐患，并消除 eval 每 append 全量重读的 O(N²) 写模式；注释与 docstring 同步改为如实契约。

### 网关熔断（问题 2：死 provider 每次请求吃满 timeout）

- `LLMGateway` 新增按 provider 键的熔断器：连续 `provider_breaker_threshold`（默认 3）次失败 → 打开冷却 `provider_breaker_cooldown_s`（默认 60s，重复开启指数退避 ×2 封顶 900s）；冷却到期自然半开探测，成功全复位。`run()` 候选循环先查熔断：打开的 provider 直接跳过；全部跳过 → 立即返回快失败（不再烧 timeout）。时钟可注入（测试假时钟驱动状态机）；`provider_health()` 暴露状态供未来 /metrics 消费。

### 交互优先级通道（问题 3：操作工 QA 排在 learn 后面）

- `LLM_PRIORITY` contextvar + `interactive_llm_scope()` 上下文管理器；新 `_PrioritySemaphore`（`llm_max_concurrent`，默认 3）：交互请求插队到等待队列前部，同优先级 FIFO 保序，取消安全（已授予后取消则归还许可）。QA 问答 / 手动报告 / 手动学习 / 扫描建议四个 HTTP 入口包 scope；`_run_bg_job` 显式置回 batch（防交互上下文泄漏进 cron 后台任务）。交互抢占只在人排队时发生，不产生持续饿死。

### 热路径快照缓存（问题 4：QA 每问一次读一次盘）

- `AssetStore` 新增 (mtime, size) 键缓存：`latest_snapshot()`（QA 读门禁/`_latest` 三调用点接线）、`read_asset_md`/`read_memory_md`。快照文件不可变（新快照 = 新文件名），缓存自然失效；返回共享 dict 钥只读视图，调用方不得原地修改（docstring 钉死）。

### FTS5 检索（问题 5：知识检索太浅，opt-in）

- `memory_index` 枚举扩展 `fts`：SQLite FTS5 bm25 排序，接口与 keywords 完全同形。**自分词策略**：复用现有 `_tokens`（英文词 + CJK 2-gram），token 拼接喂 unicode61 表——绕开 trigram 对 2 字中文查询的失效问题，插入/查询同源分词；title token 双写加权；无命中回落最近条目。`:memory:` 库 + mtime 失效重建（无 sidecar 文件无迁移）；FTS5 不可用时透明回落 keywords + log 一次。默认仍 keywords，存量行为零变化。

### 兼容性

- 四个新配置键（`provider_breaker_threshold` / `provider_breaker_cooldown_s` / `llm_max_concurrent` / `memory_index: fts`）全部带默认值，存量配置零改动可加载；默认值下除熔断/优先级新增行为外语义不变；fts 为 opt-in。`memory_claims`/`conflicts` 账本治理留待后续版本（牵动 N8 superseded 语义）。

---

## 0.8.3 — 2026-12-04（规模化改造：调度雪崩修复与采集层统一）

面向多资产部署（数十到百级设备）的四阶段改造：tick 内长任务串行引发的“03:00 雪崩”、coverage 零容差误判、资产串行采集、采集循环重复实现、账本全量重写。后端测试 365 项全绿（新增 18 项）。

### P0：cron 任务去阻塞（`scheduler.py`）

- **根因**：deep_report / learn / eval 三个 LLM 长任务在调度 tick 内串行 `await`（cron 日档触发时 100 资产 ≈ 50 分钟），期间快照全部越过 STALE 线 → 读门禁集体拒绝 → “03:00 全场不可问答”。
- `run_due_jobs` 改为 **fire-and-forget 后台任务**（`_spawn_bg_job` + `_bg_tasks` 集合防 GC），tick 时长从 `N × LLM` 缩回 `N × (pull + analyze)`；任务体仍在 per-asset 锁内与 run_once 互斥，异常落 runlog 审计；eval 的采样 seed 从 slot 派生，去阻塞后确定性不变。
- `_job_sema: asyncio.Semaphore` 限流并发 LLM 任务，新配置键 **`max_concurrent_jobs`**（默认 2，本地 Ollama 最安全并发 1–2）；`stop()` 时 cancel 并排空在飞任务，不留孤儿协程。

### P1：coverage 状态判定容差（`coverage_full_tol`）

- **根因**：真实 OPC UA 源实测 coverage 0.967（样本时间戳用设备时钟 SourceTimestamp，窗口端点用墙钟切割，骑跨损耗永远拿不到 1.0），零容差 `< 1.0` 判定使其永久 PARTIAL，信任度封顶。
- 新配置键 **`coverage_full_tol`**（默认 0.05）：仅作用于**状态判定**（`coverage < 1.0 - tol` 才降 PARTIAL），数值 coverage 落盘不变——审计、评测、LLM 证据继续看到真实分数，数值层诚实 + 状态层宽容。
- 加载校验红线 `0.0 ≤ tol < coverage_threshold / 2`（容差不可能吞掉 PARTIAL/INSUFFICIENT 分界语义）；`analyze(config=None)` 保持 legacy 零容差，老调用者 bit-for-bit 不变。

### P2：资产分片并行（`Supervisor.run_tick`）

- tick 内资产采集+分析原本线性串行（`N × (pull + analyze)` 墙钟时间）；新增 `run_tick(on_snapshot)` 按 **`max_shard_size`**（默认 8）分片 `asyncio.gather`，per-asset 锁 + `to_thread(analyze)` 线程池语义不变，只压缩墙钟时间。
- 交付通过 `on_snapshot(asset, snap)` 回调（bus publish / 告警 / 打印留给调用方），web 循环（`app.py`）与 CLI serve（`cli.py`）同构收敛到 `run_tick`；`shard = 1` 精确复现 legacy 串行为。

### P3：PollingSource 统一采集骨架（`ingest/base.py`）

- 新增 `PollingSource(DataSource)`：后台轮询循环（deadline 锚定节拍——平均周期精确不漂移、失败退避 1s→30s、session 跨 poll 长连接）、有界缓冲（deque maxlen 10000）、`pull` 排空半开窗口并保留未来样本、`aclose` 排空生命周期。子类只需实现三钩子 `_open_session / _close_session / _read_one_sample`。
- **Modbus 语义坍缩修复**：原实现 `pull` 内逐寄存器现读现返（连→读→断），所谓 poll_interval 只是调度侧参数——后台循环落地后 Modbus 成为真采集源；时间戳取读完成时刻的墙钟（Modbus 协议无设备时钟），样本时钟与窗口切割同时钟域，骑跨损耗反而小于 OPC UA。本地 TCP 服务器实测 0.35s 内 ≥ 2 样本且落窗内。
- **OPC UA 重构**：继承 PollingSource 删除 83 行重复循环实现（258→179 行），SourceTimestamp 语义与安全策略/用户凭据行为不变。

### P4：账本截断计数触发（`asset_store.py`）

- `truncate_jsonl` 原每 tick 全文件读+重写 runlog/alerts 账本（N 资产 = 每 tick N 次全文件 IO，而超限几乎从不发生）；新增 `_jsonl_rows` 行数缓存 + `append_row` 统一追加路径（计数 +1），cheap-path 判定未超限直接返回（**文件 mtime 不变**），外部写入首次 touch 时懒重计。

### 兼容性

- 三个新配置键（`max_concurrent_jobs` / `coverage_full_tol` / `max_shard_size`）全部带默认值，存量配置零改动可加载；默认值组合下行为兼容（P1 状态判定是唯一语义变化点：0.95–1.0 的 coverage 从 PARTIAL 升为 HEALTHY，属纠错而非漂移）。

---

## 0.8.2 — 2026-12-03（点位自动扫描：数据源配置从“手抄点位”到“扫描-建议-确认”）

配置痛点：用户必须预先知道每个点位的精确标识（OPC UA NodeId / Modbus 寄存器地址 / MQTT topic 字段），这些都是设备侧知识。三段式流程取代手抄：扫描（确定性）→ LLM 映射建议（fail-closed 校验）→ 人工确认后走既有保存路径。后端测试 346 项全绿（新增 27 项）。

### 点位发现 `oxpecker/ingest/discovery.py`

- **OPC UA**：从 `Objects` BFS 地址空间（深度 10），仅保留可读（Good 状态 + AccessLevel 校验）的数值变量，附带当前值与 BrowseName 证据；ref 为规范 NodeId 形式（`ns=2;i=3`，与 node_map 契约一致）。
- **Modbus**：指定区间批量读（PDU 125 寄存器/2000 线圈上限，总数 ≤ 2000），区间级启发式过滤恒定区间，结果诚实标注 `heuristic: true`。
- **MQTT**：通配订阅观察（3-60 秒可调），记录 topic、消息数、payload 结构（JSON 字段形状/标量类型）。
- URL 安全校验复用生产 Source 构造器（SSRF/协议/端口零重复实现）；扫描不写配置、凭据仅内存传递不入日志。

### LLM 映射建议 `oxpecker/llm/discovery_suggest.py`

- 确定性预筛选（工业词表 + 意图 token 相关度评分）取 top 150 送 LLM，防 token 爆炸。
- **防幻觉 fail-closed**：建议的 ref 必须存在于扫描结果、metric_key 必须过生产 regex，违者整条丢弃并如实上报 `dropped` 计数；同 metric_key 冲突取最高置信。
- provider 不可用/解析失败诚实降级为纯手动勾选，不阻塞扫描。

### API `oxpecker/server/router_discovery.py`

- `POST /api/connectors/scan`（后台任务 + token + SSE 进度，同 report/learn 先例）、`GET /api/connectors/scan/{token}`（结果缓存 10 分钟/容量 32）、`POST /api/connectors/suggest`（同步）。
- runlog 审计 `kind="scan"`（成功/失败均记，带 elapsed 与 found 数）。

### HMI `SourceScan.vue`

- 编辑器内嵌扫描面板：开始扫描（复用 SSE 进度）→ 点位表格（分页 50 行，可改 metric_key/单位/描述）→ 意图输入 + AI 推荐映射（低置信标黄提示）→ 勾选应用到指标表单（自动组装 node_map/register_map 行）。保存仍走既有 POST/PUT，零保存层改动。
- 批量点位操作：关键词过滤（多词 AND、命中计数）、表头本页全选/半选态、「全选当前过滤结果」跨页全选、清除选择、「预填 metric 键」。
- metric 键自动填写：勾选即根据扫描结果预填（AI 建议 metric_key 优先，路径尾段兕底，非法首字符加 `k_` 前缀），描述同步预填；人工已输入的值永不覆盖，输入框始终可改。
- AI 建议命中行显示置信度徽标（低置信黄色）。

### HMI 点位密度治理（总览 + 资产页）

- **总览台账行摘要化**：每设备最多显示 3 个指标值，按严重度降序（crit > warn > ok，同级保持配置序）——异常永远优先可见；其余收进 `+N` 徽标（hover 列出全部 key），行高恒定，扫描型 50 点位设备不再把台账撑成多行长条。
- **光谱带换行不裁切**：设备多时光谱带自动折行成多行（原 `overflow: hidden` 会直接吞掉尾部设备段）；tooltip 同步摘要化（前 3 个 worst 指标 + “…等 N 项”）。后端 `/api/overview` 新增 `runtime.latest_levels`，SSE 遥测同步更新，排序依据实时。
- **实时页概览翻页**：warn/crit 行提取为列表顶部不分页块（实时重排、永远首屏可见）；正常指标按配置顺序稳定分页（每页 12 行，分页器与历史页同交互语言）——既保异常可见性又保翻页稳定性（SSE level 波动不会让行在页间跳动）。
- **历史表横向滚动**：点位多时每指标一列撑破容器 → 容器 `overflow-x: auto`。
- **术语悬浮说明（InfoTip）**：可信度/覆盖率/设备状态/指标等级/数据年龄/DATA-SCOPE 六个术语在出现处带问号图标，悬浮弹出权威解释；文案全部来自后端实现（gates.py trust_from_state / engine.py _compute_coverage 等，每条注明代码出处，见 hmi/src/theme/terms.ts），改代码必同步改文案。
- **数据年龄修复**：资产页事实行的数据年龄把毫秒差当秒格式化（`rt.nowSec*1000 - t` 结果是 ms，却对着 60/3600/86400 秒阶梯判断），年龄被放大约 1000 倍——2 分钟新的数据显示为 “1d”。归一化回秒后修正；全项目 nowSec 用法已逐一核查（其余 5 处单位均正确）。
- **连接器映射回显修复**：GET /api/configuration 的脱敏白名单只覆盖 REST 与 simulator，OPC UA node_map / Modbus register_map / MQTT field_map 被全部过滤——编辑时映射区为空，重存 OPC UA/Modbus 被拒（“每个指标需要一个 NodeId”），MQTT 则静默丢失映射。白名单改为按 kind 与后端校验对齐（schemas.py `_REDACT_ALLOWED_PARAMS`），顺带修复 backup.json 导出同样丢映射的问题；新增编辑往返回归测试。
- **问答抽屉可固定（pin-to-dock）**：抽屉头部新增图钉按钮——固定后变非模态侧栏：无遮罩、ESC 不关闭、主内容自动让位 420px、跨路由保持，专为一遮罩挡图就无法“指着图问”的痛点；再点图钉或关闭恢复为抽屉。窗口窄于 900px 自动取消固定（小屏无空间）。会话线程存 pinia/localStorage，切换形态不丢。
- **删除 /qa 孤儿路由**：全屏问答页从 UI 不可达（rail 的问答入口只开抽屉不导航），属死代码；删除 Qa.vue 与路由项，QaPanel 的 fullscreen prop 一并清理。旧书签落到 NotFound 面板。
- **详情页 AI 解读卡增强**：只取报告首段 400 字的静态卡 → 结论 + 异常/建议首行（提取自报告 Anomalies & Detections / Recommendations 章节，截断 160 字悬停看全文）+ 时效（“x 分钟前”替代平面时间戳，超鲜度门禁后整卡变暗提示“这不是当前画面”）+ 两个出口：追问（带本资产上下文开问答抽屉）/ 查看报告（AssetDetail 新 provide gotoTab 跳报告 tab）。提取时去除 markdown 粗体标记。
- **详情页活跃告警卡增强**：时间戳改为持续时长（“已持续 47m”，rt.nowSec 秒级驱动实时跳动）；卡顶新增触发指标行（当前 warn/crit 的指标 + 实时值，offline/stale 不编造原因）；>3 条折叠（“展开全部 N 条”）并附“全部确认”一键清尾（调后端 ack-all 端点）；确认中/失败态与单条确认同语义。
- **批量确认不刷新 bug 修复（方案 B：确认路径统一走 store）**：全场确认/批量确认本页此前是裸 API 调用——后端 ledger 重写成功但 rt.alerts 从不更新，告警表、severity 计数 chips、台账徽标全部继续显示已确认的告警，直到整页刷新才消失；单条确认则走 rt.acknowledge 本地同步，两路径同语义不同实现。修复：store 新增 acknowledgeMany/acknowledgeFleet（API 成功后本地镜像置 acked + 重算台账徽标，subject 过滤词表与后端对齐含 crit→critical 归一）；AckDialog 与 TabLive 的全部确认路径改调 store action，任何消费者自动获得同步状态。新增 vitest 回归（14 项全绿）。
- **设置页指标阈值搜索 + 分页**：多点位资产（扫描配置 50+）的阈值带全部平铺渲染，一屏只能滚动盲翻；改为搜索框（key/描述大小写不敏感匹配，命中计数显示在面板头）+ 每页 10 条分页（与实时页分页器同交互语言）。正在编辑的行不受翻页/筛选丢失：搜索时自动跳到包含编辑行的页；面板头显示 “命中 N / 总 M 项”；清空搜索一键归位。
- **本地 LLM 测试链路打通（Ollama 实接）**：dev 环境此前 demo=true 装的是 MockGateway（从未调过真模型），且仓库两份配置有四处断点：config.dev.json providers 为空（gateway 直接 ProviderUnavailable）、缺 defaults.config_path（nanobot 找不到仓库的 runtime 配置，回退不存在的 ~/.nanobot/config.json）、nanobot.runtime.json 的 apiBase 写在 modelPreset 内是无效字段（nanobot 0.4.2 的 ModelPresetConfig 无此字段，静默吞掉）、预设模型 qwen2.5:7b/qwen2.5-coder:3b 本机不存在。修复：apiBase/apiKey 移入 providers.ollama、预设换成本机实有的 qwen3.5:4b（报告/学习 online 档）与 gemma4:latest（问答/点位建议 routine 档）、max_tokens 按思考型模型放宽（qwen3.5/gemma4 都是 thinking 模型，小额度会被推理链吃光导致正文为空）、工具开关移到顶层 tools 字段（原 agents.tools 位置无效，19 个工具全注册拉长每次请求的系统提示）减至 5 个。dev_server 由系统 Python 启动缺 uvicorn，改用 .venv 解释器并接管端口（旧 worker 残留需杀 spawn 子进程）。端到端实测：QA 23.1s（gemma4，真实快照上下文中文答复）+ 深度报告 36.6s（qwen3.5:4b，1257 tokens，DATA-SCOPE 头部 provider: ollama-qwen）。
- **LLM 输出语种契约落地（报告/学习中文化）**：系统 5 处 prompt 全英文，其中报告与学习两处无任何语种指令——真模型输出语种随模型心情（中文上下文占比高时恰好中文，无保证），与 mock 模板“英文章节头 + 中文正文”的既定设计分裂。修复：报告 prompt 显式要求正文/表格/列表用中文（简体），并钉死 6 个章节头保持英文原样（前端 AI 解读卡 extractSectionLine 与后端 prev-conclusion 提取按英文章节头字符串切分，属跨模块契约）；学习 prompt 要求知识条目中文（含存量英文条目重写时翻译），metric key/单位/数字/markdown 结构不变。QA 不动（已有 Answer in the user's language，跟随用户语种）；评测循环不动（reviewer 输出 JSON 枚举语种无关，answerer 价值最低）。实测：报告 6 章节头全英文 + 正文全中文（阈值引用/结论/建议均为中文）；MEMORY.md 重写为中文三指标洞察（数字全部可溯源 EVIDENCE 块，validator 通过，旧条目正确 superseded）。pytest 347 项零影响。

### HMI 编辑器（ConfigurationManager）

- 监测指标改为可折叠卡片 + 分页（每页 6 项）：卡头展示 key 与单位摘要，展开才渲染全部 11 个字段；扫描应用几十个指标后编辑器不再无限拉长。新建/添加自动跳页展开，删除自动回退页码。
- 扫描应用映射改为全量重建（不再追加），node_map 键与指标集不再漂移；OPC UA 保存前前端预检并点名缺失/多余的键，取代后端笼统报错。
- 保存按钮禁用时显示原因提示（启用状态需先通过连接测试）。
- **采集节拍联动提示条**：编辑器基本信息字段组下方实时提示（改参数即重算，不阻断保存）——① 存档轮询周期慢于存档采样间隔（手改配置/API 写入的资产）时，按“实得 = 窗口/轮询、覆盖率 = 采样间隔/轮询”预估当前运行的真实覆盖率，并点明“保存时轮询周期将重置为采样间隔，恢复至 100%”的既有静默行为；② 窗口期望样本 < 3 时警告趋势（最小二乘）无法计算，建议窗口 ≥ 3 × 采样间隔；③ 正常配置显示保存后预估（opcua/modbus/simulator 为 100%，rest/mqtt 节奏未知只提示窗口算术）。

### 实机验证

- 真实 OPC UA 设备（局域网内临时测试源，地址不固化入库）扫描出温度/压力/流量/电机转速点位 50 个，含实时值与完整路径，NodeId 为规范格式。
- 手测验证：扫描 → 过滤/批量勾选/预填键 → 应用 → 指标折叠编辑 → 测试连接 → 保存全链路。

### 其他

- `pyproject.toml` 版本同步 0.8.1（此前仅改 `__init__.py` 导致 importlib 元数据滞后）。

---

## 0.8.1 — 2026-12-02（水位线排水与窗口装配：采样与刷新节奏不再互相吃掉覆盖率）

根因：缓冲型连接器（MQTT/OPC UA）的 `pull` 是破坏性排水；legacy 模式每 tick 请求完整分析窗口，当 `monitor_interval_s < window_s` 时相邻窗口重叠，重叠样本被前一次拉取消费，覆盖率恒定不足。窗口端点秒截断、模拟器窗口重锚、OPC UA 轮询漂移三个暗 bug 叠加放大了该现象。后端测试 319 项全绿。

### 水位线排水 + 窗口装配（`window_assembly` 配置，默认 `legacy` 不变）

- 新增 `oxpecker/core/window_assembly.py`：`compute_pull_bounds`（每 tick 只拉 `[last_pull_end, now)`，不重叠不遗漏）+ `WindowBuffer`（有界缓冲，水位线用观察到的最大样本时间戳推进，`assemble` 半开区间装配 + 同时间戳去重）。排水区间与分析窗口彻底解耦：拉多少与用多少不再耦合，任何 `sample_freq_s`/`monitor_interval_s`/`window_s` 组合下每样本恰被消费一次。
- `Supervisor._run_once_locked`：`window_assembly="watermark"` 时走水位线分支；pull 失败水位线不动，失败区间下 tick 自动重试（故障恢复无数据缺口）；`remove_source` 同步清缓冲。
- 配置加载校验枚举 `window_assembly: legacy | watermark`（fail-fast，与 read_gate/learn_gate 同惯例）。

### 三个叠加暗 bug 修复（`legacy` 模式同样受益）

- Scheduler 窗口端点改全精度 isoformat：原 `timespec="seconds"` 秒截断丢截断带内最后样本。
- Simulator 改 epoch 锚定格点网格 + ceil 格点计数：原按窗口起点重锚丢分数端点样本，floor 计数漏最新一格点。
- OPC UA `_consume` 改 deadline-anchored 轮询节奏：原读后 sleep 使有效周期 = poll_interval + 读取耗时，累计漂移每窗口恒漏 1 拍；重读（同 SourceTimestamp 下游去重）优于漏读。

### 实机验证

- 真实 OPC UA 设备（1 Hz，`window_s=60`、`monitor_interval_s=30`，即采样周期两倍于刷新周期的原事故组合）：`cov=0.983 partial` → **`cov=1.0 healthy`**，不再依赖人工把 window_s 对齐到调度周期。

---

## 0.8.0 — 2026-11-30（可信事实链：模型产物可验证、冲突知识可保守固化）

本版本将“模型解释”收紧为可审计的信任链：确定性证据、学习产物校验、报告数字回验和读取门禁共同工作。后端测试 304 项全绿。

### 学习可信链

- 新增 `oxpecker/core/numeric_evidence.py`：统一数字提取、绝对/相对容差、百分比与符号等价匹配，以及快照证据集/提示证据块生成。
- 新增 `oxpecker/learn/validator.py`：学习产物落盘前检查最短长度、`##` 结构、重复标题、尺寸膨胀、旧知识删除比例和不可追溯数字。
- `Learner` 接入证据注入、确定性低可信前缀、反馈消费游标和学习产物校验；校验失败不覆盖 `MEMORY.md`，并以 `validation_failed` 入审计账本。
- 磁盘快照回退按时间从旧到新排序，`snapshots[-1]` 始终表示最新窗口，修复冷启动门禁。
- 未带可解析时间戳的历史反馈始终重注入，避免静默丢失操作员纠偏。

### 保守知识冲突

- `MemoryService.write()` 接收机器证据值；冲突账本支持 `off | flag | conservative`。
- `conservative` 策略中，新 claim 只有数字能得到快照证据佐证时才可覆盖旧 claim，否则标记 `contested` 并排除检索。
- claim ledger 采用原子重写，检索同时过滤 `contested`、`superseded` 和过期/陈旧 claim。

### 报告与读取门禁

- 新增 `oxpecker/report/verify.py`：报告数字与快照证据集确定性回验。
- `report_number_check=stamp` 在归档结果中写入 `numbers_verified/conclusion_verified`；未通过结论不回流学习。
- `report_number_check=strict` 拒绝归档未通过数字回验的报告；`off` 保留旧行为。
- `read_gate=strict` 默认拒绝缺失、过期、offline、unknown、insufficient、planned_downtime 和低覆盖快照；`read_gate=off` 保留旧的新鲜度优先行为。

### 配置与兼容

- 新增学习证据深度、快照回退深度、验证阈值、报告回验和读门禁字段，枚举值加载时校验。
- `config.sample.json` 默认启用严格读门禁、保守冲突策略、学习产物校验和报告数字回验。

---

## 0.7.0 — 2026-11-26（回顾式评估环：让"越用越准"可度量）

学习闭环的最后一环补齐：每日自动评估"当前知识库能否让回答更准"，产出准确率时间序列。设计文档 `docs/specs/2026-11-26-retrospective-eval-loop-design.md`。后端测试 221 → **254**。

### 新模块 `oxpecker/eval/`

- **确定性采样器**（`eval/sampler.py`）：从每资产快照归档分层抽样（≥2 incident + ≥2 nominal），种子 = sha256(asset_id+日期)——同日重跑可复现；候选 <3 跳过资产不硬凑题目；空窗/损坏快照自动排除。
- **LLM 评审员**（`eval/reviewer.py`）：真值材料包全部确定性提取（快照确定性结论 + ±15min 同期告警 + 24h 内后续反馈）；评审员盲于知识库与答题模型身份（防串通）；verdict 四值（correct/partial/wrong/unknown），解析失败诚实记 unknown。
- **评估引擎**（`eval/engine.py`）：编排采样→答题（复用 QA context 路径，注入指定历史快照）→评审→`evals.jsonl` 台账落盘（tmp+os.replace 原子写，2000 行滚动保留）。unknown 剔除出准确率分母——诚实失败不虚增不虚减。

### 集成

- **配置**（默认关闭，显式开启）：`eval_cron`（空=禁用；建议 `"0 4 * * *"` 排在 learn 之后）、`eval_cases_per_asset`（默认 5）、`eval_reviewer_role`（默认 routine 全本地，零 API 成本）。
- **Supervisor**：`run_due_jobs` eval 分支与 deep_report/learn 同构（cron 匹配 + slot 去重 + 异常隔离落 runlog `kind="eval"`）。
- **CLI**：`oxpecker eval config.json [asset]` 手动跑一次评估 pass。
- **`/api/stats` 新增 `evaluation` 区块**：当前准确率、最近一次通过、7 天趋势（按 UTC 日聚合 `{date, n, correct, partial, wrong, accuracy}`）、分资产分数、verdict 计数。未启用返回 `{"enabled": false}`，启用无数据返回 null——不伪造分数。

### 重构

- `QAEngine` 提取 `ask_with_snapshot(asset, question, snapshot)` 共用方法：交互问答（最新快照）与评估环（抽中历史快照）走同一条 context 构建路径，行为不变（63 个既有 QA/流程测试守护）。
- `AssetStore` 新增 `read_alerts()`/`alerts_path()`：告警台账读取与 read_feedback 同模式（此前只有 server 层散落的读取实现）。

### 已知取舍

- 评审员同为 LLM（routine role），理论上评审也会错——缓解：评审 prompt 只对照确定性真值材料、输出受约束 JSON、非法值一律降为 unknown；未来可切换 online 强模型评审（`eval_reviewer_role` 已预留）。

---

## 0.6.0 — 2026-11-26（演进包：部署硬化 + 任务持久化 + 可观测性 + 导出）

P0→P2 演进计划落地（计划文档 `docs/specs/2026-11-26-oxpecker-0.6.0-evolution-plan.md`）。后端测试 194 → **221**，前端 4 → **12**。

### P0 — 部署与运行硬化

- **多架构镜像 CI**（`.github/workflows/edge-image.yml` 新增）：buildx + QEMU 构建 `linux/amd64,linux/arm64` 双平台镜像，v* tag push 推送 GHCR（workflow_dispatch 仅构建验证）。Dockerfile 加多架构说明注释——pip 依赖全部有 aarch64 轮子，运行层无 apt 包，无需 dpkg 分支。
- **任务令牌落盘**（`core/task_journal.py` 新增）：report/learn 任务令牌追加写入 `.tasks.jsonl`；服务重启时未终结任务补发诚实失败事件（"服务器在任务完成前重启，结果未知；请重新触发"）——此前重启后 HMI 的任务进度永远悬在"运行中"。
- **配置 PATCH 护栏**（`router_assets.py`）：阈值在线编辑写盘前自动备份（`config.json.bak-<时间戳>-<uuid>`，保留最近 5 份）；int 阈值写回保持 int 类型（此前 30 → 30.0，下游整型比较受扰）；noop 编辑不产生备份与审计行。

### P1 — 安全与文档

- **PIN 暴力尝试可观测**：`/api/version` 暴露 `pin_failed_attempts`（累计失败计数，不受滑动窗口过期影响）与 `pin_lockout_s`（当前剩余锁定秒数）——运维可从设置页确认是否正被爆破。
- **TrustedHost 门禁**（可选）：配置 `trusted_hosts` 后按 Host 头拒绝陌生主机（400）。starlette 会剥离端口，模式须为裸主机名（`"plant.local"` 而非 `"plant.local:8000"`）。空列表 = 不启用（默认，向后兼容）。
- **TLS/反代文档**（deploy/README.md 新增 §7）：Caddy 自动证书最小示例 + nginx 等价物，强调 SSE 两个必须项（`proxy_read_timeout 3600s`、`proxy_buffering off`）；文档化 `?token=` 查询参数进访问日志的取舍与日志剥离方法。

### P2 — 可观测性与导出

- **`/api/metrics` Prometheus 端点**：stdlib 文本暴露（快照数/审计行/provider 成败/gated/未确认告警/tick 心跳年龄/SSE 订阅数/PIN 失败计数），`text/plain; version=0.0.4`。挂 `/api` 前缀继承 PIN 门禁，抓取器需带 token 或在受控网段。零新依赖。
- **HTML 报告导出**：`GET /api/assets/{id}/reports/{date}.html`——stdlib 渲染器（markdown 子集 + `html.escape` 全量转义，无 markdown 库依赖）生成独立 HTML 文件（内联 CSS、含 DATA-SCOPE 溯源徽章与降级标记），下载端点随 Content-Disposition 附件下发；webui 报告页新增 `.html` 下载按钮。
- **知识账本 schema 统一**：claim/conflict 记录统一为单一拼写（`created_at/heading/text/source_window/status` / `created_at/old/new`），demo seed 直接写 v2，API 层经 `core/ledger_migrate.py` 归一化历史 v1 行（就地 tmp+replace 迁移）；前端删除双拼写兼容。
- **前端 fmt 助手抽取**：`src/utils/fmt.ts` 收纳 fmtBytes/fmtS/fmtPct/fmtTs/fmtIso（非有限值一律 '—'），Settings/AckDialog 改用共享实现；`MarkdownView` 改用实例级 `new Marked({gfm, breaks})`（模块级单例 + setOptions 的全局可变性隐患）；14 个文件补断点语义注释（项目统一 899.98/699.98/1099.98px 断点约定）。

---

## 0.5.2 — 2026-11-26（运行可靠性与 WebUI 可恢复性）

- 后台报告与学习任务加入超时，任务 SSE 明确区分失败与超时并透传可操作原因；同一资产的调度、手动采集、报告和学习串行执行。
- SSE 慢消费者达到队列上限时关闭连接，避免无界内存积压或静默丢弃告警/任务事件；重连后通过回放与 REST 重新同步。
- 单个资产的数据源初始化失败不会阻断其他资产启动；告警部分读取失败、设置页错误重试和相对时间刷新均显式呈现。
- WebUI 保持暗色原生控件，详情标签支持键盘导航；前端构建运行 TypeScript 检查，并加入关键运行时与告警范围回归测试。

## 0.5.1 — 2026-11-25（正确性回归修复 + 可交付性止血）

HMI 重写与 0.5.0 快速推进后的第一轮系统性审查修复批次一（P0 正确性 + 关键可靠性）。测试 178 → **183**。

### 正确性修复

- **cron 星期映射修复**：`core/cron.py` 的 DOW 映射从 `0 if d==7 else d-1` 改为 `(d-1)%7`——此前 cron `0`（周日）映射到 -1 永不匹配、`7`（周日）映射到周一。配置 `"0 6 * * 0"` 的周日报告此前永远不触发。补周日 0/7 双写法回归测试。
- **配置加载器尊重 retention 字段**：`max_snapshots`/`max_runlog_rows` 此前不在 loader 显式 kwargs 中,JSON 里配置的值被静默丢弃（数据类默认 2000/10000 恒生效,`/api/stats` 也把默认值当真实上限）。现在加载并做下限校验（<10 / <100 直接报错拒启）。
- **批量确认恢复严重度过滤**：告警页批量确认（按资产/全场）此前丢弃当前 severity 筛选（`AckDialog` 传 `subject=null`）——筛选"断连"后全场确认会把 warning/critical 一起确认掉（重写回归）。现在 `fSeverity` 透传给后端,批量范围与操作员所见一致。
- **Windows 凭据库测试**:chmod 0600 断言仅在 POSIX 下生效（Windows 上 mode 恒 0o666,chmod 是 no-op）。

### 可靠性修复

- **审计页跨资产竞态守卫**：`Audit.vue` load/loadMore 加请求序号守卫——慢的资产 A 响应此前会污染资产 B 的账本（0.4.3 防护在重写中丢失）。同类守卫补齐 `TabLive.vue`（历史快照回填覆盖更新的 SSE 点、报告/告警卡串资产）与 `AssetDetail.vue`（报告数徽章竞态）。
- **快照与 MEMORY.md 原子写**:`save_snapshot`/`write_memory_md` 改为 tmp + os.replace——此前崩溃留下截断 JSON,门禁把半截最新快照当缺数据,学习沉淀可能丢失（`truncate_jsonl` 已是原子写,统一模式）。
- **serve 模式派生告警**：无 HMI 部署（Docker compose 即此形态）此前零告警——`_cmd_serve` 循环现在通过轻量 `_ServeAlertSink` 走与 web 循环完全相同的 dedup/persist 规则,critical/offline 资产在 headless 部署也能产生 alerts.jsonl + 控制台告警行。
- **旧路由兼容重定向**：`/monitor`、`/reports`、`/knowledge`、`/feedback`、`/runlog`、`/assets`、`/asset-hub` 书签不再落到近空白 NotFound,重定向到最近替代页（资产详情/审计）。`webui/dist` 重建为重写后 UI。

---

## 0.5.0 — 2026-11-25（HMI 前端重写：深空天文台 UI）

`webui/` 整体重写（Vue 3 + Vite + reka-ui headless + TanStack Table + ECharts,移除 element-plus）：11 页收敛为 5 顶级页 + 资产详情 tab（实时/历史/报告/知识/设置）。青色=确定性事实、紫色=AI 解读的双色语义贯穿;QA 三态（回答/门禁拒绝/模型故障）+ 快照溯源行;报告/学习统一任务流（done/failed/timeout 三态复位）;阈值行内编辑即改即生效（PATCH 后引用替换,实时曲线色带重绘）;告警确认备注自动入学习反馈;审计页修复旧 bug C（按 kind 而非 outcome 筛选,"确认"可达）。PIN 使用界面内对话框，输入错误可重试、取消后可从连接状态恢复。导航始终显示全部六个入口，不再提供无业务权限含义的角色视图切换；QA 抽屉关闭后正确卸载，可再次打开。移动端告警列表改为卡片式布局并修正时间、时长显示；设备类型和主要页面标题统一为中文。后端配套修复：/report、/learn 与后台任务共享 token,SSE 任务流终态可达。demo 模式（`web config.demo.json`)离线跑通全部界面。

配置中心支持资产、指标及 REST、MQTT、OPC UA、Modbus TCP 数据源管理和实时连接测试；连接凭据由后端 Fernet 加密保存，不进入配置备份。MQTT/OPC UA 仅保留有界进程内样本缓存；当前不提供浏览器离线快照缓存、MQTT 离线补采或 Modbus RTU。

## 0.4.4 — 2026-11-23（P1 修复 + 事件循环健康 + 可观测性 + 部署形态 + 数据源加固）

一次"从功能完整到可交付"的迭代：修掉审查发现的 4 个 P1 / 4 个 P2,把 CPU/IO 移出事件循环,新增舰队级观测端点,补齐 Docker/systemd 部署形态,为真实数据源接入铺路。测试 137 → **156**。

### P1 修复（可信度/安全）

- **窗口裁剪真正生效**：`analyze()` 新增 `window_start/window_end` 参数,scheduler 与 demo seeder 传入真实拉取窗口——此前 `sanitize_samples` 的裁剪是死参数,设备时钟偏移产生的越界/未来时间戳样本仍虚增 coverage（未来 window_end 会被门禁判 stale 兜住,但统计被污染）。`sample_hygiene_dropped` 现在包含真正的越界行。
- **CSV 公式注入防护**：runlog CSV 导出对 `=`/`+`/`-`/`@` 开头的字段前置引号——ack/feedback 附注是操作员自由文本,`=cmd()` 进 Excel/WPS 会作为公式执行。
- **车队批量确认不再污染知识**：全场 ack 只为实际确认了告警的资产写"告警处理"反馈——此前 note 非空时每个资产无条件记录,无关设备的学习上下文被注入不相干的处置文本。runlog 也按资产区分 n。
- **告警账本并发保护**：per-asset `asyncio.Lock` 串行化 ack 与 ingest 的读改写——此前批量确认与新告警落盘交错时可能互相覆盖（刚触发的告警丢失/确认被回滚）。`publish_alert` 走 `ingest_alert_async`。

### P2 修复

- **低侧 critical 合法化**：阈值校验从"crit_min 必须 ≥ warn_max"改为"仅拒绝 warn/crit 带真正重叠"——压力塌陷等低侧跳车（crit 带整体低于 warn 带）此前被错误拒绝。
- **ask 返回快照溯源**：`LLMResult.snapshot_meta` 携带答案所依据快照的 `window_end/trust/status/overall_level`,ask 响应透传 `snapshot` 字段;QA 页徽章显示真实依据（含"基于 X 分钟前"）,不再用提问时刻的 live trust 近似。
- **allow_stale 暴露**：QA 页新增"允许使用旧数据"开关（默认严格拒绝不变）——后端一直支持操作员显式覆盖门禁,前端此前从未暴露。
- 清理：`_band_exceedance` 返回注解 3→4 元组、runtime.ts 重同步死条件、docstring 笔误。

### 事件循环健康

- **analyze（numpy 统计）与快照/retention 文件 IO 移入 `asyncio.to_thread`**——多资产/大窗口时调度循环不再阻塞 SSE 心跳与 API 处理器;`_archive_empty`/`_save_and_prune_async` 同步转 async。

### 可观测性（新端点 `/api/stats`）

- **模型成效**：调用数/成功数/成功率/平均与最大耗时——从审计 runlog 推导（qa/deep_report/learn/monitor）,**门禁拒绝不计入成功率**（gated 意味着模型未被调用）;单独计数 gated_refusals。
- **告警响应**：MTTA（确认时长均值,acked_at-ts）全场与分资产、未确认数。
- **存储**：每资产快照数/上限、审计行数/上限、目录字节数;工作区总占用与磁盘剩余。
- Settings 页新增"运行观测"卡片（成功格式化率、MTTA 分钟/秒自适应、GB/MB 自适应）。全部只读,无新持久化状态。

### 部署形态（新增 `deploy/`）

- **多阶段 Dockerfile**：Node 编译 webui → slim Python 3.11 运行时（运行层无 Node）,HEALTHCHECK 打真实 `/api/health`,静态 HMI 由 FastAPI 托管。
- **docker-compose**：workspace 卷挂载（`./data` ↔ `/data`）、1GB 内存上限、日志轮转。
- **systemd unit**：`ProtectSystem=strict` + `ReadWritePaths` 白名单,适配无 Docker 的老工控机。
- **`OXPECKER_WORKSPACE` 环境变量**：CLI 与 web 两个入口统一支持,容器部署不改配置即可把工作区指到挂载卷。
- **部署指南**（deploy/README.md）：两种形态对照、升级/回滚、上线前 5 分钟验证清单。
- pyproject 显式声明 `loguru`/`aiohttp`（此前靠 nanobot 传递带入,镜像安装会碎）;版本 0.4.3 → 0.4.4。

### 数据源加固

- **REST ingest 契约收紧**：非数组 payload（错误页/envelope）抛 `ValueError` 拒绝——此前 `list(dict)` 会把字典键当样本。
- **工厂诚实失败**：mqtt/opcua/modbus 骨架构造的 ABC `TypeError` 归一化为 `NotImplementedError`;未知 kind 的 `AttributeError` 归一化为 `ValueError`。
- **未接线源落审计**：Supervisor 启动时对"配置了但未接线"的源写 runlog（`source_unwired`）——"资产配了却从没采集"从只出现在日志变为审计可查。

### 新测试（+19）

- `test_stats.py`（4）：provider 成功率/耗时（gated 排除）、MTTA、存储与上限、冷工作区骨架。
- `test_ingest.py`（7）：REST 窗口参数/HTTP 错误/非数组拒绝/凭证头过滤/会话幂等;工厂三种未接线 kind 与未知 kind。
- `test_e2e_flow.py`（4,全流程）：① 采集→分析（真引擎 spike 超 crit 带）→告警→ack 附注→反馈台账→审计→dedup;② QA 门禁拒绝（模型未调用）→溯源回答→allow_stale 仅剩旧数据时生效;③ 阈值 PATCH 同一分析立即生效（verdict 翻转）+审计;④ 断连 4 窗→OFFLINE→data-fault 告警→确认→/api/stats MTTA 落数。

---

## 0.4.3 — 2026-11-21（UX 工作流闭环：告警处理链 + 审计补全 + 设备中心 + 阈值在线编辑）

围绕"操作员工作流"的一次系统性升级。0.4.2 修完事实层可信性后,这一版把**告警→处理→知识**的闭环真正接通,并把审计契约补全到每个状态变更动作。

### 告警工作流闭环（核心价值）

- **确认附注**：`POST /alerts/{ts}/ack` 接受 `note`（≤2000 字符）——"怎么处理的"持久化在告警记录上,**并自动进入 feedback 账本**,下一次学习会把处置措施沉淀为运维知识。告警→动作→知识这条链此前是完全断开的。
- **批量确认**：`POST /assets/{id}/alerts/ack-all`（可按 subject 过滤）与 `POST /api/alerts/ack-all`（全场）。全场断网恢复后面对 20+ 条告警不再需要逐条点击。
- **前端告警中心**：确认对话框带附注输入、批量确认本页/全场按钮、筛选条件（资产/严重度/已确认）持久化到 localStorage——值班交接不再需要每人重新设置。

### 审计契约补全

- **每个状态变更动作落 runlog**：ack（含附注摘要）、feedback、qa（成功与门禁拒绝）、手动 run-now、阈值编辑全部入账；runlog 条目新增 `actor`（hmi/scheduler/cron）、`elapsed_s`（动作耗时）、`window_end`（关联分析窗口）字段——"谁在何时对哪个窗口做了什么"从此可回答。
- **runlog 分页**：`GET /runlog?limit=N&before=offset` 游标分页（offset 游标——同秒时间戳会让 timestamp 游标丢行）；`limit` 收敛到 [1,1000]。
- **runlog CSV 导出**：`GET /assets/{id}/runlog.csv` 供外部审计对账。
- **health 真实化**：`/api/health` 现在报告调度器心跳（`last_tick_age_s`/`running`）与 gateway 类型；调度器停摆时返回 `status=degraded` 而非永远的 "ok"——watchdog 终于能探测到僵死的调度循环。

### 设备中心（信息架构升级）

- **新路由 `/asset/:id`**：任务导向的聚合页——状态判读条（状态/信任/级别/覆盖率/相对时间）+ 实时指标与趋势 + 该设备活跃告警 + 最近报告摘要 + 已学习知识章节导航 + 设备档案。回答操作员"这台设备现在怎么样、我该做什么"一屏完成;Dashboard 卡片点击直达。
- **后台化动作**：`POST /report`、`POST /learn` 立即返回任务 token（BackgroundTasks 执行）,深度报告几分钟的模型调用不再阻塞 HTTP（此前浏览器 30-60s 超时重试→双重执行）;前端经 `/stream/task/{token}` 接收完成/失败事件。

### 阈值在线编辑

- **`PATCH /api/assets/{id}/metrics/{key}/thresholds`**：现场调阈值不再需要 SSH 改 JSON 重启。校验（有限值、warn 带 ≤ crit 带、crit 下限 ≥ warn 上限）、原子写回配置文件（tmp + os.replace）、内存即时生效、runlog 审计（from→to）。Assets 页每指标 ⚙ 按钮弹出编辑对话框。

### 知识闭环补全

- **冲突知识进 prompt**：`build_conflict_block` 此前是死代码——账本记录了矛盾知识但 QA/报告 prompt 从未看到。现在 QA 与报告上下文都携带"已知被取代的知识",模型可以加 caveat 而非复述已被推翻的结论。

### 前端交互正确性

- **设备切换竞态守卫**：Reports/Knowledge/Feedback/Runlog/Assets 五个视图加请求序号守卫——快速 A→B 切换不再显示 A 的数据。
- **错误态≠空态**：报告/知识/审计/反馈加载失败显示错误+重试,不再伪装成"暂无数据"诱导重新生成。
- **后台标签页唤醒重同步**：visibilitychange 后检测 60s 无事件即重拉 overview+alerts——工业平板息屏数小时回来不再是"绿点+旧数据"。
- **图表时间轴本地化**：MetricChart 轴标签从 UTC 字符串切片改为本地时区"MM-DD HH:mm"（同日只显 HH:mm）,tooltip 显示完整本地时间——UTC+8 现场此前看到的时间差 8 小时。
- **levelMeta 补 offline/stale**：断连/过时告警不再显示绿色。
- **Settings 服务状态卡**：调度器运行状态/上次 tick 心跳/网关类型。
- **新组件依赖**：api 客户端补 `patch` 方法;Alerts/Runlog/AssetHub 新 UI。

### 工程与测试

- **MockGateway 故障注入**：`failure_spec`（assets/modes/every/error）确定性注入 provider 失败——demo 可以演练生产错误路径（此前 mock 永远成功,provider_failed 前端渲染从未被端到端走过）。
- 测试 122 → **137**（新增 `test_ux_workflow.py` 15 项:ack 附注→feedback 联动、批量确认、分页/CSV、QA/feedback 审计、health 降级语义、feedback 长度限制、report/learn 立即返回 token、阈值编辑校验/持久化/审计、mock 故障注入确定性）。
- demo 冒烟 12 项全过（health 心跳、反馈审计、分页、CSV、后台 report 1.25s 返回 token、阈值 PATCH 持久化+拒绝非法带、ack 附注→feedback→runlog 全链路、/asset/pump1 深链接）。

---

## 0.4.2 — 2026-11-21（P0 可信性修复：样本卫生 + 真实时间轴 slope + fail-closed 门禁 + 前端实时真值）

三层审计确认的 8 个 P0 缺陷全部修复——后端事实层不再"说谎",前端不再"冻结"。

### 后端 — 事实层可信性

- **样本卫生管道**（`sanitize_samples`）：所有样本先按真实时间排序 → 按 timestamp 去重 → 裁剪窗口外行,再做统计。60 行重复数据不再显示 coverage=1.0/trust=full/healthy;卫生丢弃数写入 `state_reason` 可审计。
- **slope 真实时间轴**：从"样本序号当秒"改为真实经过时间（单位:每小时）;每个指标的 NaN 过滤与时间轴同步过滤（丢一个 NaN 不再把后续样本时间轴前移）。50→55→60°C @0/30/60s 现在得到 ~600°C/h（正确）,修复前 ~20（错误）。
- **门禁 fail-closed**：未来时间戳快照年龄=inf 判 stale（此前截 0 永远"新鲜"）;未知/缺失/拼错的 status → UNKNOWN（此前三处 fail-open 成 HEALTHY）。

### 前端 — 显示真值

- **fleetKpi 计数语义**：warn/critical 按 overall_level（告警级别）计数——此前按 state 计数永远是 0;degraded 含 insufficient。
- **Dashboard 实时化**：SSE 快照更新 latest_values、追加 sparkline 点、告警角标随 ack 增减——此前全部冻结在页面加载值。
- **响应式时钟**：store 维护秒级 nowSec,"42 秒前"每秒真实前进;未来时间戳显示"刚刚"。
- **QA trust 回答时快照**：徽章渲染历史答案自己的 trust——切换设备/数据改善不再改写历史。
- **Monitor 图表顺序**：SSE 事件按 window_end 排序合并（unshift 曾让曲线新→旧倒退）;acked_at 统一 epoch 秒;SSE 重连 500ms 后自动重拉 overview+alerts。

### 测试

111 → 122（`test_p0_trust.py` 11 项回归）;修复 test_p1_fixes 硬编码 2026-11-19 的腐化 fixture。

---

## 0.4.1 — 2026-11-19（系统性加固：可信度契约修复 + 稳定性 + 安全 + cron 调度）

对全部四个层面（分析引擎 / 调度 / HMI 服务端 / 前端）做了一次系统性代码审查，修复了审查确认的真实缺陷，并接入仓库 CI。全部 52 项测试通过。

### 可信度契约（fact 层正确性）

- **NaN/Inf 防护**：分析引擎此前只过滤 `None`，NaN 会污染全部统计并使快照序列化为非法 JSON（HMI 多个接口 500）。现在非数值/NaN/Inf 样本在进入统计前被丢弃，全 NaN 窗口判 UNKNOWN 而非"nominal"。
- **分析异常不再逃逸**：`analyze()` 崩溃此前会被 web 循环的裸 `except` 吞掉——资产静默消失（无快照、无审计、永不判 OFFLINE）。pull 失败 / 空窗口 / 分析失败三条路径统一归档空快照 + runlog 审计 + 推进状态机。
- **时区统一 UTC aware**：空快照此前用 naive 本地时间被读门禁当作 UTC 判定"永远新鲜"，绕过"无数据即拒绝"契约；runlog/报告/记忆/告警时间戳全部统一为 aware UTC；修复 aware/naive 混减导致的 `TypeError` 崩溃。
- **报告结论链接通**：归档时把报告的 Executive Summary 提取为 `conclusion` 写入 snapshot.json，学习闭环的"上次报告结论"输入不再恒为空；对历史归档自动回退到从 report.md 提取。

### 稳定性（长期运行）

- **SSE/事件总线泄漏**：断开的浏览器此前永远留在订阅列表（幽灵订阅者，每次 publish 都往无人读的队列推数据）；`EventBus` 的内部队列只进不出。两者都已修复。
- **数据 retention**：新增 `max_snapshots` / `max_runlog_rows` 配置（快照 2000、账本 10000 行，0=不限制），归档时自动剪枝——长期运行的边缘部署不再填满磁盘。
- **异常设备告警链路**：持续 pull 失败的设备（判 OFFLINE 后）的空快照此前被 web 调度循环跳过、从不派生告警；现在正常广播并触发 offline 告警。
- **空报告不再归档**：provider 全挂时不再把 `"(empty)"` 写入报告归档（假造一个"成功日"），改记 runlog `provider_failed`。
- **错误码分类**：`ask`/`report`/`learn` 的失败区分 `no_fresh_snapshot`（数据问题）与 `provider_failed`（模型故障），前端分别渲染"门禁拒绝"与"模型服务不可用"，操作员不再被误导。
- **cron 调度实现**：`deep_report_cron` / `learn_cron` 此前是虚设（从不生效）。新增 stdlib 轻量 cron 匹配器，CLI serve 与 web 循环按配置真实触发深度报告与学习，每分钟槽最多一次。
- **同秒快照覆盖**：手动"立即采集"与调度 tick 同秒写盘时不再互相覆盖（文件名追加微秒消歧）。
- **学习结论输入**、**Monitor 图表顺序**：`/snapshots` 端点统一旧→新返回，监控曲线不再时间倒序+右端回跳。

### 安全

- **PIN 暴破防护**：`/api/auth/pin` 增加滑动窗口限速（5 次失败锁定 5 分钟，锁定期间正确 PIN 也返回 429）。
- **token 重启失效**：HMAC 密钥持久化到 workspace（0600），重启后已发 token 仍然有效；前端增加兜底——任何 401 自动清除失效 token 并重入 PIN 流程，操作员不再被锁死在 401 循环里。
- **query token 收紧**：`?token=` 只对 GET/HEAD 生效（URL 中的 token 会进日志/历史，不得重放写操作）。
- **demo 写防护**：demo 模式（无 PIN）拦截携带外部 Origin 的写请求（403），阻断跨站页面驱动演示系统。

### 修复的配置与降级语义

- **`--demo` 强制生效**：此前 `create_app` 先构建服务图（已选定真实 Gateway）后才设置 `config.demo`——强制演示模式实际仍用真模型。现在在构建前生效。
- **CLI workspace 解析**：相对路径此前按进程 CWD 解析（与 server 行为不一致，0.3.0 的 CHANGELOG 宣称只对 server 成立）。CLI 现在与 server 同规则按配置文件目录解析。
- **`model_preset` 降级链**：显式指定 preset 此后会替换候选链（失败即全挂）；现在改为前置，失败后继续走角色默认降级链。
- **`config.sample.json`**：移除硬编码 Windows 路径与过期停机窗口、误导性的死配置 `api_base`。
- **demo 同日重启**：tower1 的计划停机窗口现在每次启动重新注入，不再漂移成"断连"告警。

### 前端

- 连接状态聚合：两个 SSE 流不再互相覆盖 `conn`（状态抖动）。
- 后端不可达时显示"无法连接服务器 + 重试"页面，不再永久骨架屏。
- 任务流：被拒绝/失败的动作正确上报 `phase=failed`，不再显示为完成。

### 工程

- **oxpecker 接入仓库 CI**：`ci_scope.py` 新增 `edge_required` 域，`ci.yml` 新增 edge job（editable 安装根包 + oxpecker 及其测试依赖后跑 `pytest oxpecker/tests`），纳入 required 门禁。
- **测试 52 → 111**：新增四批回归测试（`test_p0_fixes` / `test_p1_fixes` / `test_p2_fixes` / `test_gateway`），覆盖每个修复；gateway 降级核心首次有测试。
- **死代码清理**：删除 `analytics/windows.py`、`asdict_like`、`KIND_SCHEDULE`。

---

## 0.4.0 — 2026-11-19（HMI 重构升级 + 后端 Demo 模式）

在 0.3.0 的 HMI 基础上做 **UI 全面重设计 + 后端确定性 Demo 模式 + 一批真实 bug 修复**。一条命令即可启动完整的本地演示系统，无需任何 LLM/模型基础设施。

### 后端 Bug 修复（0.3.0 引入或遗留）

| # | 文件 | 问题 | 修复 |
|---|---|---|---|
| 1 | `server/alerts.py` | `KIND_ALERT` 未导入 → NameError 被吞 → **告警 SSE 从未广播** | 补导入；SSE 告警实测送达 |
| 2 | `server/app.py` | `check_auth` 定义了但从未注册 → **PIN 模式完全不生效** | 注册为 HTTP 中间件；`?token=` query 兜底（EventSource 无法带头） |
| 3 | `server/security.py` | `token_for` 签 `"<exp>.<sig>"` 但 `verify_token` 校验剥离点号后的 body → **签名永不匹配，token 一发即失效** | 统一为校验 `"<exp>."` 的精确字节 |
| 4 | `server/app.py` | `PinIn` 类定义在 `create_app` 内部，`from __future__ import annotations` 下 FastAPI 无法解析 → PIN 交换恒 422 | 移到模块级 |
| 5 | `server/app.py` | `/dist/monitor/pump1` 等深链接刷新 404 | 404 handler 把无扩展名的 `/dist/*` 重写到 SPA shell |
| 6 | `ingest/simulator.py` | 内部时钟只在首次 pull 锚定 → 时钟漂移（未来时间戳/陈旧快照） | 每次 pull 以请求窗口锚定 |
| 7 | `server/router_actions.py` | `/stream/task/{token}` 不过滤 token；动作无唯一 token | uuid token + `predicate` 过滤；响应返回 token |
| 8 | `server/router_assets.py` | 快照摘要行无 metrics → Monitor 无法画历史曲线 | `?include_metrics=1` 参数 |
| 9 | `config/model.py` | `MetricSpec.to_dict` 笔误 `asdict-like(self)` | `asdict(self)` |

### 后端 Demo 模式（本地测试，零模型依赖）

| 模块 | 内容 |
|---|---|
| `config.demo.json`（新） | 5 台设备覆盖全部状态：motor1=healthy / pump1=warn / chiller1=warn（spike）/ tower1=planned_downtime / feeder1=stale |
| `llm/mock.py`（新） | `MockGateway`：确定性、无 LLM 的 gateway —— 报告/QA/学习内容为快照事实的纯函数；含人工延迟让 UI 加载态可见 |
| `server/demo.py`（新） | `seed_demo_workspace`：启动时播种 24 份快照/资产、4 天归档报告、3 条告警（1 条已确认）、runlog/反馈/MEMORY.md/claims+conflicts；按日幂等 |
| `ingest/simulator.py` | 新 regime `offline`（返回空）/`fault`（抛传输异常）；新 `seed` 参数 |
| `config/model.py` + loader | `demo: bool` 字段 |
| `cli.py` | `web --demo` 强制演示模式 |
| `/api/version` + `/api/config` | 返回 `demo`/`version`/`pin_enabled`/`assets`，UI 显示 DEMO 徽章 |

### API 增强（向后兼容）

- `GET /api/overview?history=8` — 每卡附带首指标 sparkline 系列（一次请求免 N+1）
- `GET /api/assets/{id}/snapshots?include_metrics=1` — 行内嵌 metrics 数组
- `GET /api/assets/{id}` — 附 `source_kind`
- `POST /api/assets/{id}/run-now|report|learn` — 响应含 `token`（订阅 `/stream/task/{token}`）

### 前端重设计（10 页全部重做）

- **设计系统**：`style.css` 全面 token 化（渐变/玻璃拟态面板/阴影/圆角/间距/字阶/统一滚动条）；`theme/echarts.ts` 注册 `ea-dark` 图表主题；`levelMeta` 作为级别色单一来源；`relativeTime/fmtNum/formatTs` 收纳重复工具
- **App 壳**：可折叠侧栏（图标导航 + localStorage 记忆）、<900px 抽屉、顶栏 DEMO 徽章 + **SSE 连接状态指示**（实时连接/重连中）、新告警 ElNotification 弹出
- **Dashboard**：KPI 条（设备数/正常/警告/严重/数据劣化/未确认告警/平均覆盖）+ 卡片墙每卡 sparkline + 带单位指标值 + 级别 chip + 相对时间
- **Monitor**：修复未定义 `metricKeys`（历史无数据时图表根本不渲染的 bug）；`include_metrics=1` 拉历史曲线；阈值 markArea 色带；新鲜度进度条；「立即采集」按钮
- **Alerts**：设备/级别过滤 + 计数 chip + 逐行确认 loading + 已确认历史（含 acked_at）
- **Reports**：左侧归档时间线 + MarkdownView（marked+DOMPurify 替换损坏的手写渲染器）+ 认证下载（window.open 丢 token 修复）+ 生成 busy 态
- **Qa**：每资产独立线程、真实 trust 徽章、门禁拒绝/网络错误分类卡片、建议问题、Shift+Enter 换行、markdown 答案
- **Knowledge**：章节导航 + claims/conflicts 状态卡 + 空态「运行学习」CTA
- **Feedback**：快捷类别 chips + 内容校验 + 时间格式化
- **Assets**：左列表右详情 + MetricBand 阈值色带现值标记 + source_kind + ASSET.md 展示
- **Runlog**：缺口日检测（无审计记录的日历日高亮）+ 结果过滤 + 成功率
- **Settings**:服务状态卡（版本/DEMO/健康检查）+ provider 空态提示 + 错误重试态
- **构建**：新增 `npm run typecheck`（vue-tsc 0 错误）；新增依赖 marked/dompurify/@element-plus/icons-vue（全部本地打包，离线约束不破）

### 已验证

- `62 passed`（46 原有 + 10 修复测试 + 6 demo 测试）离线全绿。
- `python -m oxpecker.cli web config.demo.json` 一条命令完整演示；10 项 curl 清单全过（版本/五资产状态/sparkline/metrics/4 天报告/DATA-SCOPE/mock 问答/门禁拒绝/深链接/根路径）；SSE 告警在首个调度 tick 实测推送。
- `npm run typecheck` + `npm run build` 全绿。

---

## 0.3.0 — 2026-11-18（现场人机交互界面 HMI）

在 CLI 之上叠加一套 **B/S 现场人机界面**，让运维/巡检/工程师无需敲命令即可掌握设备状态并追溯审计。**不改动 nanobot 内核**，全部新增在 `oxpecker/` 内。

### 新增内容

| 模块 | 内容 | 说明 |
|---|---|---|
| `server/app.py` | `create_app()` + lifespan | FastAPI 应用：组装服务、后台启动 Supervisor 调度 task、托管 Vue SPA |
| `server/deps.py` | `AppState`/`build_state` | 组合 CL/`Supervisor` 同款服务图；workspace 相对路径按配置文件目录解析（修复 CLI 的 CWD 隐患）|
| `server/router_*.py` | REST 读侧 API | assets/snapshots/reports/knowledge/feedback/runlog/overview/config/health/version |
| `server/router_actions.py` | 写侧动作 + SSE | run-now/report/learn/ask；/stream/telemetry /alerts /task |
| `server/alerts.py` | 告警派生/去重/确认 | 真实告警级(warn/critical) OR 数据故障(offline/stale) 才告警；计划停机/数据覆盖判定豁免；未确认前去重 |
| `server/security.py` | 可选共享 PIN | `hmi_pin` 非 none 时启用，HMAC 短期 token，无用户表（LAN 内部边界）|
| `server/schemas.py` | 统一响应信封 | `{ok, data, error}`；门禁拒绝仍 200 返回，前端渲染为确定性拒绝而非异常 |
| `core/bus.py` | 进程内事件总线 | async pub/sub + replay，供 SSE 流分发新快照/告警 |
| `core/asset_store.py` | 补 list_reports/read_report/read_persisted_snapshot | API 层直达归档报告/快照 |
| `webui/` | Vue3 + Vite + Element Plus + ECharts 前端 | 10 页面 + 深色工业风主题 + 状态/可信色分离 + 角色折叠 |
| `cli.py` | `web` 子命令 | 一条命令启动 HMI（`oxpecker web <config>`）|
| `config/model.py` + loader | `hmi_pin/hmi_host/hmi_port` | HMI 访问控制与绑定配置（缺省=开放，向后兼容）|
| `config.sample.json` | 补 hmi 字段 | |

### 界面与可信度契约（关键设计）

- **状态色与可信色分离**：状态（healthy/warn/critical/insufficient/unknown/offline/stale/计划停机）与信任度（full/partial/low/none）独立徽章并排，同时可见。
- **无新鲜快照即确定性拒绝**：ask/monitor/report 走门禁；界面明确显示"无新鲜快照，已拒绝回答"，不驱动模型猜。
- **报告含机器生成 DATA-SCOPE 徽章**：top 固定，模型不得改写。
- **告警去重/去抖**：真实状态变化才报，计划停机豁免，未确认前不重复刷屏，可确认。
- **审计可追溯**：Runlog 逐日展示结果，缺失/失败日标出。
- **深色工业风 + 触控友好 + 弱网离线**看最近快照。

### 依赖变更（`webui/pyproject`）
- `oxpecker/pyproject.toml`：新增 `fastapi`、`uvicorn[standard]`、`sse-starlette`。
- `webui/package.json`：vue/vue-router/pinia/element-plus/echarts + vite/vue-tsc 工具链。

### 已验证
- `46 passed`（原 26 + 新增 server/bus/alerts 20 个离线确定性测试）。
- 端到端：`create_app` 起 uvicorn 后 `/api/health` 200、SPA 在 `/` 与 `/dist` 托管、主 JS bundle 可载、`run-now` 产出 healthy 快照、SSE telemetry/alerts 推送实时数据、告警派生/持久化/确认闭环通过。

---

## 0.2.0 — 2026-11-17（确定性可信度加固 + 记忆升级）

针对工业可解释性对 0.1.0 的事实脊椎（AnalyticsSnapshot）做的**确定性可信度加固**。不动 nanobot 内核，全部为 oxpecker 内新增/增强。

### 核心问题（本轮修复）

工业现场的数据**不可信时，系统必须说"不可信"，而不是趁数据稀疏时最有信心地报"正常"**。上一版对空/稀疏/断连/过期数据存在假阳性风险，本版把"数据是否可信"从 LLM 的自制力移到**确定性层**强制判定。

### 新增内容

| 模块 | 内容 | 说明 |
|---|---|---|
| `config/model.py` | `AssetState` / `TrustLevel` 枚举、`AlertLevel` 增 `INSUFFICIENT`/`UNKNOWN`、`MetaData`/`RunLogEntry` dataclass | 数据状态、信任等级、可信度徽章、审计账本的数据契约 |
| `analytics/engine.py` | `MetricSpec.min_samples` 数据量下限；覆盖率/实际跨度计算；空度量改判 `UNKNOWN`；`overall` 聚合识别稀疏/全空；`empty_snapshot` | **N1/N2/N3**：数据不足不再报"正常" |
| `analytics/gates.py`（新） | 数据新鲜度门禁、计划停机判定、连续空窗→`offline` 状态机、`trust_from_state` | **N4/P1**：断连/停机可确定性感知 |
| `core/runlog.py` + `AssetStore.runlog_path` | append-only `runlog.jsonl` 审计账本 | **P2/N5**：缺数据/异常日可追溯 |
| `report/badge.py`（新） | 机器生成的可信度徽章 front-matter | **P3**：数据范围由确定性层证明，模型不得改写 |
| `learn/learner.py` | learn 输入可信度闸门（off/soft/strict） | **N7**：坏数据不写回 MEMORY.md |
| `core/scheduler.py` | `run_once` 空窗归档 offline 快照；`Supervisor.start` 零快照告警；`default_regime` 注入 | **N4/P4/N9**：空窗不再静默、regime 不再硬编码 |
| `core/memory_service.py`（新） | 包装 nanobot MemoryStore 的版本化读写、轻量关键词索引、claim 冲突/陈旧账本 | **N6/N8**：按相关性检索，坏知识可标记 |
| `qa/engine.py` | `ask` 快照门禁，无有效快照拒绝驱动模型 | **P1**：无数据不猜 |
| `tests/*` | 新增 19 个确定性离线测试 | 覆盖所有可信度判定 |

### 关键行为变化（0.1.0 → 0.2.0）

- **空/稀疏窗口**：`n=0→UNKNOWN`、`n<min_samples→INSUFFICIENT`，快照带 `status/trust/coverage`，报告报"数据不足"而非"正常"。
- **断电/断连**：连续 3 个空窗口→`offline`，可区分计划停机（`downtime_windows`）。
- **消费侧门禁**：`ask/monitor/report` 无新鲜快照（过 `data_freshness_s`）→ 确定性拒绝，不调模型。
- **审计**：每次 run/报告/学习都写 `runlog.jsonl`，缺失日可对账。
- **记忆**：默认仍走"最近优先"检索（`memory_index=off`）；开启 `keywords` 后按相关性检索，冲突/陈旧知识被标记。
- **N9**：调度层改用 `config.analysis_regime` 注入，不再写死 `degrade`。

### 向后兼容

所有新配置项缺省值与旧行为一致（`min_samples=0`、`data_freshness_s=3600`、`memory_index=off` 等），旧 `config.sample.json` 与现有 7 个测试均可直接运行。新增字段均进 `to_dict()` 且有空值兜底。

### 已验证

- `26 passed`（原 7 个确定性测试 + 新增 19 个）离线全绿。
- `oxpecker run`：快照带 `status=healthy/trust=full/coverage=1.0/regime=clean`；报告含机器生成 DATA-SCOPE front-matter。

---

## 0.1.0 — 2026-11-17（初始端到端闭环）

针对已评定的方案实现的首个可运行版本。**不改动 nanobot 内核**，全部为新增代码。

### 新增内容

| 模块 | 内容 | 说明 |
|---|---|---|
| `oxpecker/DESIGN.md` | 方案/架构设计文档 | 记录"确定性分析+LLM解读"、"双模型自动降级"、"上下文注入"、"历史学习闭环"四大设计决策 |
| `oxpecker/config/model.py` | 领域模型 | `AssetSpec`、`MetricSpec`（单位/正常/告警/严重区间+连续N采样）、`SourceSpec`、`ProviderSpec`(online/offline/routine)、`AdviserConfig` |
| `oxpecker/config/loader.py` | 配置加载 | JSON→Dataclass 校验；`ASSET.md` 自动生成 |
| `oxpecker/core/asset_store.py` | 资产注册表 | 每台设备的 `ASSET.md / MEMORY.md / snapshots/ / reports/` 目录管理 + 反馈记录 |
| `oxpecker/core/scheduler.py` | Supervisor 调度 | 周期采集→分析→归档；顶深报告；学习任务 |
| `oxpecker/analytics/*` | 确定性分析引擎 | 统计/分位数/持久化超限/线性趋势/变点检测→`AnalyticsSnapshot`(JSON 事实) |
| `oxpecker/ingest/*` | 数据源适配 | `SimulatorSource`(漂移+故障注入, MVP) + `RestSource` + MQTT/OPC-UA/Modbus 骨架 |
| `oxpecker/llm/gateway.py` | nanobot SDK 网关 | 多 Provider 路由+自动降级+超时+防御性 JSON 解析 |
| `oxpecker/llm/context.py` | 上下文注入 | 资产档案+快照+检索知识+上期摘要, 用 `RuntimeContextBlock` 框定为元数据 |
| `oxpecker/report/generator.py` | 报告生成/归档 | Markdown 专业报告 + `snapshot.json` 结构化归档, 审计头部 |
| `oxpecker/learn/*` | 历史学习闭环 | 消费快照+反馈→固化到各设备 MEMORY.md |
| `oxpecker/qa/engine.py` | 人工问答 | 检索快照+知识回答"当前设备状态" |
| `oxpecker/cli.py` | 命令行入口 | `setup/run/monitor/report/learn/ask/feedback/serve` |
| `oxpecker/tests/test_pipeline.py` | 测试 | 7 个离线确定性测试 |
| `config.sample.json` / `nanobot.runtime.json` | 示例配置 | 模拟源 pump1 + online/offline 模型预设 |

### 更新/修复摘要

- **依赖**：安装 nanobot 声明的运行时依赖（`loguru`、`json-repair` 等，来自 `pyproject.toml` 清单）。
- **bug 修复**：`scheduler.start()` 中 SourceSpec 误用为 `.spec` 的 bug 已修复；`analytics` 去掉对 `pandas` 的依赖改用 stdlib 解析时间戳；超限检测修复非数组分支。
- **绝对工作区路径**：`config.sample.json` 的 workspace 改为绝对路径，避免进程 CWD 不同导致数据分流。

### 已验证行为

- `run`：拉取模拟数据→确定性分析→快照归档（`overall_level=warn` 等正确判定）。
- `report`：真实 nanobot SDK 网关成功启动并绑定本地 Ollama preset；模型未启动时**优雅降级**，以结构化 JSON 报错并仍归档审计 `report.md`（含 provider/degraded 头）。
- `serve`：常驻调度循环连续运行，自动完成分析+报告尝试。
- 测试：`7 passed`。

### 下一步（待投入模型后）

- 配置可用模型后，`report` 输出真实专业分析报告；`learn` 固化领域知识。
- 接入真实数据源（MQTT/OPC-UA/Modbus）实现 `DataSource.pull()`。
- 报告渲染升级（HTML/PDF）。