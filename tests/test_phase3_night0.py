# tests/test_phase3_night0.py
"""Phase 3 — rule engine tests for Night Watch v1 (Night 0)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.features import KNOWN_FACTS
from app.models import Session
from app.rule_engine import (
    CompiledRule,
    CompiledRuleset,
    _eval_leaf,
    combine_matches,
    evaluate,
    facts_read,
    from_rl_json,
)


DATA_DIR = Path(__file__).resolve().parent / "data"
N0_PATH = DATA_DIR / "Night_Watch_Night_0.json"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _mk_rule(**kw) -> CompiledRule:
    defaults = dict(
        id="R",
        priority=1,
        enabled=True,
        when={"all": []},
        decision="APPROVE",
        reason="NONE",
        freeze=False,
        stop=False,
    )
    defaults.update(kw)
    return CompiledRule(**defaults)


def _mk_session(ruleset=None, config=None) -> Session:
    return Session(
        session_id="S1",
        config=config or {},
        account_ids=frozenset(),
        gap_timeout_s=6.0,
        ruleset=ruleset,
    )


def _load_n0_ruleset() -> CompiledRuleset:
    raw = json.loads(N0_PATH.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        # Shape A1: {"ruleset": {...}, "compiled": {...}}
        if "ruleset" in raw and "compiled" in raw:
            return from_rl_json(raw["ruleset"], raw["compiled"])
        # Shape A2: {"ruleset_meta": {...}, "compiled": {...}}
        if "ruleset_meta" in raw and "compiled" in raw:
            return from_rl_json(raw["ruleset_meta"], raw["compiled"])
        # Shape A3: {"ruleset": {...}, "compiled_rules": {...}}
        if "ruleset" in raw and "compiled_rules" in raw:
            return from_rl_json(raw["ruleset"], raw["compiled_rules"])
        # Shape B: flat with inline when/then
        if "rules" in raw:
            meta = {
                "version": raw.get("version", "n0"),
                "default": raw.get("default", {}),
                "rules": raw["rules"],
            }
            compiled: dict[str, dict] = {}
            for r in raw["rules"]:
                rid = r.get("id")
                if rid is None:
                    continue
                compiled[rid] = {
                    "when": r.get("when"),
                    "then": r.get("then"),
                    "stop": r.get("stop", False),
                }
            return from_rl_json(meta, compiled)
    raise RuntimeError("Unrecognized Night 0 ruleset structure")


# ---------------------------------------------------------------------------
# combine_matches (Organiser Clarification)
# ---------------------------------------------------------------------------

def test_combine_empty_returns_default():
    rs = CompiledRuleset(
        version="1", default_decision="HOLD", default_reason="DEF", rules=[]
    )
    assert combine_matches([], rs) == ("HOLD", ["DEF"])


def test_combine_picks_strictest():
    rs = CompiledRuleset(
        version="1", default_decision="APPROVE", default_reason="NONE", rules=[]
    )
    a = _mk_rule(id="A", decision="APPROVE", reason="RA")
    b = _mk_rule(id="B", decision="DECLINE", reason="RB")
    c = _mk_rule(id="C", decision="HOLD", reason="RC")
    d, reasons = combine_matches([a, b, c], rs)
    assert d == "DECLINE"
    assert reasons == ["RB"]


def test_combine_reasons_only_winning_dedup_order():
    rs = CompiledRuleset(
        version="1", default_decision="APPROVE", default_reason="NONE", rules=[]
    )
    a = _mk_rule(id="A", decision="HOLD", reason="X")
    b = _mk_rule(id="B", decision="HOLD", reason="Y")
    c = _mk_rule(id="C", decision="HOLD", reason="X")
    assert combine_matches([a, b, c], rs) == ("HOLD", ["X", "Y"])


def test_combine_drop_none_when_other_reason_exists():
    rs = CompiledRuleset(
        version="1", default_decision="APPROVE", default_reason="NONE", rules=[]
    )
    a = _mk_rule(id="A", decision="HOLD", reason="NONE")
    b = _mk_rule(id="B", decision="HOLD", reason="REAL")
    assert combine_matches([a, b], rs) == ("HOLD", ["REAL"])


def test_combine_all_none_keeps_none():
    rs = CompiledRuleset(
        version="1", default_decision="APPROVE", default_reason="NONE", rules=[]
    )
    a = _mk_rule(id="A", decision="HOLD", reason="NONE")
    assert combine_matches([a], rs) == ("HOLD", ["NONE"])


# ---------------------------------------------------------------------------
# from_rl_json
# ---------------------------------------------------------------------------

def test_from_rl_json_basic_and_sort():
    meta = {
        "version": "v1",
        "default": {"decision": "APPROVE", "reason": "DEFAULT"},
        "rules": [
            {"id": "B", "priority": 2, "enabled": True},
            {"id": "A", "priority": 1, "enabled": True},
            {"id": "C", "priority": 1, "enabled": False},
        ],
    }
    compiled = {
        "A": {
            "when": {"all": []},
            "then": {"decision": "HOLD", "reason": "RA"},
            "stop": False,
        },
        "B": {
            "when": {"any": []},
            "then": {"decision": "DECLINE", "reason": "RB", "freeze": True},
            "stop": True,
        },
        "C": {
            "when": {"all": []},
            "then": {"decision": "APPROVE", "reason": "RC"},
            "stop": False,
        },
    }
    rs = from_rl_json(meta, compiled)
    assert rs.version == "v1"
    assert rs.default_decision == "APPROVE"
    assert rs.default_reason == "DEFAULT"
    assert [r.id for r in rs.rules] == ["A", "C", "B"]
    rb = rs.rules[2]
    assert rb.decision == "DECLINE"
    assert rb.freeze is True
    assert rb.stop is True


def test_from_rl_json_skips_missing_compiled():
    meta = {
        "version": "v1",
        "rules": [
            {"id": "A", "priority": 1, "enabled": True},
            {"id": "Z", "priority": 2, "enabled": True},
        ],
    }
    compiled = {
        "A": {"when": {"all": []}, "then": {"decision": "APPROVE"}, "stop": False}
    }
    rs = from_rl_json(meta, compiled)
    assert [r.id for r in rs.rules] == ["A"]


def test_from_rl_json_defaults():
    rs = from_rl_json({"version": "v"}, {})
    assert rs.default_decision == "APPROVE"
    assert rs.default_reason == "NONE"


def test_from_rl_json_freeze_only_for_decline():
    meta = {
        "version": "v",
        "rules": [
            {"id": "A", "priority": 1, "enabled": True},
            {"id": "B", "priority": 2, "enabled": True},
        ],
    }
    compiled = {
        "A": {
            "when": {"all": []},
            "then": {"decision": "HOLD", "reason": "R", "freeze": True},
            "stop": False,
        },
        "B": {
            "when": {"all": []},
            "then": {"decision": "DECLINE", "reason": "R", "freeze": True},
            "stop": False,
        },
    }
    rs = from_rl_json(meta, compiled)
    rules = {r.id: r for r in rs.rules}
    assert rules["A"].freeze is False
    assert rules["B"].freeze is True


# ---------------------------------------------------------------------------
# facts_read
# ---------------------------------------------------------------------------

def test_facts_read_excludes_event_and_unknown_and_disabled():
    if not KNOWN_FACTS:
        pytest.skip("No known facts available")
    some_fact = sorted(KNOWN_FACTS)[0]
    meta = {
        "version": "v",
        "rules": [
            {"id": "R1", "priority": 1, "enabled": True},
            {"id": "R2", "priority": 2, "enabled": False},
        ],
    }
    compiled = {
        "R1": {
            "when": {
                "all": [
                    {"fact": "event.amount", "op": "gt", "value": 0},
                    {"fact": some_fact, "op": "eq", "value": 1},
                ]
            },
            "then": {"decision": "APPROVE"},
            "stop": False,
        },
        "R2": {
            "when": {
                "fact": "definitely_not_a_real_known_fact_xyz",
                "op": "eq",
                "value": 1,
            },
            "then": {"decision": "APPROVE"},
            "stop": False,
        },
    }
    rs = from_rl_json(meta, compiled)
    facts = facts_read(rs)
    assert "event.amount" not in facts
    assert some_fact in facts
    assert "definitely_not_a_real_known_fact_xyz" not in facts


def test_facts_read_dedup_and_first_appearance_order():
    known = sorted(KNOWN_FACTS)
    if len(known) < 2:
        pytest.skip("Not enough known facts available")
    f1, f2 = known[0], known[1]
    meta = {"version": "v", "rules": [{"id": "R1", "priority": 1, "enabled": True}]}
    compiled = {
        "R1": {
            "when": {
                "all": [
                    {"fact": f2, "op": "eq", "value": 1},
                    {"fact": f1, "op": "eq", "value": 1},
                    {"fact": f2, "op": "eq", "value": 2},
                ]
            },
            "then": {"decision": "APPROVE"},
            "stop": False,
        }
    }
    rs = from_rl_json(meta, compiled)
    assert facts_read(rs) == [f2, f1]


def test_facts_read_walks_not_and_any():
    known = sorted(KNOWN_FACTS)
    if not known:
        pytest.skip("No known facts available")
    f = known[0]
    meta = {"version": "v", "rules": [{"id": "R1", "priority": 1, "enabled": True}]}
    compiled = {
        "R1": {
            "when": {"not": {"any": [{"fact": f, "op": "eq", "value": 1}]}},
            "then": {"decision": "APPROVE"},
            "stop": False,
        }
    }
    rs = from_rl_json(meta, compiled)
    assert facts_read(rs) == [f]


# ---------------------------------------------------------------------------
# evaluate — top-level behavior
# ---------------------------------------------------------------------------

def test_evaluate_no_ruleset_uses_config_default():
    s = _mk_session(
        ruleset=None,
        config={"rules": {"default": {"decision": "HOLD", "reason": "X"}}},
    )
    result = evaluate(s, {"type": "LOGIN"})
    assert result.decision == "HOLD"
    assert result.reason_codes == ["X"]
    assert result.matched_rules == []
    assert result.freeze is False


def test_evaluate_no_ruleset_falls_back_to_approve():
    s = _mk_session(ruleset=None, config={})
    result = evaluate(s, {"type": "LOGIN"})
    assert result.decision == "APPROVE"
    assert result.reason_codes == ["NONE"]
    assert result.freeze is False


def test_evaluate_stop_breaks_rule_walk():
    meta = {
        "version": "v",
        "rules": [
            {"id": "R1", "priority": 1, "enabled": True},
            {"id": "R2", "priority": 2, "enabled": True},
        ],
    }
    compiled = {
        "R1": {
            "when": {"all": []},
            "then": {"decision": "HOLD", "reason": "R1"},
            "stop": True,
        },
        "R2": {
            "when": {"all": []},
            "then": {"decision": "DECLINE", "reason": "R2"},
            "stop": False,
        },
    }
    rs = from_rl_json(meta, compiled)
    s = _mk_session(ruleset=rs)
    result = evaluate(s, {"type": "LOGIN"})
    assert result.decision == "HOLD"
    assert result.matched_rules == ["R1"]


def test_evaluate_freeze_flag_set():
    meta = {"version": "v", "rules": [{"id": "R1", "priority": 1, "enabled": True}]}
    compiled = {
        "R1": {
            "when": {"all": []},
            "then": {"decision": "DECLINE", "reason": "FRAUD", "freeze": True},
            "stop": False,
        }
    }
    rs = from_rl_json(meta, compiled)
    s = _mk_session(ruleset=rs)
    result = evaluate(s, {"type": "LOGIN"})
    assert result.decision == "DECLINE"
    assert result.freeze is True


def test_evaluate_facts_computed_before_stop_short_circuit():
    known = sorted(KNOWN_FACTS)
    if not known:
        pytest.skip("No known facts available")
    f = known[0]
    meta = {
        "version": "v",
        "rules": [
            {"id": "R1", "priority": 1, "enabled": True},
            {"id": "R2", "priority": 2, "enabled": True},
        ],
    }
    compiled = {
        "R1": {
            "when": {"all": []},
            "then": {"decision": "DECLINE", "reason": "STOP"},
            "stop": True,
        },
        "R2": {
            "when": {"fact": f, "op": "eq", "value": "__never__"},
            "then": {"decision": "APPROVE", "reason": "X"},
            "stop": False,
        },
    }
    rs = from_rl_json(meta, compiled)
    s = _mk_session(ruleset=rs)
    result = evaluate(s, {"type": "LOGIN"})
    assert result.decision == "DECLINE"
    assert result.matched_rules == ["R1"]
    # R2 was never evaluated, but its fact should still be in the facts dict.
    assert f in result.facts


# ---------------------------------------------------------------------------
# leaf-level operator semantics (RL §1.4)
# ---------------------------------------------------------------------------

def test_leaf_eq_strict_json_types():
    event = {"payload": {"amount": 100}}
    facts: dict = {}
    assert _eval_leaf(
        {"fact": "event.payload.amount", "op": "eq", "value": 100}, event, facts
    ) is True
    # bool vs int
    assert _eval_leaf(
        {"fact": "event.payload.amount", "op": "eq", "value": True}, event, facts
    ) is False
    # int vs float
    assert _eval_leaf(
        {"fact": "event.payload.amount", "op": "eq", "value": 100.0}, event, facts
    ) is False
    # case sensitive string
    e2 = {"s": "Hello"}
    assert _eval_leaf({"fact": "event.s", "op": "eq", "value": "hello"}, e2, {}) is False


def test_leaf_missing_returns_false_for_all_ops():
    event: dict = {}
    facts: dict = {}
    for op in (
        "eq",
        "neq",
        "gt",
        "gte",
        "lt",
        "lte",
        "in",
        "not_in",
        "contains_any",
    ):
        leaf = {"fact": "event.nope", "op": op, "value": 1}
        assert _eval_leaf(leaf, event, facts) is False, op


def test_leaf_neq_type_mismatch_false():
    event = {"x": 5}
    facts: dict = {}
    # int vs bool -> different types
    assert _eval_leaf({"fact": "event.x", "op": "neq", "value": True}, event, facts) is False
    # same type, equal value -> False
    assert _eval_leaf({"fact": "event.x", "op": "neq", "value": 5}, event, facts) is False
    # same type, different value -> True
    assert _eval_leaf({"fact": "event.x", "op": "neq", "value": 6}, event, facts) is True


def test_leaf_in_and_not_in():
    event = {"x": "A"}
    facts: dict = {}
    assert _eval_leaf({"fact": "event.x", "op": "in", "value": ["A", "B"]}, event, facts) is True
    assert _eval_leaf({"fact": "event.x", "op": "in", "value": []}, event, facts) is False
    assert _eval_leaf({"fact": "event.x", "op": "in", "value": [True, "B"]}, event, facts) is False
    assert _eval_leaf({"fact": "event.x", "op": "not_in", "value": []}, event, facts) is True
    assert _eval_leaf({"fact": "event.x", "op": "not_in", "value": ["A"]}, event, facts) is False
    assert _eval_leaf({"fact": "event.x", "op": "not_in", "value": ["B"]}, event, facts) is True


def test_leaf_numeric_comparisons_require_int():
    event = {"x": 5}
    facts: dict = {}
    assert _eval_leaf({"fact": "event.x", "op": "gt", "value": 3}, event, facts) is True
    assert _eval_leaf({"fact": "event.x", "op": "gt", "value": 3.0}, event, facts) is False
    assert _eval_leaf({"fact": "event.x", "op": "gte", "value": 5}, event, facts) is True
    assert _eval_leaf({"fact": "event.x", "op": "lt", "value": 6}, event, facts) is True
    assert _eval_leaf({"fact": "event.x", "op": "lte", "value": 5}, event, facts) is True
    e_bool = {"x": True}
    assert _eval_leaf({"fact": "event.x", "op": "gt", "value": 0}, e_bool, facts) is False


def test_leaf_contains_any():
    event = {"s": "Hello World"}
    facts: dict = {}
    assert _eval_leaf(
        {"fact": "event.s", "op": "contains_any", "value": ["hello"]}, event, facts
    ) is True
    assert _eval_leaf(
        {"fact": "event.s", "op": "contains_any", "value": []}, event, facts
    ) is False
    # non-str val
    e2 = {"s": 123}
    assert _eval_leaf(
        {"fact": "event.s", "op": "contains_any", "value": ["1"]}, e2, facts
    ) is False
    # empty needle matches any present str
    assert _eval_leaf(
        {"fact": "event.s", "op": "contains_any", "value": [""]}, event, facts
    ) is True


def test_leaf_never_indexes_lists():
    event = {"x": [1, 2, 3]}
    facts: dict = {}
    assert _eval_leaf({"fact": "event.x.0", "op": "eq", "value": 1}, event, facts) is False


def test_leaf_known_fact_from_precomputed():
    facts = {"account_age_days": 10}
    event: dict = {}
    assert _eval_leaf(
        {"fact": "account_age_days", "op": "gte", "value": 5}, event, facts
    ) is True
    # None precomputed value treated as missing
    facts_none = {"account_age_days": None}
    assert _eval_leaf(
        {"fact": "account_age_days", "op": "eq", "value": None}, event, facts_none
    ) is False


# ---------------------------------------------------------------------------
# Night 0 integration
# ---------------------------------------------------------------------------

def test_night0_loads_and_sorts():
    if not N0_PATH.exists():
        pytest.skip("Night 0 ruleset not present at tests/data/")
    rs = _load_n0_ruleset()
    assert isinstance(rs, CompiledRuleset)
    assert isinstance(rs.version, str)
    priorities = [r.priority for r in rs.rules]
    assert priorities == sorted(priorities)


def test_night0_evaluate_returns_engine_result():
    if not N0_PATH.exists():
        pytest.skip("Night 0 ruleset not present at tests/data/")
    rs = _load_n0_ruleset()
    s = _mk_session(ruleset=rs)
    result = evaluate(s, {"type": "LOGIN", "seq": 1, "session_id": "S1"})
    assert result.decision in ("APPROVE", "HOLD", "DECLINE")
    assert isinstance(result.reason_codes, list) and result.reason_codes
    assert isinstance(result.matched_rules, list)
    assert isinstance(result.facts, dict)
    assert isinstance(result.freeze, bool)


def test_night0_facts_read_subset_of_known():
    if not N0_PATH.exists():
        pytest.skip("Night 0 ruleset not present at tests/data/")
    rs = _load_n0_ruleset()
    facts = facts_read(rs)
    assert isinstance(facts, list)
    for f in facts:
        assert not f.startswith("event.")
        assert f in KNOWN_FACTS