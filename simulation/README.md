# 冲压线仿真数据源 / Press-line simulator

汽车覆盖件冲压线的 OPC UA 仿真服务器——Oxpecker 的**唯一**仿真数据源。
它站在 agent 外部扮演真实车间设备端：agent 通过标准 OPC UA 采集链路连接它，
与对接真实 S7-1500 PLC 的部署形态完全一致。

> **SICAR 风格声明**：地址空间借鉴西门子 SICAR（Siemens Car Manufacturing
> Standard）的组织方式——产线/工位层级、S7-1500 风格字符串 NodeId、运行模式字
> 与故障码——但**不是**官方 SICAR 规范实现（该规范不公开）。

## 运行

```bash
python -m simulation.pressline [--port 4840] [--bind 127.0.0.1] \
    [--scenario story] [--seed 42]
```

- Docker 零配置演示：镜像 entrypoint 检测到内置 demo 配置时自动随服务启动。
- 分布式演练：`docker compose --profile sim up -d`（独立仿真容器，发布 4840）。
- 裸机：安装器 `--with-sim`，或手动运行上面的命令。

## 产线与节拍

OP10 拆垛上料 → OP20 2000t 六连杆拉延主压机 → OP30 修边 / OP40 冲孔 /
OP50 整形（800t ×3）→ OP60 线尾卸料机器人；液压泵站与穿梭输送机配套。
整线同步 **10 SPM（6 s/冲次）**：主压机电流呈 待机→下压→冲压峰值→回程 循环
波形，振动随冲次调制，油温随负载慢积分，真空吸盘每拾料周期抽吸/释放。
OP20 停机时下游工位联动 starvation（电流/节拍下降）——真实产线联锁。

## 资产与节点地址表（node_map 可直接抄进 HMI 配置）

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