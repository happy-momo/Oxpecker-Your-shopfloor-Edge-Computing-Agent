# Oxpecker 部署指南

[English](README.md)

## 0. 一键部署

Linux（Docker/Compose 或 systemd 裸机）：

```bash
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent
bash deploy/install.sh
```

Windows 工控机：

```powershell
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent
powershell -ExecutionPolicy Bypass -File deploy\install.ps1
```

脚本自动探测部署形态（有 Docker → Compose；无 → Linux systemd / Windows
原生 venv），一步完成：生成 `config.json`（冲压线演示资产，经 OPC UA
供数，跑起来就能看到完整分析流）、生成随机 `hmi_pin` 与凭据加密密钥、构建/安装并
启动服务、健康检查、打印访问地址与 PIN。Windows 原生路径还会注册登录
自启计划任务（`-NoAutostart` 可关闭）。

```bash
bash deploy/install.sh --docker    # 强制 Docker/Compose 路径
bash deploy/install.sh --systemd   # 强制裸机 systemd 路径
bash deploy/install.sh --demo      # 不生成 PIN（须 loopback 或反代之后）
bash deploy/install.sh --port 8080
bash deploy/install.sh --with-llm  # 连同本地推理一起部署（Ollama + 拉模型）
bash deploy/install.sh --with-sim  # 连同冲压线 OPC UA 仿真器一起运行
```

```powershell
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -Native      # 强制原生 venv 路径
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -Docker      # 强制 Docker Desktop 路径
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -WithLLM     # 连同 Ollama 一起装
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -WithSim     # 连同冲压线仿真器一起运行
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -Port 8080 -NoAutostart
```

`--with-llm` / `-WithLLM`：Docker 路径启用 compose 的 `llm` profile（Ollama
容器 + 自动拉取 `nanobot.runtime.json` 引用的模型，权重落在 `deploy/ollama/`）；
裸机路径安装主机版 Ollama 并后台拉模型。首次拉取需下载数 GB，完成前
分析功能优雅降级，采集不受影响。也可单独启用：
`docker compose --profile llm up -d`。

