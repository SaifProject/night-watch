import asyncio
import json
import random
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import pytest_asyncio

from app.main import app
from app import sequencer
from app.models import ack

RECORDED = []
DHAKA = timezone(timedelta(hours=6))

CUSTOMER = {
    "id": "C-1",
    "segment": "GENERAL",
    "age_band": "26-35",
    "account_age_days": 100,
    "last_active_days": 1,
    "avg_monthly_out": 10000,
    "home_geo": "Dhaka",
}


async def recording_processor(session, event):
    RECORDED.append((session.session_id, event["seq"]))
    return 200, ack()


@pytest_asyncio.fixture(autouse=True)
async def _setup():
    RECORDED.clear()
    sequencer.reset_registry()
    sequencer.set_processor(recording_processor)
    yield
    sequencer.reset_registry()


@pytest_asyncio.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


def _ts(seq):
    base = datetime(2026, 12, 10, 22, 30, 0, tzinfo=DHAKA)
    return (base + timedelta(seconds=int(seq))).isoformat()


def envelope(seq, typ, session_id="S1"):
    return {
        "session_id": session_id,
        "seq": seq,
        "type": typ,
        "ts": _ts(seq),
        "received_at": _ts(seq),
    }


def start_event(session_id="S1", gap_timeout_ms=250, seq=1):
    ev = envelope(seq, "SESSION_START", session_id)
    ev["config"] = {
        "night_start": "2026-12-10T22:00:00+06:00",
        "night_end": "2026-12-11T06:00:00+06:00",
        "hold_capacity_per_hour": 10,
        "gap_timeout_ms": gap_timeout_ms,
        "accounts": [
            {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
            {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
        ],
        "rules": {},
    }
    return ev


def login_event(seq, session_id="S1", success=True):
    ev = envelope(seq, "LOGIN", session_id)
    ev.update({
        "customer": dict(CUSTOMER),
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": success,
    })
    return ev


def transfer_event(
    seq,
    session_id="S1",
    amount=1000,
    account_id="A-1",
    rail="NPSB",
    cp_account="A-2",
    first_seen="2026-12-01",
    memo=None,
):
    ev = envelope(seq, "TRANSFER", session_id)
    ev.update({
        "customer": dict(CUSTOMER),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": cp_account,
            "bank": "B",
            "name": "N",
            "first_seen": first_seen,
        },
    })
    if memo is not None:
        ev["memo"] = memo
    return ev


def salary_event(seq, session_id="S1", amount=50000, account_id="A-1"):
    ev = envelope(seq, "SALARY_CREDIT", session_id)
    ev.update({
        "customer": dict(CUSTOMER),
        "account_id": account_id,
        "amount": amount,
        "source": "EMP",
    })
    return ev


def card_event(seq, session_id="S1"):
    ev = envelope(seq, "CARD_TXN", session_id)
    ev.update({
        "customer": dict(CUSTOMER),
        "account_id": "A-1",
        "amount": 100,
        "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "X", "country": "BD"},
        "entry_mode": "ONLINE",
    })
    return ev


def mfs_event(seq, session_id="S1", memo=None):
    ev = envelope(seq, "MFS_CASHOUT", session_id)
    ev.update({
        "customer": dict(CUSTOMER),
        "account_id": "A-1",
        "amount": 100,
        "agent_id": "AG-1",
        "geo": "Dhaka",
    })
    if memo is not None:
        ev["memo"] = memo
    return ev


async def post_event(client, ev):
    return await client.post("/decide", content=json.dumps(ev))


async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


@pytest.mark.parametrize("raw", [b"garbage", b"[]", b'"x"', b'{"x": NaN}', b"\xff"])
async def test_malformed_bodies(client, raw):
    r = await client.post("/decide", content=raw)
    assert r.status_code == 400
    assert r.json() == {"error": "MALFORMED_JSON"}


@pytest.mark.parametrize("field", ["session_id", "seq", "type", "ts", "received_at"])
@pytest.mark.parametrize("mode", ["absent", "null"])
async def test_missing_envelope(client, field, mode):
    ev = start_event()
    if mode == "absent":
        ev.pop(field)
    else:
        ev[field] = None
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "MISSING_FIELD"}


async def test_missing_customer(client):
    ev = login_event(2)
    ev.pop("customer")
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "MISSING_FIELD"}


async def test_missing_customer_segment(client):
    ev = login_event(2)
    ev["customer"]["segment"] = None
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "MISSING_FIELD"}


async def test_missing_first_seen_key(client):
    ev = transfer_event(2)
    ev["counterparty"].pop("first_seen")
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "MISSING_FIELD"}


async def test_missing_merchant_country(client):
    ev = card_event(2)
    ev["merchant"].pop("country")
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "MISSING_FIELD"}


