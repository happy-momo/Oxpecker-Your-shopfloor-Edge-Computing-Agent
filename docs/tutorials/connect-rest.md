# Connect a REST/HTTP data endpoint

From a running demo to a live HTTP endpoint — the pull contract, response
envelopes, field mapping, and header-based auth. Useful for historian APIs,
gateway boxes, and anything that already exposes JSON over HTTP.

中文版：[接入 REST/HTTP 数据端点](connect-rest.zh-CN.md) ·
[Back to README](../../README.md) · [Troubleshooting](../troubleshooting.md)

---

## 0. The pull contract

Unlike MQTT/OPC UA (buffered push), REST is a **range pull**: every tick the
connector requests exactly the analysis window and the server answers with
the samples in it:

```
GET {url}?start={iso8601}&end={iso8601}
→ [ {"ts": "2026-12-23T08:00:00+00:00", "temp": 63.2, "vibration": 2.1}, ... ]
```

The response must be a **JSON array of objects** — an error page or an
unwrapped envelope object is a contract violation and the window fails
honestly instead of iterating dict keys as "samples". Because the server
re-answers any range, the default `window_assembly: "legacy"` is fine here;
`watermark` also works.

## 1. Point the source at your endpoint

```jsonc
{
  "sources": [
    {
      "kind": "rest",
      "asset_id": "pump1",
      "url": "http://192.168.10.30:8090/api/assets/pump1/samples",
      "params": {
        "timeout_s": 20,
        "start_param": "start",        // query parameter names your API uses
        "end_param": "end",
        "response_path": "data",       // envelope: {"data": [...]} → "data"
        "timestamp_field": "ts",       // per-sample time field
        "field_map": {                 // metric key -> response field
          "temperature": "temp_c",
          "vibration": "vib_rms"
        }
      }
    }
  ]
}
```

- `start_param` / `end_param` adapt to APIs that use `from`/`to`,
  `begin`/`finish`, etc. Values are always ISO 8601 with timezone.
- `response_path` walks a dotted path into an envelope
  (`"result.rows"` for `{"result": {"rows": [...]}}`).
- Without `field_map`, every non-timestamp field is taken as a metric —
  fine for clean APIs, risky for verbose ones. Map explicitly.
- `field_map` keys must equal the metric `key`s in the asset definition.

## 2. Verify the contract with curl first

Before touching configuration, prove the endpoint honors the contract:

```bash
curl -s "http://192.168.10.30:8090/api/assets/pump1/samples?start=2026-12-23T08:00:00%2B00:00&end=2026-12-23T08:01:00%2B00:00"
```

Check four things: it returns an array (or your known envelope); timestamps
parse and carry a timezone; the values match the device's engineering units;
and an **empty range returns `[]`**, not a 404 or an error object — empty
windows must look empty, not broken.

## 3. Auth headers via the vault

Credentials are passed as request headers, allowlisted to
`Authorization`, `X-API-Key`, `Accept`, `Content-Type`. Store them in the
encrypted vault (HMI credential editor) and reference the entry with
`credential_id` — values never appear in config JSON, API responses, or logs.

Example vault content for a bearer token: `{"Authorization": "Bearer <token>"}`.
The vault requires `OXPECKER_CREDENTIAL_KEY`; without it credential storage is
locked (fail-closed).

Note: redirects are not followed (`allow_redirects=False`) — point `url` at
the final endpoint, not at a redirector.

## 4. Verify the first snapshots

1. **Connection test** in the editor issues a real bounded request.
2. Save, restart (or apply at runtime), wait one `monitor_interval_s`.
3. Asset detail: charts move. Coverage reflects what the API actually returns
   for the window — if the endpoint aggregates to 1 point/minute while
   `sample_freq_s: 1`, expect coverage ≈ 0.017 and a `partial` verdict. Align
   `sample_freq_s` with the API's real resolution.
4. Compare `workspace/assets/pump1/snapshots/<latest>.json` against a manual
   curl of the same window.

## 5. Go-live checklist

The [5-minute verification checklist](../../deploy/README.md#5-verification-checklist-5-minutes-before-go-live),
a strong `hmi_pin`, TLS beyond localhost. REST-specific: kill the endpoint for
a minute — requests must fail within `timeout_s` (never hang the tick), the
asset degrades with an audited reason, and recovers when the endpoint returns.
See [REST troubleshooting](../troubleshooting.md#rest-empty-windows-despite-a-working-endpoint--rest-空窗)
for the empty-window checklist.