`--with-sim` / `-WithSim`：启动独立的[冲压线仿真器](../simulation/README.md)，
见 [§2.2](#22-冲压线仿真器sim-profile)。Docker 路径启用 compose 的 `sim`
profile，并把新生成的样例配置改指 `opc.tcp://pressline-sim:4840`；裸机路径
后台运行仿真器（systemd 单元 / Windows 登录任务 + 后台进程），监听
`opc.tcp://127.0.0.1:4840`——样例配置默认就指向这里。

产物不版本化：`deploy/config.json`（含 PIN）、`deploy/.env` /
`deploy/credential.key`（含 `OXPECKER_CREDENTIAL_KEY`）、`deploy/data/`
（运行时工作区）、`deploy/ollama/`（模型权重）均在 `.gitignore` 中，
重复执行脚本不会覆盖已有配置。

接真实设备：改 `deploy/config.json` 的 `sources` 段（或用 HMI 的
配置编辑器在线改），然后 `docker compose restart` / `systemctl restart oxpecker`。

---

以下为手工部署路径（一键脚本失败时按此排查，或需要定制时参考）。

## 1. 手工部署：准备配置

| 形态 | 适用 | 入口 |
|---|---|---|
| Docker / Compose | 有容器运行时的工控机/网关 | [`docker-compose.yml`](docker-compose.yml) |
| systemd 裸机 | 无 Docker 的老工控机（常见） | [`oxpecker.service`](oxpecker.service) |

```bash
cp ../config.sample.json config.json
# 编辑：assets / metrics / sources / providers（在线模型或离线 Ollama）
```

关键项：
- `workspace` —— 所有状态（快照/报告/知识/审计账本）落盘的目录；
  部署时建议用 `OXPECKER_WORKSPACE` 环境变量覆盖到挂载卷。
- `hmi_pin` —— 局域网暴露时**必须**启用 PIN（默认关闭）。
- `data_freshness_s` / `max_empty_windows` —— 数据可信度门禁阈值。
- `providers.*.timeout_s` —— **单轮 agent 迭代**的预算，不是整个任务的；
  总兜底是 `total_timeout_s`（0 = 自动 = `timeout_s` × 3，对齐 nanobot
  续写轮上限）。thinking 模型（qwen3.5 系）可能先用 2 轮截断续写思考——
  实测最低要求 `timeout_s` ≥ 600、`max_tokens` ≥ 8192（4096 会把 3 轮续写
  全烧在思考上然后超时），否则 learn/报告开箱即败。非 thinking 模型可以
  更低（样本 routine 档：300s / 4096）。
- `providers.*.context_tokens` —— 上下文总闸（输入+输出）。样本三角色均配
  16384：超限提示词在调用 Provider **之前**拒绝并审计，不会静默挤爆模型
  窗口。`0` 关闭预检（旧行为）。

## 2. Docker / Compose

```bash
cd deploy
cp ../config.sample.json config.json && vi config.json
docker compose up -d            # 直接拉取发布镜像（推荐，边缘机免编译）
# docker compose up -d --build  # 从本地代码构建（开发/打补丁时）
```

- compose 默认使用发布镜像 `ghcr.io/happy-momo/oxpecker:<版本>`（amd64/arm64
  双架构，由 `v*` tag 触发的工作流构建发布）；`latest` 跟随最新稳定版。
  `docker-compose.yml` 钉住的 tag 与最新发布保持一致——要跑未发布的
  本地提交，用 `--build`。
- 本地构建为多阶段：Node 编译 HMI 前端 → slim Python 运行时，运行层无 Node。
- 健康检查用真实 `/api/health`（含调度器心跳）。
- 数据卷：`./data` ↔ 容器 `/data`，升级镜像不丢数据。
- 配置挂载有意为**读写**：HMI 在线改阈值（PATCH）会写回 `config.json`
  并留 runlog 审计行；禁用在线改阈值或需要配置不可变时改为 `:ro`。
- 资源上限默认 1GB 内存，可按设备调整。

环境变量（写在 shell 或 `deploy/.env` 中——密钥绝不入库）：

| 变量 | 默认 | 用途 |
|---|---|---|
| `OXPECKER_PORT` | `8000` | 宿主机发布的 HMI/API 端口 |
| `OXPECKER_SIM_PORT` | `4840` | 宿主机发布的冲压线仿真器端口（`sim` profile） |
| `OXPECKER_CREDENTIAL_KEY` | 空 | 加密连接器凭据的 Fernet 密钥；HMI 保存凭据后必需——**告警通知通道同样依赖它**（webhook URL 整体入保险库，见手册“告警通知”节）。生成：`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `OXPECKER_OLLAMA_API_BASE` | 空 | 在工作区副本中重写所有 loopback provider 的 `apiBase`（显式配置的远程网关不受影响）。`llm` profile 用 `http://ollama:11434/v1`；宿主机 Ollama 用 host-gateway 地址 |
| `NANOBOT_STREAM_IDLE_TIMEOUT_S` | `900` | 须大于网关总兜底（默认 `providers.timeout_s` × 3），保证只有 Oxpecker 客户端超时先生效 |

镜像内已设 `OXPECKER_WORKSPACE=/data`——无论 `config.json` 怎么写，
所有状态都落在挂载卷上。

不用 compose 的单容器路径（无需 clone 仓库）：

```bash
docker run -d --name oxpecker --restart unless-stopped \
  -p 8000:8000 \
  -v ./config.json:/app/config.json \
  -v ./data:/data \
  ghcr.io/happy-momo/oxpecker:0.14.0
```

不挂配置时镜像用内置 demo 配置兜底：八台设备的冲压线演示——entrypoint
在容器内拉起冲压线仿真器，agent 走真实 OPC UA 采集（DEMO 标记、**无 PIN**）——
只适合 loopback 上的首次评估，绝不可暴露局域网。对厂区网络开放端口前，
务必挂载自己的配置并设好 `hmi_pin`。

### 2.1 可选本地推理（`llm` profile）

```bash
# 在 docker-compose.yml 旁写 .env —— 网关会在工作区副本中把 loopback
# apiBase 重写为 ollama 服务主机名
echo 'OXPECKER_OLLAMA_API_BASE=http://ollama:11434/v1' >> .env
docker compose --profile llm up -d
```

profile 追加 Ollama 容器 + 一次性初始化任务，拉取 `nanobot.runtime.json`
引用的模型——默认 `qwen3.5:4b`（thinking：learn/报告）与
`qwen3:4b-instruct`（快速：问答/例程）。首次下载约 6 GB，进度看
`docker logs -f oxpecker-ollama-init`。权重持久化在 `deploy/ollama/`；
模型就绪前分析优雅降级，采集不受影响。一键脚本（`--with-llm`）会自动
写好这条 `.env`。修改模型预设时请同步 `OXPECKER_LLM_MODELS` 与
`nanobot.runtime.json`。

**GPU 直通（NVIDIA 主机，推荐）。** 默认 ollama 容器跑 **CPU**——能用，
但 4B thinking 模型一次 learn 可能要很多分钟甚至撞超时预算。装好
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/)
后，叠加仓库内的 GPU override：

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml --profile llm up -d
```

实测参考：8 GB 笔记本显卡（RTX 2000 Ada）可跑两个 4B 模型（同时驻留
一个，峰值约 5.8 GB）——交互问答 6–20s，learn 1–5 分钟。完整延迟表见
[LLM 接入](../docs/llm-setup.md)。

### 2.2 冲压线仿真器（`sim` profile）

汽车覆盖件冲压线 OPC UA 仿真器内置在同一镜像里，扮演真实部署的设备端——
agent 连它和连远程厂内 PLC 完全一样。节点地址表、剧本时间线与故障注入
节点见 [simulation/README.md](../simulation/README.md)。

```bash
# agent 容器 + 独立仿真容器（分布式演练）
docker compose --profile sim up -d
```

- `pressline-sim` 服务把 `4840` 发布到宿主机（`OXPECKER_SIM_PORT` 可改），
  裸机 agent 可用 `opc.tcp://127.0.0.1:4840`；compose 内的 agent 必须用
  服务名 `opc.tcp://pressline-sim:4840`（容器自己的 loopback 不是宿主机的）。
