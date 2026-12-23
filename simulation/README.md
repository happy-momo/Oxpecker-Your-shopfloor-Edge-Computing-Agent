# 冲压线仿真数据源 / Press-line simulator

汽车覆盖件冲压线仿真服务器——Oxpecker 的仿真数据源，提供 **4 种协议接口**：
**OPC UA / Modbus TCP / MQTT / REST**，全部复用同一个确定性物理模型
（`PressLineModel`，seed 决定噪声流），数值同源。它站在 agent 外部扮演真实
车间设备端：agent 通过对应的生产连接器（`oxpecker/ingest/`）采集，与对接
真实 S7-1500 PLC / Modbus 设备 / MQTT broker / 历史库的部署形态一致。

> **SICAR 风格声明**：地址空间借鉴西门子 SICAR（Siemens Car Manufacturing
> Standard）的组织方式——产线/工位层级、S7-1500 风格字符串 NodeId、运行模式字
> 与故障码——但**不是**官方 SICAR 规范实现（该规范不公开）。

## 运行

```bash
# OPC UA（默认，行为与旧版完全一致）
python -m simulation.pressline [--port 4840] [--bind 127.0.0.1] \
    [--scenario story] [--seed 42]

# Modbus TCP（寄存器布局见下表，默认端口 5020）
python -m simulation.pressline --protocol modbus [--port 5020]

# MQTT publisher（连接外部 broker；--with-broker 内嵌 amqtt 便于一条命令演示）
python -m simulation.pressline --protocol mqtt --broker mqtt://127.0.0.1:1883
python -m simulation.pressline --protocol mqtt --with-broker [--port 1883]

# REST / historians（默认端口 8090；--api-key 可选鉴权）
python -m simulation.pressline --protocol rest [--port 8090] [--api-key KEY]
```

- 内嵌 amqtt broker 仅供测试与演示；生产环境请用 mosquitto / EMQX。
- Docker 零配置演示：镜像 entrypoint 检测到内置 demo 配置时自动随服务启动（OPC UA）。
- 分布式演练：`docker compose --profile sim up -d`（独立仿真容器，发布 4840）。
- 裸机：安装器 `--with-sim`，或手动运行上面的命令。

## 产线与节拍

OP10 拆垛上料 → OP20 2000t 六连杆拉延主压机 → OP30 修边 / OP40 冲孔 /
OP50 整形（800t ×3）→ OP60 线尾卸料机器人；液压泵站与穿梭输送机配套。
整线同步 **10 SPM（6 s/冲次）**：主压机电流呈 待机→下压→冲压峰值→回程 循环
波形，振动随冲次调制，油温随负载慢积分，真空吸盘每拾料周期抽吸/释放。
OP20 停机时下游工位联动 starvation（电流/节拍下降）——真实产线联锁。

## 资产与 OPC UA 节点地址表（node_map 可直接抄进 HMI 配置）

命名空间 `urn:oxpecker:sim:pressline`（ns=2）。NodeId 形如
`ns=2;s="PressLine"."OP20_DrawPress"."SlideVibration"`。

| asset_id | 工位对象 | tick | 指标 key → BrowseName（单位） |
|---|---|---|---|
| destacker | OP10_Destacker | 1.0s | cycle_time_s→CycleTime (s)、vacuum_kPa→Vacuum (kPa)、motor_temp→MotorTemp (degC) |
| press_op20 | OP20_DrawPress | 1.0s | slide_vibration→SlideVibration (mm/s)、oil_temp→OilTemp (degC)、motor_current_a→MotorCurrent (A)、cycle_time_s→CycleTime (s)、oil_pressure_bar→OilPressure (bar) |
| press_op30 | OP30_TrimPress | 1.0s | slide_vibration / oil_temp / motor_current_a / cycle_time_s（同上） |
| press_op40 | OP40_PiercePress | 1.0s | 同 press_op30 |
| press_op50 | OP50_RestrikePress | **1.5s** | 同 press_op30（慢 PLC → 覆盖率 ~0.67，演示 partial） |
| shuttle | ST_Transfer | 1.0s | belt_speed_mps→BeltSpeed (m/s)、motor_temp→MotorTemp (degC)、vibration→Vibration (mm/s) |
| robot_out | OP60_UnloadRobot | 1.0s | servo_current_a→ServoCurrent (A)、temp→ServoTemp (degC)、vibration→Vibration (mm/s) |
| hydraulic | HPU_Hydraulics | 1.0s | oil_temp→OilTemp (degC)、oil_pressure_bar→OilPressure (bar)、pump_vibration→PumpVibration (mm/s) |

每个工位另有 `Mode` / `FaultCode` Int32 状态字（不参与指标映射，可浏览）。
每个变量带 `EngineeringUnit` 属性，HMI 的数据源扫描会回读单位。

## Modbus TCP 寄存器地址表（`registers.py` 是单一事实源）

每设备一个 Modbus unit（**unit_id 1..8**，按下表顺序）；holding registers
基址 = 设备序号 × 100（destacker=0、press_op20=100、…、hydraulic=700）。
每指标一个寄存器，按 metrics 顺序排列，末尾追加 `mode` / `fault_code` 字。

