# 接入 MQTT 遥测流

从可运行的演示到真实 broker 订阅——主题与载荷映射、凭据，以及为什么
`window_assembly: "watermark"` 对 MQTT 不是可选项。

English: [Connect an MQTT telemetry stream](connect-mqtt.md) ·
[返回中文 README](../README.zh-CN.md) · [故障排查](../troubleshooting.md)

---

## 0. 前置条件

先完成[接入第一台真实设备](connect-your-first-device.zh-CN.md)第 0–1 节。
MQTT 是**推**协议：连接器订阅并在调度器两次拉取之间缓冲消息；每次拉取清空
缓冲（破坏性读取）。本教程的大部分内容都由这一事实推导而来。

## 1. 把数据源指向你的 broker

```jsonc
{
  "window_assembly": "watermark",          // MQTT 必设——见第 3 节
  "sources": [
    {
      "kind": "mqtt",
      "asset_id": "pump1",
      "url": "mqtt://192.168.10.5:1883",   // 仅 broker 地址——URL 里不许带账号/密码/路径
      "topic": "plant/line1/pump1/telemetry",
      "params": {
        "qos": 1,
        "timeout_s": 10,
        "timestamp_field": "ts",           // 支持点路径："meta.ts"
        "response_path": "",               // 信封载荷时填如 "data"
        "field_map": {                     // 指标 key -> 载荷字段
          "temperature": "temp_c",
          "vibration": "vib_rms"
        }
      }
    }
  ]
}
```

- URL 只写 broker 地址（`mqtt://` 或 `mqtts://`；默认端口 1883/8883）。
  URL 内嵌凭据会被拒绝——用保险库（第 4 节）。
- 每条消息必须是 **JSON 对象**。`timestamp_field` 指定样本时间字段（ISO 8601
  或 epoch 秒）；`response_path` 选取信封内的嵌套记录；`field_map` 的键必须
  与指标 `key` 一致。不写 `field_map` 时，除时间戳外的所有字段都按指标取值。
- 通配符主题（`plant/line1/+/telemetry`）可用，但一个数据源只喂一个资产——
  建议一资产一主题，避免样本混入别的机器。

## 2. 先看设备实际发什么

写映射之前先看真实载荷：

```bash
mosquitto_sub -h 192.168.10.5 -t 'plant/line1/pump1/#' -v
```

或用 HMI 的**扫描**（kind `mqtt`）：限时观察匹配主题并列出发现的字段。随后
在编辑器里**建议 → 确认**映射——建议绝不自动写入。

常见载荷陷阱：时间戳毫秒/秒混淆、信封形如 `{"device": ..., "data": {...}}`
（设 `response_path: "data"` 与 `timestamp_field: "data.ts"`）、数值以字符串
发送。

## 3. 为什么 watermark 装配是必设项

调度器每 `monitor_interval_s` 拉取一次；分析窗口长 `window_s`。legacy 装配下
若 interval < window，相邻两次拉取请求的时间区间重叠——但 MQTT 拉取会**清空**
缓冲：第一次拉取消费了样本，第二次拉取时样本已不在，实测覆盖率坍缩到约
interval/window。

`"window_assembly": "watermark"` 每次只拉 `[上次拉取终点, now)`，由调度器
装配分析窗口，保证每个样本恰好进入一个窗口。这是顶层配置开关，设一次即可。

还要知道诚实的边界：**断线补发不保证**。broker 连接中断期间，QoS 0 发布的
消息会丢失；连接器以指数退避重连（1s → 30s 封顶）。缺口体现为覆盖率下降 /
`partial`，绝不伪造数据。若缺口不可接受，请同时提高发布端与订阅端 QoS 并在
broker 开启持久会话。

## 4. 凭据与 TLS

用户名/密码存入加密保险库，经 `credential_id` 引用（HMI 凭据编辑器代写）。
两者必须成对设置；保险库需要 `OXPECKER_CREDENTIAL_KEY`（一键安装器会自动
生成）。TLS 用 `mqtts://`——broker 证书须链到主机信任的 CA（系统证书库）。

## 5. 验证首批快照

1. 编辑器里的**连接测试**会执行真实订阅。
2. 保存、重启（或运行时应用），等一个 `monitor_interval_s`。
3. 资产详情：图表在动；发布频率与 `sample_freq_s` 匹配时覆盖率接近 1.0。
   发布端 0.2 Hz 而 `sample_freq_s: 1` 时覆盖率 0.2、判 `partial`——
   该修的是期望值，不是门禁。
4. 用 `mosquitto_sub` 抓包对照
   `workspace/assets/pump1/snapshots/<latest>.json`。

## 6. 上线清单

[5 分钟验证清单](../../deploy/README.zh-CN.md)、强 `hmi_pin`、超出本机前
终止 TLS。MQTT 专属：把 broker 断一分钟，确认资产降级为 `partial`/`offline`
且原因入审计——broker 恢复后干净回升。