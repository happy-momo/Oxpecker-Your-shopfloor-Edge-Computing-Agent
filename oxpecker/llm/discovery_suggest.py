"""LLM-assisted metric mapping suggestions for discovered points.

Deterministic pre-filtering ranks points by relevance to common industrial
metric keywords (path tokens + the user's intent tokens), then a compact
candidate list goes to the LLM via the existing gateway. The LLM's reply is
validated fail-closed: every suggestion must reference a *scanned* ref and a
metric key that passes the production regex — hallucinated entries are
dropped and honestly counted, never silently kept.
"""

from __future__ import annotations

import re
from typing import Any

from ..config.model import ModelRole
from ..errors import _MSG

# Same contract as router_configuration._METRIC_KEY
_METRIC_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")

# Common industrial metric vocabulary, English + Chinese, for the
# deterministic relevance pre-filter. Keys map to synonym lists used to
# score point paths before anything reaches the LLM.
_KEYWORD_SYNONYMS: dict[str, tuple[str, ...]] = {
    "temp": ("temp", "temperature", "温度", "温", "celsius"),
    "vibration": ("vibration", "vib", "振", "振动", "velocity"),
    "rpm": ("rpm", "speed", "转速", "转", "frequency"),
    "pressure": ("pressure", "press", "压", "压力", "bar", "pa"),
    "current": ("current", "amp", "电流", "安培", "a"),
    "voltage": ("voltage", "volt", "电压", "v"),
    "power": ("power", "kw", "功率"),
    "flow": ("flow", "流量"),
    "level": ("level", "液位", "料位"),
    "humidity": ("humidity", "湿度"),
    "torque": ("torque", "扭矩", "转矩"),
    "load": ("load", "负载", "载荷"),
}

_MAX_LLM_POINTS = 150
_MAX_SUGGESTIONS = 60


def _tokens(text: str) -> list[str]:
    """Split a path / intent into lowercase tokens on separators and camelCase."""
    if not text:
        return []
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [token for token in re.split(r"[/_.\s\-:;,\[\]()]+", spaced.lower())
            if token]


def score_point(point: dict[str, Any] | Any, intent: str = "") -> int:
    """Deterministic relevance score: keyword hits in path + intent token hits."""
    path = getattr(point, "path", None)
    if path is None and isinstance(point, dict):
        path = point.get("path")
    evidence = getattr(point, "evidence", None)
    if evidence is None and isinstance(point, dict):
        evidence = point.get("evidence")
    display = str(evidence.get("display_name", "")) if isinstance(evidence, dict) else ""
    haystack = f"{path} {display}".lower()
    score = 0
    for synonyms in _KEYWORD_SYNONYMS.values():
        if any(syn.lower() in haystack for syn in synonyms):
            score += 2
    intent_tokens = set(_tokens(intent))
    if intent_tokens:
        point_tokens = set(_tokens(path)) | set(_tokens(display))
        score += 2 * len(intent_tokens & point_tokens)
    return score


def select_candidates(points: list[Any], intent: str = "",
                      limit: int = _MAX_LLM_POINTS) -> list[Any]:
    """Top-N points by score (ties keep scan order) for the LLM prompt."""
    if len(points) <= limit:
        return list(points)
    ranked = sorted(
        enumerate(points),
        key=lambda pair: (-score_point(pair[1], intent), pair[0]),
    )
    return [points[index] for index, _ in ranked[:limit]]


_SYSTEM_PROMPT = """You are an industrial telemetry mapping assistant. You receive
a NUMBERED list of discovered points from a data source scan (each with an
index id, a native reference, a human-readable path, a value type, a current
value and — when the protocol exposes it — an engineering unit) plus the
operator's description of the physical asset. Recommend which points should
become monitoring metrics.

Rules:
- Output ONLY a JSON object, no prose, no markdown fences.
- Suggest at most the clearly relevant points; do NOT pad with weak guesses.
- id: the integer index of the chosen point, copied EXACTLY from the input
  list (the [#N] prefix). This is how your choice is resolved — an id that
  is not in the list is discarded.
- metric_key: short snake_case English identifier such as "temp" or
  "motor_current" — starts with a letter, only letters/digits/_/-.
- unit: copy the unit= field when present (it comes from the device itself);
  otherwise infer from the path, or "" when unknown.
- description: one short Chinese phrase naming the physical quantity.
- confidence: 0..1 float, your honest certainty.
- reason: one short Chinese clause explaining the evidence.
"""

_PROMPT_TEMPLATE = """Asset context (operator's description): {intent}

Discovered points ({count}):
{points}

Recommend metric mappings as JSON (id = the [#N] index of the point):
{{"suggestions": [{{"id": 1, "metric_key": "...", "unit": "...", "description": "...", "confidence": 0.0, "reason": "..."}}]}}
"""


def _point_unit(data: dict[str, Any]) -> str:
    evidence = data.get("evidence")
    if isinstance(evidence, dict):
        unit = evidence.get("engineering_unit")
        if isinstance(unit, str):
            return unit.strip()
    return ""


def _point_line(index: int, point: Any) -> str:
    data = point.to_dict() if hasattr(point, "to_dict") else dict(point)
    value = data.get("current_value")
    value_repr = repr(value)
    if len(value_repr) > 80:
        value_repr = value_repr[:80] + "..."
    unit = _point_unit(data)
    unit_part = f" | unit={unit}" if unit else ""
    return (f"[#{index}] ref={data.get('ref')} | path={data.get('path')} | "
            f"type={data.get('value_type')} | value={value_repr}{unit_part}")


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:200]