| unit_id | asset_id | 基址 | 量化 |
|---|---|---|---|
| 1 | destacker | 0 | int16 ×0.01（cycle_time_s）/ ×0.1（vacuum_kPa、motor_temp） |
| 2 | press_op20 | 100 | int16 ×0.01（slide_vibration、cycle_time_s）/ ×0.1（oil_temp、oil_pressure_bar）；**motor_current_a 为 float32 双寄存器大端**（峰值 320A+ 超 int16×0.1 量程） |
| 3 | press_op30 | 200 | int16 ×0.01 / ×0.1 同上 |
| 4 | press_op40 | 300 | 同上 |
| 5 | press_op50 | 400 | 同上（tick 1.5s，寄存器刷新更慢） |
| 6 | shuttle | 500 | int16 ×0.01（belt_speed_mps、vibration）/ ×0.1（motor_temp） |
| 7 | robot_out | 600 | int16 ×0.1（servo_current_a、temp）/ ×0.01（vibration） |
| 8 | hydraulic | 700 | int16 ×0.1（oil_temp、oil_pressure_bar）/ ×0.01（pump_vibration） |

- int16 有符号域截断（clamp ±32767），负值（真空）走补码——**有损量化
  ±scale，这是真实 16 位 PLC 寄存器的常态**。
- 每设备一个 running coil（地址 = 设备序号 0..7，`mode == Auto` 时为 True）。
- 精确逐寄存器地址：启动 `--protocol modbus` 时打印完整表，或读
  `registers.REGISTER_MAP`；`registers.register_map_params(asset_id)` 直接
  生成 Oxpecker `register_map` 配置段（`scripts/gen_demo_configs.py` 用它
  生成混合 demo，杜绝手抄错）。

## MQTT topic / payload 契约

- topic：**`oxpecker/pressline/{asset_id}`**，QoS 0，每 1s 发布一轮。
- payload（Sparkplug B 风格信封）：

```json
{"timestamp": 1767225600.123, "payload": {"oil_temp": 47.2, "...": 0.0, "mode": 1, "fault_code": 0}}
```

- `timestamp` 为**epoch 秒（浮点，含亚秒精度）**——Oxpecker MQTT 连接器的
  数字时间戳分支按秒解释（`datetime.fromtimestamp`）。
- 对应 source 配置：`timestamp_field="timestamp"`、`response_path="payload"`，
  field_map 可省（剩余键自动映射为指标）。

## REST / historians 契约

内存 ring buffer（每设备 7200 行 ≈ 2h@1Hz，重启清零——与真实历史库拉取
形态一致，不做磁盘持久化）：

```
GET /api/assets                            -> {"data": [设备清单]}
GET /api/assets/{asset_id}/samples?start=<iso>&end=<iso>
    -> {"data": [{"ts": iso, metric: value, ...}, ...]}
```

- 窗口过滤 `[start, end)`；start/end 缺失或非法 → 400；未知 asset → 404。
- `--api-key` 非空时校验 `X-API-Key` 头，不符 → 401（对应连接器 credential
  allowlist）。
- 对应 source 配置：`response_path="data"`。

## 网络静默语义（四协议一致）

`network` 场景（或注入 501）下 OP50 连接但静默：OPC UA SourceTimestamp 停滞 /
Modbus 寄存器冻结 / MQTT 停止发布 / REST 停止追加（拉回空窗）——agent 的
offline/stale 状态机在四条路径上语义一致。

## 混合协议演示

`config.demo.mixed.json`：8 资产覆盖全部 4 种协议（op20/op30→Modbus、
robot_out/hydraulic→MQTT、destacker/shuttle→REST、op40/op50→OPC UA 对照）。
四个仿真进程 + `oxpecker serve config.demo.mixed.json` 即可全链路演练；
配置由 `python scripts/gen_demo_configs.py` 从 registers.py 生成。

## 默认剧本（scenario=story）时间线

| 启动后 | 事件 | 预期判定 |
|---|---|---|
| t+0 | OP40 计划换模 10 分钟（节拍归零、电流待机型；与 demo 播种器的停机窗口对齐） | planned_downtime |
| t+90s | OP20 轴承磨损开始爬升（4 分钟穿 warn，持续缓升） | warn / trend |
| t+150s | OP30 模具崩刃——每冲次电流/振动冲击尖峰 | critical |
| t+240s | OP60 伺服过热阶跃（94℃+） | critical |
| t+300s | 液压泵站油温缓漂 + 压力波动 | trend |
| 自启动 | OP50 慢 tick（1.5s vs 1.0s 采样） | partial |
| 常态 | destacker / shuttle 全指标在带内 | healthy |

预置场景：`story`（默认全剧本）/ `healthy` / `wear` / `crash` / `diechange` /
`network`（OP50 连接但静默，SourceTimestamp 停滞）/ `estop`（t+30s 全线急停
2 分钟）。`--seed` 控制噪声流，可复现。

## 运行时故障注入（可写控制节点）

`"PressLine"."LineControl"` 对象：

| 节点 | 类型 | 用法 |
|---|---|---|
| InjectAsset | String | 目标 asset_id（默认 press_op20） |
| InjectFault | Int32 | 写入故障码即触发，随后自动归零 |
| ClearFaults | Int32 | 写 1 清除全部故障与急停 |

故障码：101 磨损、201 模具崩刃、301 过热、401 真空泄漏、501 网络静默、
502 换模（6 分钟）、900 全线急停（2 分钟）。

Mode 字：1 Auto / 4 换模 / 5 急停 / 6 上游断料暂停 / 7 故障。

用任意 OPC UA 客户端（如 UaExpert）写入即可演练突发故障；测试代码直接调用
`PressLineModel.inject()`。