async def test_missing_config_accounts(client):
    ev = start_event()
    ev["config"].pop("accounts")
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "MISSING_FIELD"}


async def test_first_seen_null_ok(client):
    await post_event(client, start_event())
    r = await post_event(client, transfer_event(2, first_seen=None))
    assert r.status_code == 200


async def test_memo_absent_and_null_ok(client):
    await post_event(client, start_event())
    r1 = await post_event(client, mfs_event(2))
    assert r1.status_code == 200
    ev = mfs_event(3)
    ev["memo"] = None
    r2 = await post_event(client, ev)
    assert r2.status_code == 200


@pytest.mark.parametrize("amount", [True, 1.5, 100.0, "100", 0, -5])
async def test_invalid_amount(client, amount):
    r = await post_event(client, transfer_event(2, amount=amount))
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}


async def test_invalid_rail(client):
    r = await post_event(client, transfer_event(2, rail="FOO"))
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}


async def test_invalid_ts_space(client):
    ev = start_event()
    ev["ts"] = "2026-12-10 22:30:00"
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}


async def test_invalid_ts_no_offset(client):
    ev = start_event()
    ev["ts"] = "2026-12-10T22:30:00"
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}


async def test_invalid_success(client):
    r = await post_event(client, login_event(2, success="true"))
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}


async def test_invalid_segment(client):
    ev = login_event(2)
    ev["customer"]["segment"] = "VIP"
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}


async def test_invalid_age_band(client):
    ev = login_event(2)
    ev["customer"]["age_band"] = "99+"
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}


async def test_invalid_seq_zero(client):
    ev = start_event()
    ev["seq"] = 0
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}


async def test_invalid_seq_string(client):
    ev = start_event()
    ev["seq"] = "3"
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}


async def test_invalid_first_seen_format(client):
    r = await post_event(client, transfer_event(2, first_seen="10-12-2026"))
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}


async def test_invalid_customer_not_object(client):
    ev = login_event(2)
    ev["customer"] = "x"
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}


async def test_session_start_seq_two(client):
    r = await post_event(client, start_event(seq=2))
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}


@pytest.mark.parametrize("typ", ["FOO", "transfer", 5])
async def test_unknown_type(client, typ):
    ev = start_event()
    ev["type"] = typ
    r = await post_event(client, ev)
    assert r.status_code == 400
    assert r.json() == {"error": "UNKNOWN_TYPE"}


async def test_unknown_session(client):
    r = await post_event(client, login_event(2))
    assert r.status_code == 400
    assert r.json() == {"error": "UNKNOWN_SESSION"}


async def test_unknown_account(client):
    await post_event(client, start_event())
    r = await post_event(client, transfer_event(2, account_id="A-9"))
    assert r.status_code == 400
    assert r.json() == {"error": "UNKNOWN_ACCOUNT"}


async def test_unknown_internal_counterparty(client):
    await post_event(client, start_event())
    r = await post_event(client, transfer_event(2, rail="INTERNAL", cp_account="A-9"))
    assert r.status_code == 400
    assert r.json() == {"error": "UNKNOWN_ACCOUNT"}


async def test_npsb_unknown_counterparty_ok(client):
    await post_event(client, start_event())
    r = await post_event(client, transfer_event(2, rail="NPSB", cp_account="A-9"))
    assert r.status_code == 200


async def test_out_of_order_wave(client):
    await post_event(client, start_event(gap_timeout_ms=300))
    await post_event(client, login_event(2))

    async def send(seq):
        return await post_event(client, login_event(seq))

    t4 = asyncio.create_task(send(4))
    await asyncio.sleep(0.05)
    t3 = asyncio.create_task(send(3))
    r4, r3 = await asyncio.gather(t4, t3)
    assert r4.status_code == 200
    assert r3.status_code == 200
    assert [seq for sid, seq in RECORDED if sid == "S1"] == [1, 2, 3, 4]


async def test_gap_timeout(client):
    await post_event(client, start_event(gap_timeout_ms=300))
    t0 = time.monotonic()
    r3 = await post_event(client, login_event(3))
    elapsed = time.monotonic() - t0
    assert r3.status_code == 200
    assert 0.25 <= elapsed <= 2.0

    r2 = await post_event(client, login_event(2))
    assert r2.status_code == 409
    assert r2.json() == {"error": "STALE_SEQ"}

    r3b = await post_event(client, login_event(3))
    assert r3b.status_code == 200
    assert r3b.json() == r3.json()


