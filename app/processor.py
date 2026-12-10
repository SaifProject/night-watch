from __future__ import annotations

import importlib.util

from app.ledger import apply_verdict, init_session_state, process_money
from app.models import MONEY_IN, MONEY_OUT, Response, Session, ack
from app.rule_engine import evaluate

if importlib.util.find_spec("app.compiler") is not None:
    from app.compiler import begin_compile, wait_compiled  # type: ignore
else:
    def begin_compile(session: Session, ruleset_json: dict) -> None:
        pass

    async def wait_compiled(session: Session) -> None:
        pass


async def process(session: Session, event: dict) -> Response:
    if session.ledger is None or session.history is None:
        init_session_state(session)

    etype = event["type"]

    if etype == "SESSION_START":
        init_session_state(session)
        begin_compile(session, event["config"]["rules"])
        session.history.record(event["seq"], event)
        return (200, ack())

    if etype == "RULES_UPDATE":
        begin_compile(session, event["rules"])
        session.history.record(event["seq"], event)
        return (200, ack())

    if etype == "ANALYST_VERDICT":
        resp = apply_verdict(session, event)
        session.history.record(event["seq"], event)
        return resp

    if etype in MONEY_IN:
        resp = process_money(session, event, evaluate)
        session.history.record(event["seq"], event)
        return resp

    if etype in MONEY_OUT:
        await wait_compiled(session)
        resp = process_money(session, event, evaluate)
        session.history.record(event["seq"], event)
        return resp

    session.history.record(event["seq"], event)
    return (200, ack())
