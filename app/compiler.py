from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import re
import time
from typing import Any

import httpx

from app.compiler_prompt import RULE_SCHEMA, SYSTEM_PROMPT, build_user_prompt
from app.features import KNOWN_FACTS
from app.models import COMPILE_BUDGET_S, Session
from app.rule_engine import from_rl_json

logger = logging.getLogger(__name__)

VALID_DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
VALID_REASONS = frozenset({
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
})
VALID_OPS = frozenset({
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "contains_any",
    "is_missing",
})
EVENT_TYPES = (
    "LOGIN",
    "DEVICE_CHANGE",
    "SIM_SWAP",
    "PASSWORD_RESET",
    "BENEFICIARY_ADD",
    "TRANSFER",
    "MFS_CASHOUT",
    "CARD_TXN",
    "BILL_PAY",
    "SALARY_CREDIT",
    "REMITTANCE_IN",
    "ANALYST_VERDICT",
)

MAX_CONDITION_DEPTH = 6
MAX_COMPILE_ATTEMPTS = 2
COMPILE_CACHE: dict[str, dict[str, Any]] = {}


def _get_llm_config() -> dict[str, str]:
    provider = os.getenv("LLM_PROVIDER", "gemini").strip().strip('"').strip("'").lower()
    api_key = os.getenv("LLM_API_KEY", "").strip().strip('"').strip("'")

    if provider == "deepseek":
        default_base_url = "https://api.deepseek.com/v1"
        default_model = "deepseek-chat"
        mode = "openai"
    elif provider == "groq":
        default_base_url = "https://api.groq.com/openai/v1"
        default_model = "llama-3.3-70b-versatile"
        mode = "openai"
    elif provider == "openai":
        default_base_url = "https://api.openai.com/v1"
        default_model = "gpt-4o-mini"
        mode = "openai"
    else:
        default_base_url = "https://generativelanguage.googleapis.com/v1beta"
        default_model = "gemini-3-flash-preview"
        mode = "gemini"

    model = os.getenv("LLM_MODEL", "").strip() or default_model
    base_url = (os.getenv("LLM_BASE_URL", "").strip() or default_base_url).rstrip("/")

    return {
        "provider": provider,
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "mode": mode,
    }


def _lint_condition(node: Any, path: str, depth: int, errors: list[str]) -> None:
    if depth > MAX_CONDITION_DEPTH:
        errors.append(f"{path}: condition nesting depth exceeds {MAX_CONDITION_DEPTH}")
        return
    if not isinstance(node, dict):
        errors.append(f"{path}: condition must be a dict")
        return

    group_keys = [k for k in ("all", "any", "not") if k in node]
    if len(group_keys) > 1 or (group_keys and ("fact" in node or "op" in node)):
        errors.append(f"{path}: ambiguous condition keys {sorted(node.keys())}")
        return

    if "all" in node or "any" in node:
        key = "all" if "all" in node else "any"
        children = node[key]
        if not isinstance(children, list):
            errors.append(f"{path}.{key}: must be a list of condition dicts")
            return
        for idx, child in enumerate(children):
            _lint_condition(child, f"{path}.{key}[{idx}]", depth + 1, errors)
        return

    if "not" in node:
        _lint_condition(node["not"], f"{path}.not", depth + 1, errors)
        return

    fact = node.get("fact")
    if not isinstance(fact, str) or not (
        fact in KNOWN_FACTS or fact.startswith("event.") or fact == "unknown_fact"
    ):
        errors.append(f"{path}.fact: invalid or unknown fact {fact!r}")

    op = node.get("op")
    if op not in VALID_OPS:
        errors.append(f"{path}.op: invalid operator {op!r}")
        return

    val = node.get("value")
    if op in {"gt", "gte", "lt", "lte"}:
        if type(val) is not int:
            errors.append(f"{path}.value: operator {op!r} requires int, got {type(val).__name__}")
    elif op in {"in", "not_in"}:
        if not isinstance(val, list):
            errors.append(f"{path}.value: operator {op!r} requires list, got {type(val).__name__}")
    elif op == "contains_any":
        if not isinstance(val, list) or not all(isinstance(item, str) for item in val):
            errors.append(f"{path}.value: operator 'contains_any' requires list[str]")
    elif op in {"eq", "neq"}:
        if type(val) not in (str, int, bool):
            errors.append(f"{path}.value: operator {op!r} requires str, int, or bool, got {type(val).__name__}")
    elif op == "is_missing":
        if val is not None:
            errors.append(f"{path}.value: operator 'is_missing' requires null value")