async def test_gap_cancelled(client):
    await post_event(client, start_event(gap_timeout_ms=300))
    t3 = asyncio.create_task(post_event(client, login_event(3)))
    await asyncio.sleep(0.1)
    t2 = asyncio.create_task(post_event(client, login_event(2)))
    r3, r2 = await asyncio.gather(t3, t2)
    assert r3.status_code == 200
    assert r2.status_code == 200
    assert [seq for sid, seq in RECORDED if sid == "S1"] == [1, 2, 3]


async def test_inflight_duplicate(client):
    await post_event(client, start_event(gap_timeout_ms=300))
    ev3 = login_event(3)
    t1 = asyncio.create_task(post_event(client, ev3))
    t2 = asyncio.create_task(post_event(client, ev3))
    await asyncio.sleep(0.05)
    rseq2 = await post_event(client, login_event(2))
    assert rseq2.status_code == 200
    r1, r2 = await asyncio.gather(t1, t2)
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json() == r2.json()
    assert [seq for sid, seq in RECORDED if sid == "S1"] == [1, 2, 3]


async def test_stored_duplicate_and_mismatch(client):
    await post_event(client, start_event())
    ev = transfer_event(2, amount=1000)
    r1 = await post_event(client, ev)
    assert r1.status_code == 200

    ev2 = json.loads(json.dumps(ev))
    ev2["received_at"] = _ts(99)
    r2 = await post_event(client, ev2)
    assert r2.status_code == 200
    assert r2.json() == r1.json()

    ev3 = json.loads(json.dumps(ev))
    ev3["amount"] = 2000
    r3 = await post_event(client, ev3)
    assert r3.status_code == 409
    assert r3.json() == {"error": "PAYLOAD_MISMATCH"}


async def test_pending_mismatch(client):
    await post_event(client, start_event(session_id="S2", gap_timeout_ms=300))
    ev = transfer_event(3, session_id="S2", amount=1000)
    t = asyncio.create_task(post_event(client, ev))
    await asyncio.sleep(0.05)

    ev2 = json.loads(json.dumps(ev))
    ev2["amount"] = 2000
    r = await post_event(client, ev2)
    assert r.status_code == 409
    assert r.json() == {"error": "PAYLOAD_MISMATCH"}

    r1 = await t
    assert r1.status_code == 200


async def test_400_does_not_consume_seq(client):
    await post_event(client, start_event())
    bad = login_event(2, success="true")
    rbad = await post_event(client, bad)
    assert rbad.status_code == 400
    assert rbad.json() == {"error": "INVALID_FIELD"}

    good = login_event(2)
    rgood = await post_event(client, good)
    assert rgood.status_code == 200
    assert [seq for sid, seq in RECORDED if sid == "S1"] == [1, 2]


async def test_422_stored_duplicate(client):
    async def fail_processor(session, event):
        if event["seq"] == 2:
            return 422, {"error": "COMPILATION_FAILED"}
        return 200, ack()

    sequencer.set_processor(fail_processor)
    await post_event(client, start_event())
    r1 = await post_event(client, login_event(2))
    assert r1.status_code == 422
    assert r1.json() == {"error": "COMPILATION_FAILED"}

    r2 = await post_event(client, login_event(2))
    assert r2.status_code == 422
    assert r2.json() == {"error": "COMPILATION_FAILED"}


async def test_processor_crash_isolated(client):
    async def crash_processor(session, event):
        if session.session_id == "S1" and event["seq"] == 2:
            raise RuntimeError("boom")
        return 200, ack()

    sequencer.set_processor(crash_processor)
    await post_event(client, start_event(session_id="S1"))
    r = await post_event(client, login_event(2, session_id="S1"))
    assert r.status_code == 200
    assert r.json()["decision"] == "ACK"

    await post_event(client, start_event(session_id="S2"))
    r2 = await post_event(client, login_event(2, session_id="S2"))
    assert r2.status_code == 200
    assert r2.json()["decision"] == "ACK"


async def test_rush(client):
    await post_event(client, start_event(gap_timeout_ms=1000))
    seqs = list(range(2, 32))
    random.Random(0).shuffle(seqs)
    tasks = [asyncio.create_task(post_event(client, login_event(s))) for s in seqs]
    results = await asyncio.gather(*tasks)
    assert all(r.status_code == 200 for r in results)
    assert [seq for sid, seq in RECORDED if sid == "S1"] == list(range(1, 32))


async def test_isolation(client):
    await post_event(client, start_event(session_id="S1"))
    await post_event(client, start_event(session_id="S2"))
    r1, r2 = await asyncio.gather(
        post_event(client, login_event(2, session_id="S1")),
        post_event(client, login_event(2, session_id="S2")),
    )
    assert r1.status_code == 200
    assert r2.status_code == 200

    r3 = await post_event(client, login_event(2, session_id="S3"))
    assert r3.status_code == 400
    assert r3.json() == {"error": "UNKNOWN_SESSION"}