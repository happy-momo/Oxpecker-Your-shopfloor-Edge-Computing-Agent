# LLM 超时预算语义修正：单轮预算 + 总 deadline 双层防护

日期：2026-12-21 · 状态：已实施 · 关联：docker 全流程测试 learn 失败链

## 问题

两轮 docker 真实 LLM 测试暴露两个同根问题：

1. **发行模板开箱即坏**：`config.sample.json` routine 默认 `timeout_s:120 / max_tokens:1024`。
   thinking 系模型（qwen3 等）单轮 reasoning 即可吃满 4096 tokens / 120s+，
   learn/报告在默认配置下必然超时失败。实测 learn 成功需 ~300s（2 轮截断续写 + 1 轮正文）。
2. **timeout 语义错位**：`gateway._run_once` 用 `asyncio.wait_for(bot.run(...), timeout_s)`
   把配置超时包住**整个多轮 agent 循环**。nanobot 单轮截断后自动续写（最多 3 轮），
   健康推进的多轮任务会被总时长误杀；而真正卡死的单轮却要等满整个大预算才报错。

## 设计

### 双层 deadline

- `timeout_s` 重定义为**单轮（单次 agent iteration）预算**：
  通过 nanobot 公开扩展点 `bot.run(hooks=[...])` 注入 watchdog hook（`reraise=True`），
  在 `before_iteration` / `before_model_request` 边界检查距上一轮边界的耗时，
  超预算立即抛 `ProviderUnavailable("... timed out after Ns (single-iteration budget)")`
  → 走既有降级链/熔断，快速失败。
- 新增 `total_timeout_s`（0 = 自动 = `timeout_s × 3`，对齐 nanobot 续写轮上限）：
  保留外层 `asyncio.wait_for` 作为**总兜底**，覆盖工具执行卡死、流挂起等
  hook 边界无法触达的场景。报错文案含总预算值，便于运维定位。

### 兼容性

- watchdog 仅在 `hooks` 为合法 list 时注入（真实 Nanobot 签名支持）；
  测试 FakeBot 不接受 hooks 时退化为原有外层 `wait_for` 行为，向后兼容。
- hook 异常传播路径已核实：`CompositeHook._for_each_hook_safe` 对 `reraise=True`
  直通 → `process_direct` 不吞 → `Nanobot.run` 上抛 → `_run_once` 捕获转 `ProviderUnavailable`。
- 不改 nanobot internals，符合 gateway 模块头声明的集成契约。

### 默认值修正（三处一致）

| 位置 | 旧 | 新 |
|---|---|---|
| `config.sample.json` routine | 120s / 1024 | **300s / 4096** |
| `config.sample.json` offline | 240s / 2048 | **300s / 4096** |
| `loader.py` 缺省 fallback | 120s | **300s**（与 ProviderSpec/文档一致） |

`ProviderSpec.total_timeout_s: float = 0.0` 新字段，loader 读取同名字段；
显式配置覆盖自动值。`config.dev.json`（demo/MockGateway）不动。

### 部署配套

- compose `NANOBOT_STREAM_IDLE_TIMEOUT_S` 默认 300 → **900**：
  必须高于总 deadline（300×3），否则 nanobot 流空闲超时会先于 Oxpecker 报错，
  破坏"客户端超时是唯一 deadline"的契约（deploy/README 已有此要求）。
- deploy/README 环境变量表同步，并注明 thinking 模型预算建议。

## 验证

- 单测：单轮 watchdog 触发降级 / 多轮健康推进不超时 / 总兜底触发 / loader 解析与默认值。
- 既有 35 项 gateway 测试回归（FakeBot 无 hooks 参数的兼容路径）。