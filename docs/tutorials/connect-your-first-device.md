# Connect your first device 接入第一台真实设备

A step-by-step walkthrough from the offline demo to a live Modbus TCP device,
then a section on OPC UA certificates. No screenshots are fabricated here —
every step is verifiable in the HMI or the workspace files.

中文版：[接入第一台真实设备](connect-your-first-device.zh-CN.md) ·
[Back to README](../../README.md) · [Troubleshooting](../troubleshooting.md)

More connector walkthroughs 其他连接器教程:
[OPC UA](connect-opcua.md) · [MQTT](connect-mqtt.md) · [REST/HTTP](connect-rest.md)

---

## 0. Start from a working demo

Get the offline demo running first (see the README Quick Start). You should
see fleet cards, live charts, and alerts in the HMI. Everything below replaces
only the **data source** — assets, thresholds, and the analysis pipeline stay
the same.

## 1. Describe the asset and its metrics

In `config.json` (or `deploy/config.json`), define what you monitor. Metric
`key`s are the names the connector will emit — pick them to match your
register map:

```jsonc
{
  "assets": [
    {
      "asset_id": "pump1",
      "name": "Feed pump",
      "kind": "pump",
      "window_s": 60,
      "metrics": [
        {
          "key": "temperature",
          "unit": "degC",
          "norm_max": 70, "warn_max": 75, "crit_max": 85,
          "persist": 5,          // consecutive out-of-band samples before counting
          "min_samples": 30      // below this: INSUFFICIENT, never "nominal"
        }
      ]
    }
  ]
}
```

## 2. Point the source at your Modbus TCP device

Sources are top-level and reference their asset by ID. Replace the demo's
`{"kind": "opcua", ...}` entry (it targets the press-line simulator):

```jsonc
{
  "sources": [
    {
      "kind": "modbus",
      "asset_id": "pump1",
      "url": "modbus://192.168.10.20:502",   // your device/gateway address
      "params": {
        "unit_id": 1,                        // Modbus unit/slave ID (default 1)
        "timeout_s": 5,
        "frozen_after_s": 120,               // optional watchdog: flag values unchanged for 120s (0/omit = off)
        "register_map": {
          "temperature": {
            "area": "holding_registers",     // or input_registers / coils / discrete_inputs
            "address": 0,                    // ZERO-based (manuals often list 40001-style)
            "type": "float32",               // uint16/int16/uint32/int32/float32/bool
            "word_order": "big",             // 32-bit types span 2 registers; try "little" if garbage
            "scale": 0.1,                    // engineering-value scaling (default 1.0)
            "offset": 0.0                    // engineering-value offset (default 0.0)
          }
        }
      }
    }
  ]
}
```

The register map keys (`temperature`) must equal the metric `key`s. Wrong
values (not connection errors) are almost always address base, word order, or
scaling — see the [Modbus troubleshooting table](../troubleshooting.md#modbus-values-are-wrong-not-connection-errors--modbus-读数错值).

`frozen_after_s` is the opt-in frozen-value watchdog (range 1–3600 s): a
silent device whose registers stop changing while the gateway still answers
gets a `frozen_s` sample annotation and `values_frozen=<x>s` in the
snapshot's state reason. Pick a threshold comfortably above the longest
legitimately steady operating plateau of your device.

## 3. Or let the HMI discover the points (scan → suggest → confirm)

Instead of hand-writing the register map, use the configuration editor's
three-phase flow:

1. **Scan** — the HMI calls `POST /api/connectors/scan` (Modbus range probe /
   OPC UA browse / MQTT wildcard observe). Progress streams over SSE; the
   result is a list of discovered points. Scans **never** modify
   configuration.
2. **Suggest** — `POST /api/connectors/suggest` asks the LLM to map discovered
   points to metrics. Suggestions are fail-closed validated and are **never
   written to configuration directly**.
3. **Confirm** — you review the mapping in the HMI and save through the
   normal asset configuration endpoints. The operator stays in control.

Scan and write endpoints require a PIN on any network-exposed deployment
(see the write-protection policy in the README Deployment section).

## 4. Test the connection, then verify the first snapshot

1. In the configuration editor, run the **connection test**
   (`POST /api/connectors/test`) — it exercises the real connector against
   your device without saving.
2. Save the configuration and restart the service
   (`docker compose restart` / `systemctl restart oxpecker`), or let the
   editor apply it at runtime.
3. Wait at least one `monitor_interval_s` cycle, then open the asset detail
   page: live charts should move.
4. **Compare against reality:** open
   `workspace/assets/pump1/snapshots/<latest>.json` and check the values
   against the device's own display or engineering values. Do this before
   trusting any threshold. The snapshot is the fact source.

## 5. Credentials (if your connector needs them)

Connector credentials entered through the HMI are encrypted in a local
vault. The vault requires a deployment key:

```bash
# generate once, keep out of version control (deploy/.env is gitignored)
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# inject as OXPECKER_CREDENTIAL_KEY in the service environment / deploy/.env
```

Without the key, credential storage is locked (fail-closed). Verify after a
service restart that credentials still work, and that API responses and logs
never contain credential values. The one-command installer generates this
key for you.

## 6. OPC UA: the certificate section

OPC UA adds a trust-chain step that Modbus does not have (full walkthrough:
[Connect an OPC UA device](connect-opcua.md)):

```jsonc
{
  "kind": "opcua",
  "asset_id": "pump1",
  "url": "opc.tcp://192.168.10.20:4840/UA/Server",
  "params": {
    "security_mode": "none",              // none / sign / sign_and_encrypt
    "client_certificate": "/etc/oxpecker/client.pem",   // when security requires it
    "client_private_key": "/etc/oxpecker/client.key",
    "server_certificate": "/etc/oxpecker/server.pem",   // client-side trust anchor
    "node_map": {
      "temperature": "ns=2;s=Channel1.Device1.Temperature"
    }
  }
}
```

- With `security_mode: "none"` no certificates are needed — fine for an
  isolated test network, not for production.
- For Sign/SignAndEncrypt: the **server must trust the client certificate**
  (server-side trust list — often the first connection is rejected until you
  move the client cert from "rejected" to "trusted" on the server), and the
  client verifies the server via `server_certificate`.
- Use the HMI scan to browse readable numeric variable nodes instead of
  guessing NodeIds; a wrong namespace index is the most common
  BadNodeIdUnknown cause.

## 7. Go-live checklist

Run the [5-minute verification checklist](../../deploy/README.md#5-verification-checklist-5-minutes-before-go-live)
from the deployment guide: health endpoint, live SSE, forced-outage alert +
acknowledgement, one Q&A with its audit row, and the runtime-observability
card. Then set a strong `hmi_pin` and terminate TLS before exposing the
service beyond localhost.