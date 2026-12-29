"""Central error-message table + OxError — stable machine codes with English text.

Every user/operator-visible error message raised or returned by the backend
lives in ``_MSG`` keyed by a stable dotted code. ``OxError`` subclasses
``ValueError`` so existing ``except ValueError`` chains (connector
validation, ``_validate_asset``) and ``pytest.raises(ValueError)`` keep
working unchanged; ``str(exc)`` renders the English template.

The matching response shell lives in ``server/schemas.py``: ``fail()``
accepts an optional ``code`` that lands in the JSON envelope so the HMI can
localize by code and fall back to the English text when the code is unknown.

INTENTIONALLY Chinese (do NOT translate — see also the grep audit in
``docs/``): knowledge produced by the learn loop must stay Simplified
Chinese (``learn/learner.py`` prompt contract); demo seed content
(``server/demo.py``, ``llm/mock.py``); eval question templates
(``eval/sampler.py`` — the question IS the user's voice, flipping it would
break eval comparability); the ``【告警处理】`` machine-feedback prefix
(``server/router_runlog.py`` — it is DATA fed to the learn evidence block,
not an API error); evidence-block headers for the learn pipeline
(``learn/validator.py``, ``core/numeric_evidence.py`` — the learn prompt
contract is Chinese while QA/report prompts follow the user's language).
"""

from __future__ import annotations

from typing import Any


def safe_error_params(exc: BaseException) -> dict[str, int | str]:
    """Return the small, non-secret values carried by a connector error.

    Formatting data never becomes a general-purpose response field: URLs,
    response bodies and credentials must not travel back to the HMI by this
    path. The numeric HTTP status is safe and actionable for REST failures;
    the Modbus area coordinates are operator-supplied scan input (a fixed
    enum plus a range-checked address), not provider data.
    """
    if isinstance(exc, OxError) and exc.code in {"disc_rest_auth", "disc_rest_http"}:
        status = exc.status
        if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599:
            return {"status": status}
    if isinstance(exc, OxError) and exc.code in {
            "disc_modbus_area_read", "disc_modbus_area_error",
            "disc_modbus_area_incomplete"}:
        area, start = exc.fmt.get("area"), exc.fmt.get("start")
        if area in {"holding_registers", "input_registers", "coils", "discrete_inputs"} \
                and isinstance(start, int) and not isinstance(start, bool) \
                and 0 <= start <= 65535:
            return {"area": area, "start": start}
    return {}


def safe_error_text(exc: BaseException) -> str:
    """Operator-facing one-liner that never echoes a raw exception message.

    OxError renders its curated English template (safe by construction);
    any other exception reduces to its type name — arbitrary provider text
    can embed URLs, credentials or response bodies.
    """
    if isinstance(exc, OxError):
        return str(exc)
    return f"Connector raised {type(exc).__name__}"