def lint_compiled(rule: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if not isinstance(rule, dict):
        return ["rule: top-level output must be a JSON object"]

    when = rule.get("when")
    if not isinstance(when, dict):
        errors.append("when: must be a dict")
    else:
        _lint_condition(when, "when", 0, errors)

    then = rule.get("then")
    if not isinstance(then, dict):
        errors.append("then: must be a dict")
    else:
        decision = then.get("decision")
        if decision not in VALID_DECISIONS:
            errors.append(f"then.decision: must be one of {sorted(VALID_DECISIONS)}, got {decision!r}")

        reason = then.get("reason")
        if reason not in VALID_REASONS:
            errors.append(f"then.reason: must be one of {sorted(VALID_REASONS)}, got {reason!r}")

        freeze = then.get("freeze")
        if type(freeze) is not bool:
            errors.append(f"then.freeze: must be bool, got {type(freeze).__name__}")
        elif freeze is True and decision != "DECLINE":
            errors.append("then.freeze: cannot be true unless then.decision is 'DECLINE'")

    stop = rule.get("stop")
    if type(stop) is not bool:
        errors.append(f"stop: must be bool, got {type(stop).__name__}")

    return errors


def _strip_code_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _fallback_compile(rule_id: str, text: str) -> dict[str, Any] | None:
    lower = text.lower()
    if "decline it" in lower or re.search(r"\bdecline\b", lower):
        decision = "DECLINE"
    elif "hold it" in lower or re.search(r"\bhold\b", lower):
        decision = "HOLD"
    elif "approve it" in lower or re.search(r"\bapprove\b", lower):
        decision = "APPROVE"
    else:
        return None

    reason = "NONE"
    for phrase, code in (
        ("account takeover", "ACCOUNT_TAKEOVER"),
        ("mule activity", "MULE_ACTIVITY"),
        ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
        ("card testing", "CARD_TESTING"),
        ("dormant reactivation", "DORMANT_REACTIVATION"),
        ("no fraud reason", "NONE"),
    ):
        if phrase in lower:
            reason = code
            break

    freeze = ("freeze the account" in lower) and decision == "DECLINE"
    stop = ("don't check any further rules" in lower) or ("do not check any further rules" in lower)

    leaves: list[dict[str, Any]] = []
    m_sim = re.search(r"sim (?:was )?swapped (\d+) minutes ago or less", lower)
    if m_sim:
        leaves.append({"fact": "f.mins_since_sim_swap", "op": "lte", "value": int(m_sim.group(1))})
    if "never paid before" in lower:
        leaves.append({"fact": "counterparty.is_new", "op": "eq", "value": True})
    m_fail = re.search(r"failed to log in (\d+) or more times in the (\d+) minutes", lower)
    if m_fail:
        w = int(m_fail.group(2))
        fact = f"f.failed_logins_{w}m" if w in (20, 30, 45, 60) else ("f.failed_25m" if w == 25 else "unknown_fact")
        leaves.append({"fact": fact, "op": "gte", "value": int(m_fail.group(1))})
    m_amt = re.search(r"amount is (?:at least )?(\d+)(?: taka)?(?: or more)?", lower)
    if m_amt:
        leaves.append({"fact": "event.amount", "op": "gte", "value": int(m_amt.group(1))})

    if not leaves:
        return None

    when: dict[str, Any] = leaves[0] if len(leaves) == 1 else {"all": leaves}
    cand = {
        "id": rule_id,
        "when": when,
        "then": {"decision": decision, "reason": reason, "freeze": freeze},
        "stop": stop,
    }
    return cand if not lint_compiled(cand) else None


async def _call_llm(user_prompt: str, config: dict[str, str], timeout: float) -> str:
    async with httpx.AsyncClient(timeout=timeout) as client:
        if config["mode"] == "gemini":
            gen_cfg: dict[str, Any] = {
                "temperature": 0,
                "responseMimeType": "application/json",
            }
            model = config["model"]
            if "gemini-3-" in model and "lite" not in model:
                gen_cfg["thinkingConfig"] = {"thinkingLevel": "minimal"}
            payload = {
                "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": gen_cfg,
            }
            api_key = config["api_key"]
            models = [model] + [m for m in ("gemini-3.5-flash-lite", "gemini-3-flash-preview") if m != model]
            last_exc: Exception | None = None
            for m in models:
                url = f"{config['base_url']}/models/{m}:generateContent"
                try:
                    if "gemini-3-" in m and "lite" not in m:
                        payload["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "minimal"}
                    else:
                        payload["generationConfig"].pop("thinkingConfig", None)
                    resp = await client.post(url, headers={"x-goog-api-key": api_key}, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                    return data["candidates"][0]["content"]["parts"][0]["text"]
                except Exception as exc:
                    last_exc = exc
            assert last_exc is not None
            raise last_exc

        url = f"{config['base_url']}/chat/completions"
        headers = {
            "Authorization": f"Bearer {config['api_key']}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": config["model"],
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"]

async def compile_rule_text(
    text: str,
    rule_id: str,
    deadline: float | None = None,
) -> dict[str, Any] | None:
    cache_key = hashlib.sha256(text.encode("utf-8")).hexdigest()
    cached = COMPILE_CACHE.get(cache_key)
    if cached is not None:
        return copy.deepcopy(cached) | {"id": rule_id}

    config = _get_llm_config()
    if not config["api_key"]:
        fb = _fallback_compile(rule_id, text)
        if fb is not None:
            COMPILE_CACHE[cache_key] = copy.deepcopy(fb)
        return fb

    lint_errors: list[str] | None = None
    for _ in range(MAX_COMPILE_ATTEMPTS):
        timeout = 4.2
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0.5:
                break
            timeout = min(4.2, max(0.5, remaining - 0.3))

        user_prompt = build_user_prompt(text, lint_errors=lint_errors)
        try:
            raw = await _call_llm(user_prompt, config, timeout=timeout)
            cleaned = _strip_code_fences(raw)
            parsed = json.loads(cleaned)
        except Exception as exc:
            logger.warning("LLM compile failed for %s: %s", rule_id, exc)
            lint_errors = [f"response parsing or request failed: {exc}"]
            continue

        if not isinstance(parsed, dict):
            lint_errors = ["top-level JSON must be an object"]
            continue

        if isinstance(parsed.get("then"), dict):
            parsed["then"].setdefault("freeze", False)
            if parsed["then"].get("decision") != "DECLINE":
                parsed["then"]["freeze"] = False

        lint_errors = lint_compiled(parsed)
        if lint_errors:
            continue

        candidate = parsed | {"id": rule_id}
        COMPILE_CACHE[cache_key] = copy.deepcopy(candidate)
        return candidate

    fb = _fallback_compile(rule_id, text)
    if fb is not None:
        COMPILE_CACHE[cache_key] = copy.deepcopy(fb)
    return fb


async def _run_compile(session: Session, ruleset_json: dict, gate: asyncio.Event, gen: int) -> None:
    sem = asyncio.Semaphore(8)
    try:
        rules = ruleset_json.get("rules") or []

        async def _compile_one(item: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
            rid = item["id"]
            if "when" in item and "then" in item:
                return rid, copy.deepcopy(item)
            async with sem:
                compiled = await compile_rule_text(
                    str(item.get("text") or ""),
                    rule_id=rid,
                    deadline=session.compile_deadline,
                )
                return rid, compiled

        pairs = await asyncio.gather(
            *(_compile_one(r) for r in rules if isinstance(r, dict) and "id" in r)
        )
        compiled_map = {rid: c for rid, c in pairs if c is not None}
        if session.ext.get("compile_gen") == gen:
            session.ruleset = from_rl_json(ruleset_json, compiled_map)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("ruleset compilation error for %s", session.session_id)
        if session.ext.get("compile_gen") == gen and session.ruleset is None:
            session.ruleset = from_rl_json(ruleset_json, {})
    finally:
        gate.set()


def begin_compile(session: Session, ruleset_json: dict) -> None:
    old_task = session.ext.get("compile_task")
    if old_task is not None and not old_task.done():
        old_task.cancel()
    gen = session.ext.get("compile_gen", 0) + 1
    session.ext["compile_gen"] = gen
    session.compile_deadline = time.monotonic() + COMPILE_BUDGET_S
    gate = asyncio.Event()
    session.compile_gate = gate
    task = asyncio.create_task(_run_compile(session, ruleset_json, gate, gen))
    session.ext["compile_task"] = task


async def wait_compiled(session: Session) -> None:
    gate = session.compile_gate
    if gate is None or gate.is_set():
        return
    rem = max(0.05, session.compile_deadline - time.monotonic())
    try:
        await asyncio.wait_for(gate.wait(), timeout=rem)
    except TimeoutError:
        pass


__all__ = [
    "COMPILE_CACHE",
    "RULE_SCHEMA",
    "_fallback_compile",
    "_get_llm_config",
    "begin_compile",
    "compile_rule_text",
    "lint_compiled",
    "wait_compiled",
]
