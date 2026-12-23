# 接入 REST/HTTP 数据端点

从可运行的演示到真实 HTTP 端点——拉取契约、响应信封、字段映射与请求头认证。
适用于历史库 API、网关盒子，以及任何已经用 HTTP 暴露 JSON 的系统。

English: [Connect a REST/HTTP data endpoint](connect-rest.md) ·
[返回中文 README](../README.zh-CN.md) · [故障排查](../troubleshooting.md)

---

## 0. 拉取契约

与 MQTT/OPC UA（缓冲推送）不同，REST 是**区间拉取**：每个 tick 连接器恰好
请求分析窗口，服务器返回窗口内的样本：

```
GET {url}?start={iso8601}&end={iso8601}
→ [ {"ts": "2026-12-23T08:00:00+00:00", "temp": 63.2, "vibration": 2.1}, ... ]
```

响应必须是 **JSON 对象数组**——错误页或未拆解的信封对象都是契约违约，窗口
会诚实失败，而不是把字典的键当"样本"迭代。由于服务器可重复应答任意区间，
默认的 `window_assembly: "legacy"` 在此可用；`watermark` 也兼容。

## 1. 把数据源指向你的端点

```jsonc
{
  "sources": [
    {
      "kind": "rest",
      "asset_id": "pump1",
      "url": "http://192.168.10.30:8090/api/assets/pump1/samples",
      "params": {
        "timeout_s": 20,
        "start_param": "start",        // 你的 API 使用的查询参数名
        "end_param": "end",
        "response_path": "data",       // 信封 {"data": [...]} → "data"
        "timestamp_field": "ts",       // 每样本的时间字段
        "field_map": {                 // 指标 key -> 响应字段
          "temperature": "temp_c",
          "vibration": "vib_rms"
        }
      }
    }
  ]
}
```

- `start_param` / `end_param` 适配使用 `from`/`to`、`begin`/`finish` 等的
  API。参数值始终是带时区的 ISO 8601。
- `response_path` 按点路径深入信封（`{"result": {"rows": [...]}}` 用
  `"result.rows"`）。
- 不写 `field_map` 时，除时间戳外的所有字段都按指标取值——干净的 API 可以，
  冗长的 API 有风险。建议显式映射。
- `field_map` 的键必须与资产定义中的指标 `key` 一致。

## 2. 先用 curl 验证契约

动配置之前先证明端点遵守契约：

```bash
curl -s "http://192.168.10.30:8090/api/assets/pump1/samples?start=2026-12-23T08:00:00%2B00:00&end=2026-12-23T08:01:00%2B00:00"
```

核对四件事：返回数组（或你已知的信封）；时间戳可解析且带时区；数值与设备
工程单位一致；**空区间返回 `[]`** 而非 404 或错误对象——空窗口必须看起来
是空，而不是坏。

## 3. 经保险库传认证头

凭据按请求头发送，白名单限定为 `Authorization`、`X-API-Key`、`Accept`、
`Content-Type`。存入加密保险库（HMI 凭据编辑器），经 `credential_id` 引用——
值绝不出现在配置 JSON、API 响应或日志中。

Bearer token 的保险库内容示例：`{"Authorization": "Bearer <token>"}`。
保险库需要 `OXPECKER_CREDENTIAL_KEY`；缺密钥时凭据存储锁定（fail-closed）。

注意：不跟随重定向（`allow_redirects=False`）——`url` 要指向最终端点，
不要指向跳转器。

## 4. 验证首批快照

1. 编辑器里的**连接测试**发起真实的有界请求。
2. 保存、重启（或运行时应用），等一个 `monitor_interval_s`。
3. 资产详情：图表在动。覆盖率反映 API 对窗口的真实返回——端点聚合成
   1 点/分钟而 `sample_freq_s: 1` 时，覆盖率约 0.017、判 `partial`。
   让 `sample_freq_s` 对齐 API 的真实分辨率。
4. 手动 curl 同一窗口，对照
   `workspace/assets/pump1/snapshots/<latest>.json`。

## 5. 上线清单

[5 分钟验证清单](../../deploy/README.zh-CN.md)、强 `hmi_pin`、超出本机前
终止 TLS。REST 专属：把端点停一分钟——请求必须在 `timeout_s` 内失败（绝不
挂住 tick），资产降级且原因入审计，端点恢复后干净回升。空窗排查见
[REST 故障排查](../troubleshooting.md#rest-empty-windows-despite-a-working-endpoint--rest-空窗)。