def _clean_unit(value: Any) -> str:
    return _clean_text(value)[:32]


def _clean_confidence(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not 0.0 <= number <= 1.0:
        return 0.0
    return number


def validate_suggestion(raw: Any, known_refs: set[str],
                        ref_by_id: dict[int, str] | None = None) -> dict[str, Any] | None:
    """Fail-closed validation of one LLM suggestion entry.

    The model answers with the candidate's integer ``id`` (small models
    hallucinate long NodeId strings far more often than list indices); the
    id is resolved back to the scanned ref deterministically. A literal
    ``ref`` is still accepted for compatibility, but must be a scanned ref.
    Returns the cleaned suggestion dict, or None when the entry references
    an unknown id/ref (hallucinated) or an illegal metric key.
    """
    if not isinstance(raw, dict):
        return None
    ref: Any = None
    raw_id = raw.get("id")
    if ref_by_id is not None and isinstance(raw_id, int) \
            and not isinstance(raw_id, bool):
        ref = ref_by_id.get(raw_id)
    if ref is None:
        ref = raw.get("ref")
    if isinstance(ref, str):
        # observed small-model failure: the whole input line is echoed back
        # as the "ref" ("ref=ns=2;i=4 | path=... | type=..."). Recover ONLY
        # when the embedded ref token matches a scanned ref EXACTLY — this
        # is format normalization, not guessing; invented refs stay dropped.
        candidate = ref.strip()
        if candidate not in known_refs:
            m = re.search(r"(?:^|[|\s])ref=([^|\s]+)", candidate)
            if m and m.group(1).strip() in known_refs:
                candidate = m.group(1).strip()
            else:
                m = re.search(r"\bns=\d+;[isgb]=[A-Za-z0-9_.-]+", candidate)
                if m and m.group(0) in known_refs:
                    candidate = m.group(0)
        ref = candidate
    if not isinstance(ref, str) or ref not in known_refs:
        return None
    metric_key = raw.get("metric_key")
    if not isinstance(metric_key, str) or not _METRIC_KEY.fullmatch(metric_key):
        return None
    return {
        "ref": ref,
        "metric_key": metric_key,
        "unit": _clean_unit(raw.get("unit")),
        "description": _clean_text(raw.get("description")),
        "confidence": _clean_confidence(raw.get("confidence")),
        "reason": _clean_text(raw.get("reason")),
    }


def _dedupe_metric_keys(suggestions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the highest-confidence suggestion per metric_key (ties: first)."""
    best: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for entry in suggestions:
        key = entry["metric_key"]
        if key not in best:
            best[key] = entry
            order.append(key)
        elif entry["confidence"] > best[key]["confidence"]:
            best[key] = entry
    return [best[key] for key in order]


async def suggest_metric_mappings(
    kind: str, points: list[Any], intent: str, gateway: Any,
    *, role: ModelRole = ModelRole.ROUTINE,
) -> dict[str, Any]:
    """Ask the LLM for point→metric mapping suggestions (validated, fail-closed)."""
    intent = (intent or "").strip()[:500]
    if not points:
        return {"suggestions": [], "dropped": 0, "error": None}
    candidates = select_candidates(points, intent)
    known_refs = {
        (p.to_dict().get("ref") if hasattr(p, "to_dict") else dict(p).get("ref"))
        for p in points
    }
    ref_by_id = {
        i: (p.to_dict().get("ref") if hasattr(p, "to_dict") else dict(p).get("ref"))
        for i, p in enumerate(candidates, start=1)
    }
    prompt = _SYSTEM_PROMPT + "\n\n" + _PROMPT_TEMPLATE.format(
        intent=intent or "(not provided)",
        count=len(candidates),
        points="\n".join(_point_line(i, point)
                         for i, point in enumerate(candidates, start=1)),
    )
    try:
        result = await gateway.run(prompt, role=role, parse_json=True)
    except Exception as exc:  # noqa: BLE001 — provider errors degrade honestly
        return {"suggestions": [], "dropped": 0,
                "error": _MSG["disc_llm_provider_failed"].format(reason=type(exc).__name__),
                "code": "disc_llm_provider_failed"}
    if result.error and not result.parsed_json:
        return {"suggestions": [], "dropped": 0,
                "error": _MSG["disc_llm_unavailable"].format(reason=result.error),
                "code": "disc_llm_unavailable"}
    payload = result.parsed_json
    if not isinstance(payload, dict):
        return {"suggestions": [], "dropped": 0,
                "error": _MSG["disc_llm_unparseable"],
                "code": "disc_llm_unparseable"}
    raw_suggestions = payload.get("suggestions")
    if not isinstance(raw_suggestions, list):
        return {"suggestions": [], "dropped": 0,
                "error": _MSG["disc_llm_invalid_payload"],
                "code": "disc_llm_invalid_payload"}
    cleaned: list[dict[str, Any]] = []
    dropped = 0
    for raw in raw_suggestions[:_MAX_SUGGESTIONS * 2]:
        entry = validate_suggestion(raw, known_refs, ref_by_id)
        if entry is None:
            dropped += 1
            continue
        cleaned.append(entry)
    cleaned = _dedupe_metric_keys(cleaned)[:_MAX_SUGGESTIONS]
    return {"suggestions": cleaned, "dropped": dropped, "error": None}