- `config.sample.json` 就是现成的"对接仿真器"样例；一键脚本 `--with-sim`
  会自动改好新生成副本的端点。
- HMI 配置步骤：配置管理器 → 新增资产 → 连接器选 `OPC UA`、填上述端点 →
  **扫描**发现冲压线节点（含工程单位）→ 映射指标（NodeId 可直接抄
  [simulation/README.md](../simulation/README.md) 的地址表）→ 连接测试 → 保存。
- 裸机：`bash deploy/install.sh --with-sim`（systemd 单元 `oxpecker-sim`，
  仅 loopback）或 `powershell ... install.ps1 -WithSim`（后台进程 + 登录
  任务），或手动：`python -m simulation.pressline --port 4840`。
- 故障演练：用任意 OPC UA 客户端（如 UaExpert）写 `LineControl` 节点即可
  注入轴承磨损、模具崩刃或全线急停，在 HMI 观察告警与降级路径。

## 3. systemd 裸机

```bash
# 将仓库安装在 /opt/oxpecker（与 oxpecker.service 的 WorkingDirectory 一致）
sudo git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git /opt/oxpecker
sudo chown -R "$USER":"$USER" /opt/oxpecker

# 一次性安装（建议专用 venv）
python3.11 -m venv /opt/oxpecker/.venv
/opt/oxpecker/.venv/bin/pip install -e /opt/oxpecker

# 在部署机或构建机编译 HMI 静态文件；运行时无需 Node.js
cd /opt/oxpecker/hmi
npm ci && npm run build
cd /opt/oxpecker

# 目录约定
sudo mkdir -p /etc/oxpecker /var/lib/oxpecker
sudo cp /opt/oxpecker/config.sample.json /etc/oxpecker/config.json
# 编辑 /etc/oxpecker/config.json，设置资产、数据源、Provider 和 hmi_pin
sudo useradd -r -s /usr/sbin/nologin oxpecker
sudo chown -R oxpecker /var/lib/oxpecker

sudo cp /opt/oxpecker/deploy/oxpecker.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now oxpecker
journalctl -u oxpecker -f          # 跟日志
```

