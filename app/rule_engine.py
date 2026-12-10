# app/rule_engine.py
"""Rule engine for Night Watch v1 — RL §1.1–1.5 + Organiser Clarification."""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterator

from app.features import KNOWN_FACTS, compute_facts
from app.models import EngineResult, Session


@dataclass
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: dict
    decision: str
    reason: str
    freeze: bool
    stop: bool


@dataclass
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: list[CompiledRule] = field(default_factory=list)


# ---------- RL -> Compiled ----------

def from_rl_json(ruleset_meta: dict, compiled: dict[str, dict]) -> CompiledRuleset:
    version = ruleset_meta.get("version", "")
    default = ruleset_meta.get("default", {}) or {}
    default_decision = default.get("decision", "APPROVE")
    default_reason = default.get("reason", "NONE")

    rules: list[CompiledRule] = []
    for meta in ruleset_meta.get("rules", []):
        rid = meta.get("id")
        if rid is None:
            continue
        c = compiled.get(rid)
        if c is None:
            continue
        then = c.get("then", {}) or {}
        decision = then.get("decision", "APPROVE")
        reason = then.get("reason", "NONE")
        freeze = decision == "DECLINE" and bool(then.get("freeze", False))
        rules.append(
            CompiledRule(
                id=rid,
                priority=int(meta.get("priority", 0)),
                enabled=bool(meta.get("enabled", False)),
                when=c.get("when", {}) or {},
                decision=decision,
                reason=reason,
                freeze=freeze,
                stop=bool(c.get("stop", False)),
            )
        )

    rules.sort(key=lambda r: (r.priority, r.id))
    return CompiledRuleset(
        version=version,
        default_decision=default_decision,
        default_reason=default_reason,
        rules=rules,
    )


# ---------- fact discovery ----------

def _iter_facts(when: Any) -> Iterator[str]:
    if not isinstance(when, dict):
        return
    if "all" in when:
        for child in (when["all"] or []):
            yield from _iter_facts(child)
    elif "any" in when:
        for child in (when["any"] or []):
            yield from _iter_facts(child)
    elif "not" in when:
        yield from _iter_facts(when["not"])
    elif "fact" in when:
        f = when.get("fact")
        if isinstance(f, str):
            yield f


def facts_read(rs: CompiledRuleset) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for rule in rs.rules:
        if not rule.enabled:
            continue
        for f in _iter_facts(rule.when):
            if f.startswith("event."):
                continue
            if f not in KNOWN_FACTS:
                continue
            if f in seen:
                continue
            seen.add(f)
            out.append(f)
    return out


# ---------- aggregation (Organiser Clarification) ----------

_SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def combine_matches(matches: list[CompiledRule], rs: CompiledRuleset) -> tuple[str, list[str]]:
    if not matches:
        return (rs.default_decision, [rs.default_reason])

    winning = max(
        (r.decision for r in matches),
        key=lambda d: _SEVERITY.get(d, -1),
    )

    seen: set[str] = set()
    reasons: list[str] = []
    for r in matches:
        if r.decision != winning:
            continue
        if r.reason in seen:
            continue
        seen.add(r.reason)
        reasons.append(r.reason)

    non_none = [x for x in reasons if x != "NONE"]
    if non_none:
        reasons = non_none
    if not reasons:
        reasons = ["NONE"]
    return (winning, reasons)


# ---------- condition evaluation ----------

_MISSING = object()


def _json_type(x: Any) -> str:
    if type(x) is bool:
        return "bool"
    if type(x) is int:
        return "int"
    if type(x) is float:
        return "float"
    if type(x) is str:
        return "str"
    if type(x) is list:
        return "list"
    if type(x) is dict:
        return "dict"
    if x is None:
        return "null"
    return "other"


def _resolve_event_path(event: dict, path: str) -> Any:
    parts = path.split(".")[1:]
    cur: Any = event
    for p in parts:
        if not isinstance(cur, dict):
            return _MISSING
        if p not in cur:
            return _MISSING
        cur = cur[p]
    if cur is None:
        return _MISSING
    return cur


def _eval_leaf(leaf: dict, event: dict, precomputed_facts: dict) -> bool:
    f = leaf.get("fact")
    op = leaf.get("op")
    v = leaf.get("value")
    if not isinstance(f, str):
        return False

    if f.startswith("event."):
        val = _resolve_event_path(event, f)
    elif f in precomputed_facts:
        val = precomputed_facts[f]
        if val is None:
            val = _MISSING
    else:
        val = _MISSING

    is_missing = val is _MISSING

    if op == "eq":
        if is_missing:
            return False
        return _json_type(val) == _json_type(v) and val == v

    if op == "neq":
        if is_missing:
            return False
        if _json_type(val) != _json_type(v):
            return False
        return val != v

    if op in ("gt", "gte", "lt", "lte"):
        if is_missing:
            return False
        if type(val) is not int or type(v) is not int:
            return False
        if op == "gt":
            return val > v
        if op == "gte":
            return val >= v
        if op == "lt":
            return val < v
        return val <= v

    if op == "in":
        if is_missing:
            return False
        if not isinstance(v, list):
            return False
        if not v:
            return False
        tv = _json_type(val)
        for elem in v:
            if _json_type(elem) == tv and elem == val:
                return True
        return False

    if op == "not_in":
        if is_missing:
            return False
        if not isinstance(v, list):
            return False
        tv = _json_type(val)
        for elem in v:
            if _json_type(elem) == tv and elem == val:
                return False
        return True

    if op == "contains_any":
        if is_missing:
            return False
        if not isinstance(val, str):
            return False
        if not isinstance(v, list):
            return False
        if not v:
            return False
        for needle in v:
            if not isinstance(needle, str):
                return False
        hay = unicodedata.normalize("NFC", val).lower()
        for needle in v:
            n = unicodedata.normalize("NFC", needle).lower()
            if n in hay:
                return True
        return False

    return False


def _eval(when: Any, event: dict, facts: dict) -> bool:
    if not isinstance(when, dict):
        return False
    if "all" in when:
        for child in (when["all"] or []):
            if not _eval(child, event, facts):
                return False
        return True
    if "any" in when:
        for child in (when["any"] or []):
            if _eval(child, event, facts):
                return True
        return False
    if "not" in when:
        return not _eval(when["not"], event, facts)
    if "fact" in when:
        return _eval_leaf(when, event, facts)
    return False


# ---------- top-level evaluate ----------

def evaluate(session: Session, event: dict) -> EngineResult:
    rs = session.ruleset

    if rs is None:
        default = (session.config.get("rules", {}) or {}).get("default", {}) or {}
        d = default.get("decision", "APPROVE")
        r = default.get("reason", "NONE")
        return EngineResult(
            decision=d,
            reason_codes=[r],
            matched_rules=[],
            freeze=False,
            facts={},
        )

    facts = compute_facts(facts_read(rs), session, event)

    matches: list[CompiledRule] = []
    for rule in rs.rules:
        if not rule.enabled:
            continue
        if _eval(rule.when, event, facts):
            matches.append(rule)
            if rule.stop:
                break

    decision, reason_codes = combine_matches(matches, rs)
    matched_rules = [r.id for r in matches]
    freeze = (decision == "DECLINE") and any(
        r.decision == "DECLINE" and r.freeze for r in matches
    )
    return EngineResult(
        decision=decision,
        reason_codes=reason_codes,
        matched_rules=matched_rules,
        freeze=freeze,
        facts=facts,
    )