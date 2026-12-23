# 接入 OPC UA 设备

从可运行的演示到真实 OPC UA 服务器——节点映射、证书信任链，以及让 OPC UA
覆盖率天然略低于 1.0 的时钟偏差行为。每一步都可在 HMI 或工作区文件中验证。

English: [Connect an OPC UA device](connect-opcua.md) ·
[返回中文 README](../README.zh-CN.md) · [故障排查](../troubleshooting.md)

---

## 0. 前置条件

先完成[接入第一台真实设备](connect-your-first-device.zh-CN.md)第 0–1 节：
跑通演示，并定义好资产与指标（指标 `key` 稍后映射到服务器节点）。OPC UA 与
Modbus 有两点关键差异：

- 样本携带**设备时钟**，而非读取完成时刻。
- 启用安全的端点需要**双向证书信任**。

## 1. 把数据源指向你的服务器

```jsonc
{
  "sources": [
    {
      "kind": "opcua",
      "asset_id": "pump1",
      "url": "opc.tcp://192.168.10.20:4840/UA/Server",
      "poll_interval_s": 1.0,             // 连接器读取节拍（>= 0.1）
      "params": {
        "timeout_s": 10,
        "security_mode": "none",          // none / sign / sign_and_encrypt
        "node_map": {
          "temperature": "ns=2;s=Channel1.Device1.Temperature",
          "vibration":   "ns=2;s=Channel1.Device1.Vibration"
        }
      }
    }
  ]
}
```

`node_map` 的键必须与指标 `key` 一致。连接器在调度器两次拉取之间缓冲读数，
因此顶层必须设 `"window_assembly": "watermark"`——legacy 装配下若
`monitor_interval_s < window_s`，重叠样本会被重复消费，覆盖率会坍缩。

## 2. 找到正确的 NodeId（不要猜）

命名空间索引错误是 `BadNodeIdUnknown` 最常见的原因——服务器地址空间变化时
命名空间会重新编号。

1. 在 HMI 配置编辑器执行**扫描**（`POST /api/connectors/scan`，kind
   `opcua`）：浏览可读的数值型变量节点，进度经 SSE 推送。扫描绝不修改配置。
2. **建议**：LLM 把发现的节点映射到你的指标；建议经 fail-closed 校验，
   绝不直写配置。
3. **确认**：由你审阅映射并保存。操作者始终掌握控制权。

信任阈值之前，用任意 OPC UA 客户端（如 UaExpert）抽查一个节点，对照设备
工程值核实。

## 3. 安全模式与证书信任链

隔离测试网可用 `security_mode: "none"`，无需证书。生产环境用 `sign` 或
`sign_and_encrypt`，并完成**两个方向**的信任：

```jsonc
"params": {
  "security_mode": "sign_and_encrypt",
  "client_certificate": "/etc/oxpecker/client.pem",
  "client_private_key": "/etc/oxpecker/client.key",
  "server_certificate": "/etc/oxpecker/server.pem",
  "node_map": { "...": "..." }
}
```

- **服务器信任客户端**：多数服务器首次连接会拒绝，并把客户端证书丢进
  `rejected` 目录。把它移入服务器的 `trusted` 存储（具体路径因服务器而异——
  Kepware、Prosys、open62541 各不相同），再重连。
- **客户端信任服务器**：`server_certificate` 是客户端侧信任锚。导出服务器
  的 DER/PEM 证书并指向它。
- 证书路径须对服务运行用户可读；Docker 内需挂载进容器并使用容器内路径。

连接拒绝、`BadCertificate...`、`BadNodeIdUnknown` 是三种不同故障——
[OPC UA 故障排查](../troubleshooting.md#opc-ua-connection-refused-or-badcertificate--opc-ua-连接失败)
分别给出对策。

## 4. 验证首批快照——覆盖率 < 1.0 是正常现象

1. 编辑器里跑**连接测试**，保存，重启（或运行时应用）。
2. 等一个 `monitor_interval_s` 周期后打开资产详情页。
3. 完全健康的设备覆盖率通常落在 0.95–0.99 而非恰好 1.0：样本带设备时钟，
   分析窗口按本地时钟切分。`coverage_full_tol`（默认 0.05）只在**状态判定**
   上吸收这一偏差——快照中的数值覆盖率保持诚实。不要靠调低
   `coverage_threshold` 来"修"它；偏差超出容忍度时应做时钟同步（NTP）。
4. 对照设备显示值核对 `workspace/assets/pump1/snapshots/<latest>.json`，
   之后再信任阈值。

## 5. 上线清单

与其他连接器相同：[5 分钟验证清单](../../deploy/README.zh-CN.md)、强
`hmi_pin`、超出本机前终止 TLS。启用安全的 OPC UA 还须在服务重启后复验信任链
仍然成立——证书过期是一次静默的未来停机；把到期日写进联调记录。