## 4. 升级 / 回滚

- Docker：改 `docker-compose.yml` 的 `image:` tag 到目标版本，然后
  `docker compose pull && docker compose up -d`；数据在卷里，回滚即把 tag
  改回旧版本再 `up -d`。本地构建路径用 `docker compose build && docker compose up -d`。
- systemd：`git pull && pip install -e . && systemctl restart oxpecker`。
- 对已有机器重跑一键安装脚本是安全且推荐的做法：安装脚本会把已克隆的仓库
  更新到脚本所在版本的源码（install.sh），并且在 npm 可用时**始终重建** HMI
  bundle（两个安装脚本均是）——已有 `hmi/dist` 在 `hmi/src` 变动后即为过期
  构建产物，保留旧包会导致界面停留在旧版本。
- 配置回滚：阈值在线编辑（PATCH）会写回 config.json 并留 runlog 审计行，
  出问题按 runlog 的 `threshold_edit` 记录手工还原。

### 4.1 在需要之前先演练一遍

升级/回滚路径每次发版都由自动化演练测试覆盖（旧格式 workspace → 升级
归一化，幂等 → 知识导出 → 混合版本包恢复 → 落盘格式统一）。第一次真实
升级前，先在你自己的盒子上用演示配置把同样的流程走一遍：

1. **导出知识包** —— 设置 → 知识备份与恢复 → 导出（需 PIN）。这一个 JSON
   文件带走每台设备学到的 MEMORY、经验账本与运维反馈；快照与凭据按设计
   排除。把包存到盒子之外。
2. **全量状态快照** —— 拷贝工作区卷（`deploy/data/` 或
   `/var/lib/oxpecker`）、`config.json` 与凭据密钥。这是全保真回滚点；
   上面的知识包是可携带的那份。
3. **升级** —— 按上文改镜像 tag / `git pull`；工作区不动，旧格式文件在
   首次写入时归一化。
4. **必要时回滚** —— tag 改回去再 `up -d`。若新版本写入的知识也需要回退，
   用**覆盖恢复**模式恢复知识包（操作人签名 + 确认词，双重确认）。恢复
   先全量校验后落盘（all-or-nothing）；旧版本包可干净地恢复到新版本。

