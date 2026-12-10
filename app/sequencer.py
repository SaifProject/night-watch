import asyncio
import hashlib
import json
import logging
from copy import deepcopy
from time import monotonic

from app.models import (
    Session,
    Pending,
    Stored,
    ack,
    err,
    HTTP_WAIT_S,
    GAP_CAP_S,
    stub_process,
)

logger = logging.getLogger(__name__)

SESSIONS: dict[str, Session] = {}
FP_IGNORE_KEYS = {"received_at"}
_processor = stub_process


def set_processor(fn):
    global _processor
    _processor = fn


def get_session(session_id: str):
    return SESSIONS.get(session_id)


def create_session(start_event: dict) -> Session:
    cfg = start_event["config"]
    account_ids = frozenset(acc["account_id"] for acc in cfg["accounts"])
    session = Session(
        session_id=start_event["session_id"],
        config=cfg,
        account_ids=account_ids,
        gap_timeout_s=min(cfg["gap_timeout_ms"] / 1000.0, GAP_CAP_S),
    )
    SESSIONS[session.session_id] = session
    return session


def fingerprint(event: dict) -> str:
    obj = {k: v for k, v in event.items() if k not in FP_IGNORE_KEYS}
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


async def submit(session: Session, event: dict):
    seq = event["seq"]
    fp = fingerprint(event)
    session.last_touch = monotonic()

    st = session.stored.get(seq)
    if st:
        if st.fingerprint == fp:
            return st.status, deepcopy(st.body)
        return err("PAYLOAD_MISMATCH")

    pe = session.pending.get(seq)
    if pe:
        if pe.fingerprint == fp:
            return await _wait(pe)
        return err("PAYLOAD_MISMATCH")

    if seq < session.next_seq:
        return err("STALE_SEQ")

    pe = Pending(seq, fp, event, asyncio.get_running_loop().create_future())
    session.pending[seq] = pe
    _kick(session)
    return await _wait(pe)


async def _wait(pe: Pending):
    try:
        status, body = await asyncio.wait_for(asyncio.shield(pe.future), HTTP_WAIT_S)
        return status, deepcopy(body)
    except asyncio.TimeoutError:
        return 503, {"error": "TIMEOUT"}


def _kick(session: Session):
    if not session.pumping:
        session.pumping = True
        task = asyncio.create_task(_pump(session))
        session.ext["pump"] = task


async def _pump(session: Session):
    try:
        while session.next_seq in session.pending:
            pe = session.pending[session.next_seq]
            try:
                status, body = await _processor(session, pe.event)
            except Exception:
                logger.exception("processor crashed")
                status, body = 200, ack()

            session.stored[pe.seq] = Stored(pe.fingerprint, status, body)
            del session.pending[pe.seq]
            session.next_seq += 1

            if not pe.future.done():
                pe.future.set_result((status, body))
    finally:
        session.pumping = False

    _arm_gap(session)


def _arm_gap(session: Session):
    if session.pumping or not session.pending or session.next_seq in session.pending:
        return
    if session.gap_task and not session.gap_task.done():
        if session.gap_slot == session.next_seq:
            return
        session.gap_task.cancel()
    session.gap_slot = session.next_seq
    session.gap_task = asyncio.create_task(_gap_expire(session, session.next_seq))


async def _gap_expire(session: Session, slot: int):
    await asyncio.sleep(session.gap_timeout_s)
    if (
        session.pumping
        or session.next_seq != slot
        or slot in session.pending
        or not session.pending
    ):
        return _arm_gap(session)

    old = session.next_seq
    session.next_seq = min(session.pending)
    logger.info("gave up seq slots %s..%s", old, session.next_seq - 1)
    _kick(session)


def reset_registry():
    for session in list(SESSIONS.values()):
        for task in (session.gap_task, session.ext.get("pump")):
            if task is not None and not task.done():
                task.cancel()
    SESSIONS.clear()