# 接入第一台真实设备

从离线演示到真实 Modbus TCP 设备的分步教程，另附 OPC UA 证书一节。这里不
伪造任何截图——每一步都可在 HMI 或工作区文件中验证。

English: [Connect your first device](connect-your-first-device.md) ·
[返回中文 README](../README.zh-CN.md) · [故障排查](../troubleshooting.md)

---

## 0. 先跑通演示

先把离线演示跑起来（见中文 README 的快速开始）。HMI 里应能看到机群卡片、
实时图表与告警。下面所有步骤只替换**数据源**——资产、阈值与分析管线不变。

## 1. 描述资产与指标

在 `config.json`（或 `deploy/config.json`）里定义监控对象。指标 `key` 就是
连接器输出的名字——按你的寄存器表取名：

```jsonc
{
  "assets": [
    {
      "asset_id": "pump1",
      "name": "进料泵",
      "kind": "pump",
      "window_s": 60,
      "metrics": [
        {
          "key": "temperature",
          "unit": "degC",
          "norm_max": 70, "warn_max": 75, "crit_max": 85,
          "persist": 5,          // 连续越限样本数达到才计数
          "min_samples": 30      // 低于此判 INSUFFICIENT，绝不报"正常"
        }
      ]
    }
  ]
}
```

## 2. 把数据源指向你的 Modbus TCP 设备

数据源是顶层条目，按 ID 引用资产。替换演示里的 `{"kind": "opcua", ...}`
（它指向冲压线仿真器）：

```jsonc
{
  "sources": [
    {
      "kind": "modbus",
      "asset_id": "pump1",
      "url": "modbus://192.168.10.20:502",   // 你的设备/网关地址
      "params": {
        "unit_id": 1,                        // Modbus 单元/从站 ID（默认 1）
        "timeout_s": 5,
        "frozen_after_s": 120,               // 可选看门狗：值连续 120s 不变即标记（0/缺省=关）
        "register_map": {
          "temperature": {
            "area": "holding_registers",     // 或 input_registers / coils / discrete_inputs
            "address": 0,                    // 零基地址（手册常写 40001 风格）
            "type": "float32",               // uint16/int16/uint32/int32/float32/bool
            "word_order": "big",             // 32 位类型占 2 个寄存器；读数乱码试 "little"
            "scale": 0.1,                    // 工程值缩放（默认 1.0）
            "offset": 0.0                    // 工程值偏移（默认 0.0）
          }
        }
      }
    }
  ]
}
```

寄存器表的键（`temperature`）必须与指标 `key` 一致。读数错值（而非连接
错误）几乎总是地址基、字序或缩放问题——见
[Modbus 故障排查表](../troubleshooting.md#modbus-values-are-wrong-not-connection-errors--modbus-读数错值)。

`frozen_after_s` 是可选的冻结值看门狗（范围 1–3600 秒）：网关仍在应答但
寄存器停止变化的"沉默设备"会得到 `frozen_s` 样本注解，快照状态原因显示
`values_frozen=<x>s`。阈值应明显高于设备最长的合法稳态平台。

## 3. 或让 HMI 发现点位（扫描 → 建议 → 确认）

不必手写寄存器表，可用配置编辑器的三段式流程：

1. **扫描**——HMI 调 `POST /api/connectors/scan`（Modbus 区间探测 / OPC UA
   浏览 / MQTT 通配观察）。进度经 SSE 推送；结果是发现的点位列表。扫描
   **绝不**修改配置。
2. **建议**——`POST /api/connectors/suggest` 让 LLM 把点位映射到指标。
   建议经 fail-closed 校验，**绝不直写配置**。
3. **确认**——你在 HMI 审阅映射，经正常资产配置端点保存。操作者始终掌握
   控制权。

任何网络暴露的部署上，扫描与写端点都要求 PIN（见 README 部署节的写保护
策略）。

## 4. 测试连接，然后验证第一份快照

1. 在配置编辑器执行**连接测试**（`POST /api/connectors/test`）——用真实
   连接器打你的设备，不保存。
2. 保存配置并重启服务（`docker compose restart` /
   `systemctl restart oxpecker`），或让编辑器在运行时应用。
3. 等至少一个 `monitor_interval_s` 周期，打开资产详情页：实时图表应在动。
4. **对照现实：**打开 `workspace/assets/pump1/snapshots/<latest>.json`，
   把数值与设备自身显示或工程值核对。信任任何阈值之前先做这一步。快照是
   事实源。

## 5. 凭据（若连接器需要）

经 HMI 录入的连接器凭据加密存于本地保险库。保险库需要部署密钥：

```bash
# 生成一次，勿入版本库（deploy/.env 已被 gitignore）
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# 以 OXPECKER_CREDENTIAL_KEY 注入服务环境 / deploy/.env
```

缺密钥时凭据存储锁定（fail-closed）。服务重启后验证凭据仍有效，且 API
响应与日志绝不含凭据值。一键安装器会替你生成此密钥。

## 6. OPC UA：证书一节

OPC UA 比 Modbus 多一步信任链（完整分步教程见
[接入 OPC UA 设备](connect-opcua.zh-CN.md)）：

```jsonc
{
  "kind": "opcua",
  "asset_id": "pump1",
  "url": "opc.tcp://192.168.10.20:4840/UA/Server",
  "params": {
    "security_mode": "none",              // none / sign / sign_and_encrypt
    "client_certificate": "/etc/oxpecker/client.pem",   // 安全模式需要时
    "client_private_key": "/etc/oxpecker/client.key",
    "server_certificate": "/etc/oxpecker/server.pem",   // 客户端侧信任锚
    "node_map": {
      "temperature": "ns=2;s=Channel1.Device1.Temperature"
    }
  }
}
```

- `security_mode: "none"` 无需证书——隔离测试网可以，生产不行。
- Sign/SignAndEncrypt：**服务器必须信任客户端证书**（服务器侧信任列表——
  首次连接常被拒，需在服务器上把客户端证书从 rejected 移到 trusted），
  客户端经 `server_certificate` 验证服务器。
- 用 HMI 扫描浏览可读数值节点，别猜 NodeId；命名空间索引错误是
  BadNodeIdUnknown 最常见的原因。

## 7. 上线清单

执行部署指南的 [5 分钟验证清单](../../deploy/README.zh-CN.md)：健康端点、
实时 SSE、强制断线告警 + 确认、一次问答及其审计行、运行时观测卡片。然后
设置强 `hmi_pin`，超出本机暴露前终止 TLS。