细节见[操作手册 §7 存储](../docs/manual.md#7-storage-and-retention-存储与保留)。

### 4.2 磁盘预算与自监控（边缘磁盘建议启用）

两个配置项让 agent 成为自己的看门狗（完整参考见
[操作手册](../docs/manual.md#2-configuration-reference-配置参考)）：

```jsonc
"workspace_budget_mb": 2048,      // 工作区磁盘预算；0 = 关
"selfcheck_interval_s": 60        // 自检周期（下限 30 秒）；0 = 关
```

- 超预算时 round-robin 抽稀最老快照（每资产至少留 1）。学到的知识**绝不**
  剪枝——仅知识就超预算时发 critical 自身告警交给人处理。
- 自身告警（调度停滞、LLM 队列积压、成功率坍塌、预算超支）在告警中心
  显示为“Oxpecker 自身”，不被全场确认清掉，需单独签名确认。要推到运维
  群，需显式让通知通道订阅 `self` 主题 / `_system` 资产——机器通道默认
  对 agent 事故保持安静。
- 容量建议：预算设为磁盘实际能腾出的空间，让抽稀机制把它维持在那里；
  设置页预算量规显示当前占用，每资产保留上限（手册 §2）仍在底层生效。

## 5. 验证清单（上线前 5 分钟）

1. `curl http://<host>:8000/api/health` → `status` 不是 `error`，调度器心跳在跳。
2. 浏览器打开 HMI → 总览有卡片、实时监控曲线在动（SSE 连接灯绿色）。
3. 制造一次断数据（停数据源）→ 连续空窗后资产转 OFFLINE 并出告警 →
   确认告警、填写处理说明 → 反馈台账出现该条记录。
4. 触发一次问答 → 门禁拒绝或正常回答，审计页能看到 `qa` 行。
5. 设置页 → 运行统计卡片显示模型成功率 / MTTA / 磁盘占用。
6. 设置 → 知识备份与恢复 → 导出一次知识包并存到盒子之外——§4.1 的演练
   从这里开始。
7. 若启用了 `selfcheck_interval_s`：设置 → 运行统计显示自检参数与（设了
   预算时的）磁盘预算量规。

## 6. 真实数据源联调（按部署使用的协议执行）

- REST：用只读测试接口验证开始/结束时间参数、响应路径、时间戳和指标字段映射；测试连接通过后，等待至少一个采集周期，确认新快照的数值和时间范围符合设备端响应。
- MQTT：从目标 Broker 发布一条带有效时间戳和配置指标字段的 JSON 消息，确认实时连接测试收到该消息，保存配置后确认调度产生新快照；重启服务后确认重新订阅。当前不保证断线期间的消息补采。
- OPC UA：用部署证书和实际账号验证安全模式、服务端信任链、客户端证书/私钥、NodeId、节点状态码及源时间戳；保存后确认周期读取，重启后再次验证连接。
- Modbus TCP：在目标隔离网络验证 Unit ID、功能区、零基地址、数据类型、字序、缩放和偏移；将读数与设备工程值对照，并确认连续采集和超时/断线后的状态变化。
- 对所有启用凭据的连接器，验证凭据在服务重启后仍可使用，并确认配置 API 响应、日志和删除备份不包含凭据值；确认部署密钥可用且已通过运维密钥管理方式备份。

## 7. TLS 终止（生产必须）

oxpecker 服务明文 HTTP，安全模型默认"局域网可信 + PIN bearer"。跨网段或
任何不受控链路访问时，必须在前面加 TLS 终止。最小 Caddy 示例（自动证书）：

```caddyfile
adviser.plant.local {
    reverse_proxy 127.0.0.1:8000
}
```

nginx 等价物：

```nginx
server {
    listen 443 ssl;
    server_name adviser.plant.local;
    ssl_certificate     /etc/nginx/certs/adviser.crt;
    ssl_certificate_key /etc/nginx/certs/adviser.key;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_read_timeout 3600s;   # SSE 长连接：/stream/* 不能被默认 60s 截断
        proxy_buffering off;        # SSE 逐事件下发，缓冲会攒批
    }
}
```

两个必须项：`proxy_read_timeout`（SSE 心跳 25s 一次，但 EventSource 重连前的
读超时要大于任务 600s 上限才有意义）与 `proxy_buffering off`（否则告警/任务
事件被攒成一大块下发，HMI 的"实时"变"延时回放"）。如需按主机名收敛访问面，
可在配置中设置 `trusted_hosts`（裸主机名匹配，如 `"plant.local"`，不含端口）。

## 访问令牌的日志取舍

PIN 模式下 EventSource 无法携带 Authorization 头，`/stream/*` 订阅走
`?token=<hmac>` 查询参数。查询参数会进入反代访问日志——这是已知的取舍：
令牌 12h 过期、HMAC 签名不可伪造、且只应出现在受控的运维日志里。若日志
外发第三方聚合，请在反代层剥离 query（nginx: `log_format` 里用
`$request_method $uri` 替代 `$request`）。