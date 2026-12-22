# 单用户 B/S 访问安全强化：凭据轮换 + 会话吊销 + HTTPS 成文

日期：2026-12-21 · 状态：已实施 · 关联：产品化差距评估（安全项）

## 定位决策

产品形态为**单用户 B/S 访问**（一个浏览器会话面，无多终端多用户需求）。
明确不做：多用户账号、RBAC、审计记录到人。在此定位下补齐商用采购
安全问卷真正会卡住的三件事：

1. **凭据可轮换**：现状 `hmi_pin` 只能改配置文件+重启进程，UI 无任何入口；
   出厂短 PIN 无法在使用中升级。
2. **会话可吊销**：现状 token 一旦签发 12h 内无法作废（security.py 自述
   "no refresh/revocation beyond TTL"）——改 PIN、疑似泄露都无法踢掉旧会话。
3. **HTTPS 方案成文**：应用本身只说 HTTP；裸金属部署没有 TLS 路径，
   docker 部署没有可选反代，deploy/README 无安全部署章节。

## 设计

### 凭据轮换与会话吊销（generation 机制）

- token 载荷从 `<exp>.` 扩为 `<exp>.<gen>.`（gen = 凭据代数，整数）。
  `token_for(secret, gen=...)` / `token_status(...)` / `verify_token(...)`
  同步扩展；gen 参与 HMAC 签名，伪造/降级均不可行。旧格式 token（无 gen 段）
  一律失效——升级部署后所有会话重输一次 PIN，属预期行为。
- **签名只覆盖 `<exp>.<gen>.`，不含 PIN**：token 只能经 PIN 交换签发，
  持有即授权；PIN 若参与签名，轮换后旧 token 签名立刻失效，与伪造无法
  区分。据此 `token_status` 三态分流：签名有效但 gen 过期 = stale →
  **403 `http_session_revoked`**（前端不触发全局 re-PIN 弹窗，避免轮换
  竞态劫持操作者自己的会话）；签名错/畸形/过期 = invalid → 401 走既有
  re-PIN 流。
- `AppState` 持有 `auth_pin` / `auth_gen`（create_app 从 config 初始化）。
  认证中间件与 SSE 存活校验都读 state 而非闭包快照 → 轮换即时生效。
- `POST /api/auth/change-pin`（需已认证）：body `{current_pin, new_pin}`。
  校验当前 PIN（错误计入既有限流器）→ 新 PIN 强度 ≥8 字符 → 配置锁内
  `_read_raw`/`_write_raw` 落盘 `hmi_pin`（复用 bind-mount 安全写）→
  更新 state + `auth_gen += 1` → **签发新 gen 的 token 返回给调用者**
  （操作者自己的会话无缝续期，其余全部 403 stale → 前端 re-PIN 流接管）。
- `POST /api/auth/logout`（需已认证）：`auth_gen += 1` → 全部会话作废，
  返回后前端清 token 回到 PIN 门。
- **SSE 存活校验**：PIN gate 只在连接建立时验一次，长连会在吊销后继续推流。
  `stream_bus` 新增可选 `auth_check` 回调，generator 每轮（事件/25s ping）
  检查，失败即结束流 → EventSource 重连被 gate 拦截 → 前端统一 re-PIN。
  三个 /stream 路由传入基于 `verify_token(auth_gen)` 的闭包。

### 强度门禁（仅新设凭据，不锁旧部署）

- 新 PIN（change-pin）强制 ≥8 字符，允许字母数字混合；存量短 PIN 部署
  不受影响、可正常登录，但 UI 提示升级。启动时非 loopback 绑定 + 短 PIN
  打 WARNING（不拒启，避免破坏现网）。
- PinDialog 去掉 `inputmode="numeric"`（长密码在平板上应弹全键盘），
  label 文案改"访问口令 / Access PIN"。

### HTTPS

- **裸金属**：config 新增 `hmi_ssl_certfile` / `hmi_ssl_keyfile`（默认空），
  cli web 启动透传 uvicorn `ssl_certfile/ssl_keyfile`，banner 显示 https。
  证书文件缺失时拒启并给出明确错误。
- **docker**：compose 新增 `--profile tls` 的 caddy 服务（自动自签内部 CA），
  8443 → oxpecker:8000，SSE 直通（flush_interval -1）；oxpecker 端口发布
  保持现状但文档指导 TLS 形态下改绑 127.0.0.1。
- **成文**：deploy/README 新增"安全部署（HTTPS）"章节——三种形态
  （内置 TLS / compose+caddy / 企业反代）+ 证书生成命令 + trusted_hosts
  配套 + 单用户安全模型边界说明（明确共享 PIN 定位与不做多用户审计）。

## 不做（明确出界）

多用户/RBAC/记录到人；token 刷新链；per-device 会话管理。审计维持
actor="hmi" 现状。

## 验证

- 单测：change-pin 成功/错误当前 PIN/弱新 PIN/落盘回读；旧 token 吊销、
  操作者新 token 存活；logout 全吊销；SSE 吊销后关闭；gen 篡改拒绝；
  loader TLS 字段解析。
- 全量回归 + docker 重建后 UI 实测改 PIN/登出/重认证闭环。