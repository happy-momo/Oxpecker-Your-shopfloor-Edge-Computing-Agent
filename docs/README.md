# Oxpecker Documentation · 文档索引

Everything an operator, commissioning engineer, or contributor needs —
organized by what you are trying to do. 按"你要做什么"组织的全部文档。

[← Project README](https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent) ·
[中文 README](README.zh-CN.md)

> **Language policy 语言约定.** Tutorials are English-first, each with a full
> Chinese edition; the manual, troubleshooting, and API reference are
> bilingual on one page; README and the deployment guide ship standalone
> Chinese versions. 教程英文为主、每篇附完整中文版；手册/故障排查/接口参考
> 单页双语；README 与部署指南有独立中文版。

## Getting started · 起步

| Doc | What you get |
|---|---|
| [Connect your first device](tutorials/connect-your-first-device.md) · [中文](tutorials/connect-your-first-device.zh-CN.md) | Demo → live Modbus TCP device, point discovery, go-live checklist |
| [Deployment guide](../deploy/README.md) · [中文](../deploy/README.zh-CN.md) | One-command installers, Docker/systemd/Windows, TLS, commissioning |
| [LLM setup](llm-setup.md) | Local Ollama and online API providers, copy-ready configs |

## Connectors · 连接器教程

| Doc | What you get |
|---|---|
| [Modbus TCP](tutorials/connect-your-first-device.md) · [中文](tutorials/connect-your-first-device.zh-CN.md) | Register maps, address base/word order/scaling, frozen-value watchdog |
| [OPC UA](tutorials/connect-opcua.md) · [中文](tutorials/connect-opcua.zh-CN.md) | Node mapping, the two-way certificate trust chain, clock-skew coverage |
| [MQTT](tutorials/connect-mqtt.md) · [中文](tutorials/connect-mqtt.zh-CN.md) | Topics, payload envelopes, why watermark assembly is required |
| [REST/HTTP](tutorials/connect-rest.md) · [中文](tutorials/connect-rest.zh-CN.md) | The range-pull contract, field mapping, header auth via the vault |

## Reference · 参考

| Doc | What you get |
|---|---|
| [Operations manual](manual.md) | Concepts, **every config key**, connectors, routing, day-2 operations, security |
| [API reference](api-reference.md) | Static endpoint tables with auth/protection classes (live version at `/docs`) |
| [Changelog](../CHANGELOG.md) | Release history with upgrade notes |
| [Security policy](../SECURITY.md) | Supported versions, private vulnerability reporting |

## Operate & troubleshoot · 运维与排障

| Doc | What you get |
|---|---|
| [Troubleshooting](troubleshooting.md) | Symptom → cause → fix: connectors, providers, proxies, Windows |
| [Manual §5 Daily operations](manual.md#5-daily-operations-日常运维) | HMI workflows, alert acknowledgement, notifications, commissioning checklist |
| [Manual §7 Storage](manual.md#7-storage-and-retention-存储与保留) | Workspace layout, retention caps, backup |

## Evidence & design · 实测与设计

| Doc | What you get |
|---|---|
| [Single-instance capacity](benchmarks/2026-12-23-single-instance-capacity.md) | How many devices per box — measured, with a rerunnable [probe](../scripts/capacity_probe.py) |
| [Press-line quality benchmark](benchmarks/2026-12-23-pressline-v0.11.0.md) | `oxpecker benchmark --llm` full run: confusion matrices, detection latency |
| [DESIGN.md](../DESIGN.md) | Why deterministic facts + LLM interpretation; gates; the learning loop |
| [CONTRIBUTING.md](../CONTRIBUTING.md) | Workflow, ground rules, extension points |

## Visuals · 视觉

[Interactive three.js hero](hero/index.html) ·
[Screenshots](screenshots/) — captured from the current release against the
real OPC UA demo line. 截图取自当前版本的真实 OPC UA 演示产线。