_MSG: dict[str, str] = {
    # ---- ingest connectors ------------------------------------------------
    "ingest_poll_interval": "{cls} poll interval must be between 0.1 and 3600 seconds",
    "ingest_timeout_range": "{cls} connection timeout must be between 1 and 30 seconds",
    "ingest_mqtt_url_invalid": "MQTT URL must be a valid mqtt:// or mqtts:// URL",
    "ingest_mqtt_url_port": "MQTT URL port is invalid",
    "ingest_mqtt_url_parts": "MQTT URL must not contain credentials, path, query or fragment",
    "ingest_mqtt_metadata": "MQTT URL must not point at a cloud metadata service",
    "ingest_mqtt_link_local": "MQTT URL must not use link-local, unspecified or multicast addresses",
    "ingest_mqtt_topic_empty": "MQTT topic must not be empty",
    "ingest_mqtt_cred_format": "MQTT credentials must use the username/password form",
    "ingest_mqtt_creds_both": "MQTT username and password must both be set or both be empty",
    "ingest_modbus_url_invalid": "Modbus URL must be a valid modbus:// URL",
    "ingest_modbus_url_port": "Modbus URL port is invalid",
    "ingest_modbus_url_parts": "Modbus URL must not contain credentials, path, query or fragment",
    "ingest_modbus_metadata": "Modbus URL must not point at a cloud metadata service",
    "ingest_modbus_link_local": "Modbus URL must not use link-local, unspecified or multicast addresses",
    "ingest_modbus_no_creds": "Modbus TCP does not support connection credentials",
    "ingest_modbus_unsupported_params": "Modbus configuration contains unsupported parameters",
    "ingest_modbus_unit_id": "Modbus Unit ID must be between 0 and 255",
    "ingest_modbus_register_map_empty": "Modbus register map must not be empty",
    "register_map_key_invalid": "Modbus register map contains an invalid metric key",
    "modbus_number_finite": "Modbus {name} must be a finite number",
    "modbus_register_config": "Modbus metric {metric} register configuration must be an object",
    "modbus_register_param": "Modbus metric {metric} contains unsupported register parameters",
    "modbus_function_area": "Modbus metric {metric} function area is invalid",
    "modbus_address_range": "Modbus metric {metric} address must be between 0 and 65535",
    "modbus_datatype": "Modbus metric {metric} data type is invalid",
    "modbus_coil_bool": "Modbus metric {metric} coil data type must be bool",
    "modbus_register_datatype": "Modbus metric {metric} register data type is invalid",
    "modbus_word_order": "Modbus metric {metric} word order must be big or little",
    "modbus_span": "Modbus metric {metric} address range exceeds the register space",
    "modbus_single_reg_word_order": "Modbus metric {metric} single-register data must not set word order",
    "modbus_timeout_range": "Modbus connection timeout must be between 1 and 30 seconds",
    "modbus_frozen_after_range": "Modbus frozen_after_s must be 0 (off) or between 1 and 3600 seconds",
    "modbus_scale_name": "scale",
    "modbus_offset_name": "offset",
    "ingest_opcua_url_invalid": "OPC UA URL must be a valid opc.tcp:// URL",
    "ingest_opcua_url_parts": "OPC UA URL must not contain credentials, query or fragment",
    "ingest_opcua_url_port": "OPC UA URL port is invalid",
    "ingest_opcua_metadata": "OPC UA URL must not point at a cloud metadata service",
    "ingest_opcua_link_local": "OPC UA URL must not use link-local, unspecified or multicast addresses",
    "ingest_opcua_node_map_empty": "OPC UA node map must not be empty",
    "ingest_opcua_node_map_type": "OPC UA node map must map metric keys to NodeId strings",
    "ingest_opcua_nodeid_format": "OPC UA NodeId format is invalid",
    "ingest_opcua_poll_interval": "OPC UA poll interval must be between 0.1 and 3600 seconds",
    "ingest_opcua_timeout_range": "OPC UA connection timeout must be between 1 and 30 seconds",
    "ingest_opcua_security_mode": "OPC UA security mode is invalid",
    "ingest_opcua_no_security_certs": "OPC UA security mode None must not configure certificate paths",
    "ingest_opcua_secure_needs_certs": "OPC UA secure connections require client certificate, private key and trusted server certificate",
    "ingest_opcua_cert_path": "OPC UA certificate paths must point to existing readable files",
    "ingest_opcua_cert_empty": "OPC UA certificate and key files must not be empty",
    "ingest_opcua_private_key": "OPC UA client private key is not readable",
    "ingest_opcua_cred_type": "OPC UA credential type is invalid",
    "ingest_opcua_creds_both": "OPC UA username and password must both be set or both be empty",
    "ingest_opcua_sign_required": "OPC UA username/password auth requires Sign or SignAndEncrypt security",
    "disc_scan_timeout_range": "Scan connection timeout must be between 1 and 30 seconds",
    "disc_points_limit": "Point limit must be a positive integer",
    "disc_opcua_secure_needs_certs": "OPC UA secure connections require client certificate, private key and trusted server certificate",
    "disc_opcua_security_mode": "OPC UA security mode is invalid",
    "disc_modbus_area_empty": "Modbus scan area must not be empty",
    "disc_modbus_area_object": "Modbus scan area must be an object",
    "disc_modbus_area_function": "Modbus scan area function area is invalid",
    "disc_modbus_area_start": "Modbus scan area start address must be between 0 and 65535",
    "disc_modbus_area_length": "Modbus scan area length must be a positive integer",
    "disc_modbus_area_cap": "Modbus scan area length exceeds the single-read cap ({cap})",
    "disc_modbus_area_span": "Modbus scan area exceeds the register space",
    "disc_modbus_register_total": "Modbus scan register total exceeds the cap (2000)",
    "disc_modbus_connect": "Modbus TCP device is unreachable; check the address, port and network",
    "disc_modbus_timeout": "Modbus TCP connection timed out; check the device, port and timeout",
    "disc_modbus_no_data": "No Modbus data read during the test; check the register map, unit ID and device state",
    "disc_modbus_area_read": "Modbus area {area}@{start} read failed; check the function area, start address and device state",
    "disc_modbus_area_error": "Modbus area {area}@{start} read returned an error",
    "disc_modbus_area_incomplete": "Modbus area {area}@{start} response incomplete",
    "disc_mqtt_observe_finite": "MQTT observe duration must be a finite number",
    "disc_mqtt_observe_range": "MQTT observe duration must be between {lo:g} and {hi:g} seconds",
    "disc_mqtt_connect": "MQTT broker is unreachable; check the address, port and network",
    "disc_mqtt_timeout": "MQTT broker connection timed out; check the address, port and timeout",
    "disc_mqtt_auth": "MQTT broker rejected the connection; check the username/password or the broker access policy",
    "disc_mqtt_tls": "MQTT TLS handshake failed; check the mqtts certificate trust and the port",
    "disc_mqtt_no_data": "No MQTT message received during the test; check the topic filter and that the device is publishing",
    "disc_mqtt_payload": "MQTT subscription received an invalid JSON telemetry message; check timestamp_field / response_path and the payload format",
    "disc_opcua_no_data": "No OPC UA data read during the test; check the node map and server state",
    "disc_rest_request": "REST sample request failed; check the connection and response contract",
    "disc_rest_timeout": "REST sample request timed out; check the endpoint, port and timeout",
    "disc_rest_connect": "REST endpoint is unreachable; check the address, port and network",
    "disc_rest_auth": "REST endpoint rejected the credential (HTTP {status}); check the authentication header",
    "disc_rest_not_found": "REST sample endpoint was not found (HTTP 404); check the URL path",
    "disc_rest_http": "REST sample endpoint returned HTTP {status}; check the service and try again",
    "disc_rest_redirect": "REST sample endpoint returned a redirect; configure the final URL because redirects are not followed",
    "disc_rest_json": "REST sample response must be a JSON object or array",
    "disc_rest_no_records": "REST sample contains no non-empty object-array record set; check response_path or the time parameters",
    "disc_rest_no_numeric": "REST sample contains no finite numeric fields to map; check the endpoint or response_path",
    "disc_rest_no_timestamp": "REST sample has no parseable timestamp field; configure timestamp_field manually",
    "disc_json_depth": "JSON payload exceeds the discovery nesting or field cap",

    # ---- alert acknowledgement --------------------------------------------
    "ack_operator_required": "Operator signature is required to acknowledge alerts",

    # ---- configuration API ------------------------------------------------
    "cfg_asset_id_invalid": "Asset ID may only contain letters, digits, underscores and hyphens, and must start with a letter or digit",
    "cfg_asset_id_length": "Asset ID must be at most 64 characters",
    "cfg_asset_id_required": "Asset ID is required",
    "cfg_asset_id_mismatch": "URL asset ID does not match the configuration body",
    "cfg_asset_exists": "Asset ID already exists",
    "cfg_asset_name_required": "Asset name is required",
    "cfg_unknown_asset": "Unknown asset",
    "cfg_metric_required": "At least one metric is required",
    "cfg_metric_key_invalid": "Metric key invalid: {key}",
    "cfg_metric_key_length": "Metric key must be at most 32 characters",
    "cfg_metric_key_dup": "Metric key duplicated: {key}",
    "cfg_metric_sample_req": "Metric {key} sample requirements are invalid",
    "cfg_metric_unit": "Metric {metric} unit must not be empty",
    "cfg_metric_desc_length": "Metric {metric} description must be at most 200 characters",
    "cfg_metric_threshold_finite": "Metric {metric} threshold values must be finite numbers",
    "cfg_metric_threshold_order": "Metric {metric} {band} band bounds are inverted (min > max)",
    "cfg_metric_band_overlap": "Metric {metric} critical band overlaps the warn band",
    "cfg_metric_norm_overlap": "Metric {metric} critical band intersects the normal band",
    "cfg_metric_persist": "Metric {metric} persist must be an integer between 1 and 60",
    "cfg_metric_min_samples": "Metric {metric} min_samples must be a positive integer",
    "cfg_window_s_range": "Analysis window must be between 1 and 86400 seconds",
    "cfg_sample_freq_s": "Sample frequency must be between 0.1 and 60 samples per second",
    "cfg_sample_freq_s_invalid": "Sample frequency must be a finite number greater than 0",
    "cfg_poll_interval_s": "Poll interval must be a finite number greater than 0",
    "cfg_scenario_notes": "Scenario notes must be a list of strings, at most 10 notes of 200 characters each",
    "cfg_downtime": "Downtime windows must be HH:MM-HH:MM ranges inside one day",
    "cfg_source_kind": "Source kind must be one of rest/mqtt/opcua/modbus",
    "cfg_source_kind_not_enabled": "{kind} is not wired up yet and cannot be enabled",
    "cfg_source_dup": "Each asset has at most one source",
    "cfg_source_url_required": "Source URL is required",
    "cfg_source_url_scheme": "Source URL must start with {prefix}",
    "cfg_source_url_port": "Source URL port is invalid",
    "cfg_source_metadata": "Source URL must not point at a cloud metadata service",
    "cfg_source_link_local": "Source URL must not use link-local, unspecified or multicast addresses",
    "cfg_source_unsupported_params_named": "{kind} configuration contains unsupported parameters: {params}",
    "cfg_source_timeout_range": "Connection timeout must be between 1 and 30 seconds",
    "cfg_source_qos": "MQTT QoS must be 0, 1 or 2",
    "cfg_source_timestamp_field": "Source timestamp_field must be a string",
    "cfg_source_response_path": "Source response_path must be a string",
    "cfg_source_start_end_param": "REST start_param/end_param must be strings",
    "cfg_source_unsupported_params": "Source contains unsupported parameters",
    "cfg_source_poll_interval_dead": "poll_interval_s is stored as-is but unused by this connector kind",
    "cfg_rest_url_invalid": "REST URL must be a valid HTTP or HTTPS URL",
    "cfg_rest_url_parts": "REST URL must not contain username, password or fragment",
    "cfg_rest_paths_invalid": "REST timestamp_field and response_path must be strings",
    "cfg_rest_paths_empty_segment": "REST configured object paths must not contain empty segments",
    "cfg_rest_url_credentials": "REST URL must not carry credentials in query parameters; use backend credential configuration instead",
    "cfg_rest_start_end": "REST start and end time parameters must be non-empty and different",
    "cfg_field_map_object": "{kind} metric field map must be an object",
    "cfg_field_map_unknown_metrics": "{kind} field map references unconfigured metrics: {params}",
    "cfg_field_map_empty_field": "{kind} source field names must not be empty",
    "cfg_mqtt_topic_invalid": "MQTT topic must be a valid non-empty topic filter",
    "cfg_mqtt_topic_wildcard": "MQTT topic '+' and '#' must occupy a whole topic level, and '#' only as the last level",
    "cfg_mqtt_paths_invalid": "MQTT timestamp field and response path are invalid",
    "cfg_mqtt_paths_empty_segment": "MQTT timestamp field and response path must not contain empty path segments",
    "cfg_mqtt_field_path_empty_segment": "MQTT source field paths must not contain empty path segments",
    "cfg_opcua_nodeid_empty": "OPC UA NodeId must not be empty",
    "cfg_source_topic": "Source topic is required for MQTT sources",
    "cfg_source_field_map": "REST field map must map every configured metric key",
    "cfg_source_node_map": "OPC UA node map must specify one NodeId per configured metric",
    "cfg_source_register_map": "Modbus register map must map every configured metric key",
    "cfg_credential_id_format": "Credential ID may only contain letters, digits, underscores and hyphens",
    "cfg_credential_id_length": "Credential ID must be at most 64 characters",
    "cfg_credential_id_exists": "Credential ID already exists",
    "cfg_credential_id_bound": "Bound credentials cannot be overwritten; create a new credential and update the asset",
    "cfg_credential_not_found": "Credential not found",
    "cfg_credential_headers": "Credential headers must map names to string values, at most 16 headers",
    "cfg_credential_header_name": "Credential header name is invalid",
    "cfg_credential_username": "Credential username must be a non-empty string",
    "cfg_credential_password": "Credential password must be a string",
    "cfg_credential_private_key_pass": "Credential private-key passphrase must be a string",
    "cfg_credential_kind_mismatch": "Credential kind does not match the source kind",
    "cfg_credential_not_in_edit": "Credential not part of this edit",
    "cfg_credential_unsupported_kind": "Credential kind is not supported for this source",
    "cfg_credential_non_header_rest": "REST connectors only accept header credentials (authorization / x-api-key)",
    "cfg_credential_url_credentials": "REST sources must not embed credentials in the URL",
    "cred_mixed_forms": "REST header credentials and protocol username/password cannot be submitted together",
    "cred_header_unsupported": "Unsupported auth header: {name}",
    "cred_value_invalid": "Auth value must not be empty, contain line breaks, or exceed 4096 characters",
    "cred_pair_required": "Username and password must be provided together and must not be empty",
    "cred_empty": "Provide REST auth headers, MQTT/OPC UA username/password, or a private-key passphrase",
    "cred_in_use": "Credential is still referenced by an asset; it cannot be deleted",
    "cfg_test_window": "Test window must be between 5 and 300 seconds",
    "cfg_config_changed": "Configuration has changed; re-download the backup before confirming deletion",
    "cfg_backup_missing": "Backup file is missing or unreadable",
    "cfg_backup_stale": "Backup is stale; re-download before confirming",
    "cfg_audit_write_failed": "Configuration saved, but the audit record write failed",
    "cfg_audit_asset_created": "asset created",
    "cfg_audit_asset_updated": "asset updated",
    "cfg_audit_asset_removed": "asset removed; history retained",
    "cfg_connector_test_name": "connector test",

    # ---- notification channels (outbound alert webhooks, v0.11) ------------
    "notify_id_invalid": "Notification channel ID must be 1-64 chars of letters, digits, '_' or '-' starting alphanumeric",
    "notify_name_required": "Notification channel name is required",
    "notify_id_exists": "Notification channel ID already exists",
    "notify_unknown_channel": "Notification channel not found",
    "notify_min_level": "min_level must be warn or critical",
    "notify_subject_invalid": "subjects entries must be warn, critical, offline or stale",
    "notify_timeout_range": "Notification timeout must be between 1 and 30 seconds",
    "notify_cooldown_range": "Notification cooldown must be between 0 and 86400 seconds",
    "notify_template_size": "Notification template must not exceed 8192 characters",
    "notify_template_placeholder": "Notification template contains unsupported placeholder: {name}",
    "notify_template_json": "Rendered notification template is not valid JSON",
    "notify_url_invalid": "Webhook URL must be a valid http:// or https:// URL",
    "notify_url_required": "Webhook URL is required for a new channel",
    "notify_url_parts": "Webhook URL must not contain embedded credentials or a fragment",
    "notify_url_target": "Webhook URL must not use link-local, unspecified or multicast addresses",
    "notify_header_invalid": "Webhook header names/values must be non-empty single-line strings (≤4096 chars)",
    "notify_secret_missing": "Notification channel has no webhook URL configured",
    "notify_assets_unknown": "Notification channel references unknown assets: {ids}",

    # ---- workspace knowledge backup / restore (W3) -------------------------
    "knowledge_format_invalid": "Not an Oxpecker knowledge backup bundle",
    "knowledge_version_unsupported": "Unsupported knowledge backup version",
    "knowledge_assets_empty": "Knowledge backup contains no assets",
    "knowledge_asset_id_invalid": "Knowledge backup carries an invalid asset id: {ids}",
    "knowledge_asset_unknown": "Knowledge backup references assets not in this configuration: {ids}",
    "knowledge_asset_invalid": "Knowledge backup asset record is malformed: {ids}",
    "knowledge_field_invalid": "Knowledge backup field is malformed or oversized: {ids}",
    "knowledge_mode_invalid": "Restore mode must be replace or merge",
    "knowledge_body_invalid": "Request body must be a knowledge backup JSON bundle",

    # ---- discovery / scan API ---------------------------------------------
    "disc_protocol_unsupported": "Unsupported protocol for scanning",
    "disc_scan_expired": "Scan session expired",
    "disc_scan_not_found": "Scan session not found",
    "disc_scan_running": "A scan is already running for this asset",
    "disc_intent_required": "Describe the device in one sentence (e.g. 'this is the main motor of kiln #2')",
    "disc_points_required": "Provide a scan token or a point list",
    "disc_intent_length": "Description must be at most 200 characters",
    "disc_protocol_required": "Protocol is required",
    "disc_target_required": "Target address is required",
    "disc_target_url": "Target must be a valid URL",
    "disc_llm_unavailable": "Model unavailable: {reason}",
    "disc_llm_provider_failed": "Provider call failed: {reason}",
    "disc_llm_unparseable": "Model returned no parseable suggestion structure",
    "disc_llm_invalid_payload": "Model suggestion list missing or invalid",

    # ---- tasks (SSE) --------------------------------------------------------
    "task_timeout": "Task timed out after {limit} s and was cancelled",
    "task_recovered_after_restart": "The server restarted before the task finished; the result is unknown. Please trigger it again",

    # ---- QA deterministic copy ----------------------------------------------
    "qa_no_data": "No data to assess: the asset has no valid snapshot ({reason}).",
    "qa_degraded_prefix": "[confidence: low: {reason}]",

    # ---- triage card ----------------------------------------------------------
    "triage_degraded_note": "Model interpretation unavailable; the deterministic facts above remain valid. Read the ranked candidates and chronic facts directly.",

    # ---- scheduler warnings (warnings: list[str], no code) ------------------
    "warn_prev_connector_close": "Previous connector failed to close cleanly; restart the service to confirm the connection is released",
    "warn_connector_close": "Connector failed to close cleanly; restart the service to confirm the connection is released",

    # ---- app.py write guards -------------------------------------------------
    "http_pin_required_configuration": "Device and connector configuration requires the HMI PIN to be enabled",
    "http_pin_required_scan": "Network scan requires the HMI PIN (or access from the host itself)",
    "http_pin_required_write": "Write operations without the HMI PIN are limited to loopback-bound local access; reverse-proxy topologies must set hmi_pin",
    "http_unauthorized": "unauthorized",
    "http_session_revoked": "this session was revoked (PIN changed or signed out); reload and sign in again",
    "http_demo_cross_origin": "cross-origin writes are disabled in demo mode",
    "http_rate_limited": "too many attempts; try again later",
    "http_bad_pin": "bad pin",
    "auth_pin_disabled": "the access PIN is not enabled on this server",
    "auth_current_pin_wrong": "current PIN is incorrect",
    "auth_new_pin_weak": "new PIN must be at least 8 characters",
    "auth_new_pin_same": "new PIN must differ from the current PIN",
    "auth_config_unavailable": "configuration file is unavailable; PIN change is disabled",
    "http_not_found": "not found",
}


class OxError(ValueError):
    """ValueError carrying a stable machine code; ``str()`` renders English.

    Subclassing ValueError keeps every existing ``except ValueError`` chain
    (connector validation, ``_validate_asset``) and
    ``pytest.raises(ValueError, ...)`` working unchanged.
    """

    def __init__(self, code: str, /, **fmt: Any) -> None:
        self.code = code
        self.status = fmt.get("status")
        # Curated interpolation data — safe_error_params reads only this dict
        # and re-validates every value against its allowlist.
        self.fmt = dict(fmt)
        try:
            tpl = _MSG[code]
        except KeyError as exc:  # a typo'd code should fail loudly at the raise site
            raise KeyError(f"unknown OxError code: {code!r}") from exc
        super().__init__(tpl.format(**fmt) if fmt else tpl)
