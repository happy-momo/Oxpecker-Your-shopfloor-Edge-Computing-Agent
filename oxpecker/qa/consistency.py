"""Deterministic numeric comparison checks for generated QA answers.

Only comparisons that resolve to exactly one metric observation and one threshold
of that same metric are checked. Ambiguous prose, dates and equal values on other
metrics are deliberately ignored rather than rewritten or treated as evidence.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any, Iterable

from ..config.model import AssetSpec

_NUM = r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w]|\.\d)"
_OBSERVATIONS = ("mean", "max", "min", "p50", "p95")
_THRESHOLDS = ("norm_min", "norm_max", "warn_min", "warn_max", "crit_min", "crit_max")


@dataclass(frozen=True)
class NumericFact:
    key: str
    unit: str
    observation: str
    value: float
    threshold: str
    limit: float


@dataclass(frozen=True)
class Comparison:
    start: int
    end: int
    left: float
    right: float
    greater: bool
    negated: bool


def _number_matches(text: str) -> Iterable[re.Match[str]]:
    return re.finditer(_NUM, text)


def _same_number(token: str, value: float) -> bool:
    try:
        return math.isclose(float(token), value, rel_tol=0.0, abs_tol=1e-9)
    except ValueError:
        return False


def _unique_number(matches: Iterable[re.Match[str]], value: float) -> re.Match[str] | None:
    found = [m for m in matches if _same_number(m.group(0), value)]
    return found[0] if len(found) == 1 else None


def _numeric_facts(asset: AssetSpec, snapshot: dict[str, Any]) -> list[NumericFact]:
    facts: list[NumericFact] = []
    specs = {m.key: m for m in asset.metrics}
    for metric in snapshot.get("metrics") or []:
        if not isinstance(metric, dict):
            continue
        spec = specs.get(str(metric.get("key", "")))
        if spec is None:
            continue
        for threshold in _THRESHOLDS:
            limit = getattr(spec, threshold)
            if isinstance(limit, bool) or not isinstance(limit, (int, float)) \
                    or not math.isfinite(float(limit)):
                continue
            for observation in _OBSERVATIONS:
                value = metric.get(observation)
                if isinstance(value, bool) or not isinstance(value, (int, float)) \
                        or not math.isfinite(float(value)):
                    continue
                facts.append(NumericFact(
                    spec.key, spec.unit, observation, float(value), threshold, float(limit)))
    return facts


def _parse_comparison(line: str, left: re.Match[str], right: re.Match[str]) -> Comparison | None:
    between = line[left.end():right.start()]
    greater: bool | None = None
    between_negated = False
    if re.fullmatch(r"\s*(?:>|>=|≥|＞)\s*", between):
        greater = True
    elif re.fullmatch(r"\s*(?:<|<=|≤|＜)\s*", between):
        greater = False
    elif re.fullmatch(
            r"\s*(?:(?:is|does|did|has)\s+)?(?:currently\s+|still\s+)?"
            r"(?:(?:not|never)\s+)?"
            r"(?:exceed(?:s|ed|ing)?|above|over|greater\s+than|higher\s+than|"
            r"below|under|lower\s+than|less\s+than)\s*", between, re.IGNORECASE):
        greater = not bool(re.search(r"below|under|lower|less", between, re.IGNORECASE))
        between_negated = bool(re.search(r"\b(?:not|never)\b", between, re.IGNORECASE))
    elif re.fullmatch(
            r"[\s(（]*(?:已|仍然|依然|目前|当前|虽|虽然|却|但)?\s*"
            r"(?:未|不|没有|并未|不再)?\s*"
            r"(?:超出|超过|高于|大于|低于|小于)\s*(?:了)?\s*"
            r"(?:(?:正常|normal|告警|预警|warn(?:ing)?|严重|临界|critical)\s*"
            r"(?:范围|range)?\s*)?(?:上限|下限|阈值|upper|lower)?[\s)）]*",
            between, re.IGNORECASE):
        greater = not bool(re.search(r"低于|小于", between))
        between_negated = bool(re.search(r"未|不|没有|并未|不再", between))
    if greater is None:
        return None
    prefix = line[max(0, left.start() - 32):left.start()]
    negated = between_negated or bool(re.search(
        r"(?:does|did|is|has)?\s*(?:not|n't)\s*$|"
        r"(?:no|never)\s+(?:longer\s+)?$|"
        r"(?:未|不|没有|并未|不再)\s*$", prefix, re.IGNORECASE))
    return Comparison(left.start(), right.end(), float(left.group(0)),
                      float(right.group(0)), greater, negated)


def _comparison_candidates(line: str, fact: NumericFact) -> list[Comparison]:
    matches = list(_number_matches(line))
    values = (fact.value, fact.limit)
    by_value = {
        value: [m for m in matches if _same_number(m.group(0), value)] for value in values
    }
    # Equal numbers on different metrics must not create a relation by accident.
    for other in values:
        if len(by_value[other]) > 1:
            return []
    out: list[Comparison] = []
    for left, right in ((fact.value, fact.limit), (fact.limit, fact.value)):
        lm = _unique_number(matches, left)
        rm = _unique_number(matches, right)
        if lm is None or rm is None or lm.start() >= rm.start():
            continue
        comparison = _parse_comparison(line, lm, rm)
        if comparison is not None:
            out.append(comparison)
    return out


def _fact_for_comparison(line: str, comparison: Comparison,
                         facts: list[NumericFact]) -> NumericFact | None:
    """Use a metric name or unit only when it uniquely disambiguates candidates."""
    candidates: list[NumericFact] = []
    for fact in facts:
        left_is_value = math.isclose(comparison.left, fact.value,
                                     rel_tol=0.0, abs_tol=1e-9)
        right_is_limit = math.isclose(comparison.right, fact.limit,
                                      rel_tol=0.0, abs_tol=1e-9)
        reverse = math.isclose(comparison.left, fact.limit, rel_tol=0.0, abs_tol=1e-9) \
            and math.isclose(comparison.right, fact.value, rel_tol=0.0, abs_tol=1e-9)
        if not ((left_is_value and right_is_limit) or reverse):
            continue
        # A single matching metric key anchors both operands to that metric.
        # Duplicate numeric values on another metric remain irrelevant.
        if re.search(rf"(?<![\w]){re.escape(fact.key)}(?![\w])", line, re.IGNORECASE):
            return fact
        candidates.append(fact)
    keys = {fact.key for fact in candidates}
    if len(keys) != 1:
        return None
    # Without a metric name, identical observation/threshold pairs collapse;
    # conflicting directions remain ambiguous and are not a basis for refusal.
    signatures = {(c.value, c.limit, c.observation, c.threshold) for c in candidates}
    return candidates[0] if len(signatures) == 1 else None


def has_numeric_contradiction(answer: str, asset: AssetSpec,
                              snapshot: dict[str, Any] | None) -> bool:
    """True only for a verified contradiction of a stated numeric relation."""
    if not snapshot or not answer:
        return False
    facts = _numeric_facts(asset, snapshot)
    if not facts:
        return False
    for line in re.split(r"[\r\n。！？!?；;]+", answer):
        comparisons: list[Comparison] = []
        for fact in facts:
            comparisons.extend(_comparison_candidates(line, fact))
        for comparison in set(comparisons):
            fact = _fact_for_comparison(line, comparison, facts)
            if fact is None:
                continue
            actual_greater = fact.value > fact.limit
            claimed_greater = comparison.greater
            if math.isclose(comparison.left, fact.limit, rel_tol=0.0, abs_tol=1e-9):
                # threshold < observation has the same direction as value > threshold;
                # threshold > observation reverses it.
                if comparison.right == fact.value:
                    claimed_greater = not claimed_greater
            if comparison.negated:
                claimed_greater = not claimed_greater
            # Comparators that include equality are not contradicted at equality.
            if fact.value == fact.limit and re.search(r">=|<=|≥|≤", line[comparison.start:comparison.end]):
                continue
            if claimed_greater != actual_greater:
                return True
    return False


def deterministic_fallback(asset: AssetSpec, snapshot: dict[str, Any]) -> str:
    """Render only snapshot/config facts after the model answer is withdrawn."""
    lines = [
        "模型回答未通过数值一致性校验，已撤回模型原文。以下为机器事实，不构成额外诊断。",
        f"设备：{asset.name}（{asset.asset_id}）",
        f"分析窗口：{snapshot.get('window_start') or '未知'} 至 "
        f"{snapshot.get('window_end') or '未知'}（UTC）",
        f"设备状态：{snapshot.get('status') or '未知'}；"
        f"总体级别：{snapshot.get('overall_level') or '未知'}；"
        f"数据可信度：{snapshot.get('trust') or '未知'}。",
        "指标事实（阈值仅作展示，未据此推断新的告警）：",
    ]
    specs = {m.key: m for m in asset.metrics}
    for metric in snapshot.get("metrics") or []:
        if not isinstance(metric, dict):
            continue
        spec = specs.get(str(metric.get("key", "")))
        if spec is None:
            continue
        observations = "，".join(
            f"{name}={metric[name]}" for name in _OBSERVATIONS
            if isinstance(metric.get(name), (int, float))
            and not isinstance(metric.get(name), bool)
        ) or "无数值统计"
        limits = "，".join(
            f"{name}={getattr(spec, name)}" for name in _THRESHOLDS
            if isinstance(getattr(spec, name), (int, float))
            and not isinstance(getattr(spec, name), bool)
        )
        lines.append(
            f"- {spec.key}（{spec.unit or '无单位'}）：{observations}；"
            f"级别={metric.get('level') or '未知'}；"
            f"配置阈值：{limits or '未配置，仅采集'}。"
        )
    if len(lines) == 5:
        lines.append("- 当前快照没有可展示的指标统计。")
    return "\n".join(lines)
