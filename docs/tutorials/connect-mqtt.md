# Connect an MQTT telemetry stream

From a running demo to a live broker subscription — topic and payload mapping,
credentials, and why `window_assembly: "watermark"` is not optional for MQTT.

中文版：[接入 MQTT 遥测流](connect-mqtt.zh-CN.md) ·
[Back to README](../../README.md) · [Troubleshooting](../troubleshooting.md)

---

## 0. Prerequisites

Work through [Connect your first device](connect-your-first-device.md) sections
0–1 first. MQTT is a **push** protocol: the connector subscribes and buffers
messages between scheduler pulls; each pull drains the buffer (destructive
read). That single fact drives most of this tutorial.

## 1. Point the source at your broker

```jsonc
{
  "window_assembly": "watermark",          // REQUIRED for MQTT — see section 3
  "sources": [
    {
      "kind": "mqtt",
      "asset_id": "pump1",
      "url": "mqtt://192.168.10.5:1883",   // broker only — no user/pass/path in URL
      "topic": "plant/line1/pump1/telemetry",
      "params": {
        "qos": 1,
        "timeout_s": 10,
        "timestamp_field": "ts",           // dotted paths allowed: "meta.ts"
        "response_path": "",               // e.g. "data" if payload is an envelope
        "field_map": {                     // metric key -> payload field
          "temperature": "temp_c",
          "vibration": "vib_rms"
        }
      }
    }
  ]
}
```

- URL is broker address only (`mqtt://` or `mqtts://`; default ports
  1883/8883). Credentials in the URL are rejected — use the vault (section 4).
- Each message must be a **JSON object**. `timestamp_field` names the sample
  time (ISO 8601 or epoch); `response_path` selects a nested record inside an
  envelope payload; `field_map` keys must equal the metric `key`s. Without a
  `field_map`, every non-timestamp field is taken as a metric.
- Wildcard topics (`plant/line1/+/telemetry`) work, but one source feeds one
  asset — prefer one topic per asset so samples never mix machines.

## 2. Check what the device actually publishes

Before writing the mapping, look at real payloads:

```bash
mosquitto_sub -h 192.168.10.5 -t 'plant/line1/pump1/#' -v
```

or use the HMI **Scan** (kind `mqtt`): it observes matching topics for a
bounded time and lists discovered fields. Then **Suggest → Confirm** the
mapping in the editor — suggestions are never auto-written.

Common payload traps: timestamps in milliseconds vs seconds, an envelope like
`{"device": ..., "data": {...}}` (set `response_path: "data"` and
`timestamp_field: "data.ts"`), and numeric values sent as strings.

## 3. Why watermark assembly is required

The scheduler pulls every `monitor_interval_s`; the analysis window is
`window_s` long. With the legacy assembly and interval < window, consecutive
pulls request overlapping ranges — but an MQTT pull **drains** the buffer, so
the first pull consumes the samples and the second finds them gone: measured
coverage collapses to roughly interval/window.

`"window_assembly": "watermark"` pulls only `[last_pull_end, now)` and
assembles the analysis window in the scheduler, so every sample lands in
exactly one window. This is a config-level switch — set it once, top-level.

Also know the honest limit: **disconnect backfill is not guaranteed**. While
the broker connection is down, messages published with QoS 0 are lost; the
connector reconnects with exponential backoff (1 s → 30 s cap). Gaps show up
as reduced coverage / `partial`, never as fabricated data. If the gap matters,
raise QoS on both publisher and subscription and enable persistent sessions
on the broker.

## 4. Credentials and TLS

Username/password go into the encrypted vault, referenced by `credential_id`
(the HMI credential editor writes this for you). Both must be set together;
the vault needs `OXPECKER_CREDENTIAL_KEY` (the one-command installer generates
it). For TLS use `mqtts://` — the broker certificate must chain to a CA the
host trusts (system store).

## 5. Verify the first snapshots

1. **Connection test** in the editor exercises the real subscription.
2. Save, restart (or apply at runtime), wait one `monitor_interval_s`.
3. Asset detail: charts move; coverage near 1.0 when the publish rate matches
   `sample_freq_s`. A publisher at 0.2 Hz against `sample_freq_s: 1` yields
   coverage 0.2 and a `partial` verdict — fix the expectation, not the gate.
4. Compare `workspace/assets/pump1/snapshots/<latest>.json` against a raw
   `mosquitto_sub` capture.

## 6. Go-live checklist

The [5-minute verification checklist](../../deploy/README.md#5-verification-checklist-5-minutes-before-go-live),
a strong `hmi_pin`, TLS beyond localhost. MQTT-specific: unplug the broker for
a minute and confirm the asset degrades to `partial`/`offline` with an audited
reason — then recovers cleanly when the broker returns.