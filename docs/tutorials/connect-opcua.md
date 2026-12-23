# Connect an OPC UA device

From a running demo to a live OPC UA server — node mapping, the certificate
trust chain, and the clock-skew behavior that makes OPC UA coverage land
slightly below 1.0. Every step is verifiable in the HMI or the workspace files.

中文版：[接入 OPC UA 设备](connect-opcua.zh-CN.md) ·
[Back to README](../../README.md) · [Troubleshooting](../troubleshooting.md)

---

## 0. Prerequisites

Work through [Connect your first device](connect-your-first-device.md) sections
0–1 first: a running demo, and an asset with metrics whose `key`s you will map
to server nodes. OPC UA differs from Modbus in two ways that matter:

- Samples carry the **device clock**, not the read-completion time.
- Secured endpoints add a **two-way certificate trust** step.

## 1. Point the source at your server

```jsonc
{
  "sources": [
    {
      "kind": "opcua",
      "asset_id": "pump1",
      "url": "opc.tcp://192.168.10.20:4840/UA/Server",
      "poll_interval_s": 1.0,             // connector read cadence (>= 0.1)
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

`node_map` keys must equal the metric `key`s. The connector buffers reads
between scheduler pulls, so set the top-level
`"window_assembly": "watermark"` — with the legacy assembly and
`monitor_interval_s < window_s`, every overlapping sample would be consumed
twice and coverage would collapse.

## 2. Find the right NodeIds (don't guess)

A wrong namespace index is the most common `BadNodeIdUnknown` cause —
namespaces renumber when the server's address space changes.

1. In the HMI configuration editor, run **Scan** (`POST /api/connectors/scan`,
   kind `opcua`): it browses readable numeric variable nodes and streams
   progress over SSE. Scans never modify configuration.
2. **Suggest** asks the LLM to map discovered nodes to your metrics;
   suggestions are fail-closed validated and never written directly.
3. **Confirm** the mapping yourself and save. The operator stays in control.

Cross-check one node with any OPC UA client (e.g. UaExpert) against the
device's engineering value before trusting thresholds.

## 3. Security mode and the certificate trust chain

For an isolated test network `security_mode: "none"` needs no certificates.
For production use `sign` or `sign_and_encrypt` and complete BOTH directions
of trust:

```jsonc
"params": {
  "security_mode": "sign_and_encrypt",
  "client_certificate": "/etc/oxpecker/client.pem",
  "client_private_key": "/etc/oxpecker/client.key",
  "server_certificate": "/etc/oxpecker/server.pem",
  "node_map": { "...": "..." }
}
```

- **Server trusts client**: most servers reject the first connection and drop
  the client certificate into a `rejected` folder. Move it to the server's
  `trusted` store (exact path is server-specific —Kepware, Prosys, and
  open62541 all differ), then reconnect.
- **Client trusts server**: `server_certificate` is the client-side trust
  anchor. Export the server's DER/PEM certificate and point the param at it.
- Certificate paths must be readable by the service user; inside Docker,
  mount them into the container and use container paths.

Connection refused vs `BadCertificate...` vs `BadNodeIdUnknown` are three
different faults — the
[OPC UA troubleshooting section](../troubleshooting.md#opc-ua-connection-refused-or-badcertificate--opc-ua-连接失败)
separates them.

## 4. Verify the first snapshots — and expect coverage < 1.0

1. Run the **connection test** in the editor, save, restart (or apply at
   runtime).
2. After one `monitor_interval_s` cycle, open the asset detail page.
3. On a perfectly healthy device, coverage typically lands around 0.95–0.99,
   not exactly 1.0: samples carry the device clock while the analysis window
   is cut on the local clock. `coverage_full_tol` (default 0.05) absorbs this
   skew in the STATE verdict only — the numeric coverage stays honest in the
   snapshot. Do not "fix" this by lowering `coverage_threshold`; if the skew
   exceeds the tolerance, synchronize clocks (NTP) instead.
4. Compare `workspace/assets/pump1/snapshots/<latest>.json` values against
   the device display before trusting any threshold.

## 5. Go-live checklist

Same as every connector: the
[5-minute verification checklist](../../deploy/README.md#5-verification-checklist-5-minutes-before-go-live),
a strong `hmi_pin`, TLS before any exposure beyond localhost. For secured OPC
UA also verify after a service restart that the trust chain still holds —
certificate expiry is a silent future outage; note the expiry date in your
commissioning record.