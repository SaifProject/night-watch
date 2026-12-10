from datetime import datetime, timedelta, timezone

import pytest

from app.models import EngineResult, Session, ack
from app.time_utils import (
    days_since_dhaka,
    dhaka_date,
    dhaka_hour,
    epoch,
    floor_minutes,
    hour_bucket,
)
from app.features import (
    BUILTIN_FACTS,
    FEATURE_REGISTRY,
    KNOWN_FACTS,
    compute_facts,
)
from app.ledger import Ledger, apply_verdict, init_session_state, process_money


_DHAKA = timezone(timedelta(hours=6))


def _ts(sec):
    return (datetime(2026, 12, 10, 22, 0, 0, tzinfo=_DHAKA) + timedelta(seconds=sec)).isoformat()


def _sess(accounts=("A-1", "A-2"), balances=(100000, 5000), gap_ms=1500, cap=10):
    cfg = {
        "night_start": _ts(0),
        "night_end": _ts(3600 * 8),
        "hold_capacity_per_hour": cap,
        "gap_timeout_ms": gap_ms,
        "accounts": [
            {"account_id": a, "customer_id": f"C-{i}", "balance": b}
            for i, (a, b) in enumerate(zip(accounts, balances))
        ],
        "rules": {},
    }
    s = Session(
        session_id="T",
        config=cfg,
        account_ids=frozenset(accounts),
        gap_timeout_s=gap_ms / 1000.0,
    )
    init_session_state(s)
    return s


def _cust():
    return {
        "id": "C-0",
        "segment": "GENERAL",
        "age_band": "26-35",
        "account_age_days": 100,
        "last_active_days": 1,
        "avg_monthly_out": 10000,
        "home_geo": "Dhaka",
    }


def _transfer(seq, acct="A-1", amount=1000, rail="NPSB", cp="A-2", first_seen="2026-12-01", memo=None, sec=None):
    ev = {
        "session_id": "T",
        "seq": seq,
        "type": "TRANSFER",
        "ts": _ts(seq if sec is None else sec),
        "received_at": _ts(seq if sec is None else sec),
        "customer": _cust(),
        "account_id": acct,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen},
    }
    if memo is not None:
        ev["memo"] = memo
    return ev


def _login(seq, ok=True, dev="D-1", sec=None):
    return {
        "session_id": "T",
        "seq": seq,
        "type": "LOGIN",
        "ts": _ts(seq if sec is None else sec),
        "received_at": _ts(seq if sec is None else sec),
        "customer": _cust(),
        "device_id": dev,
        "geo": "Dhaka",
        "success": ok,
    }


def _cashout(seq, acct="A-1", amount=1000, agent_id="AG-1", dev="D-1", sec=None, memo=None):
    ev = {
        "session_id": "T",
        "seq": seq,
        "type": "MFS_CASHOUT",
        "ts": _ts(seq if sec is None else sec),
        "received_at": _ts(seq if sec is None else sec),
        "customer": _cust(),
        "account_id": acct,
        "amount": amount,
        "agent_id": agent_id,
        "device_id": dev,
        "geo": "Dhaka",
    }
    if memo is not None:
        ev["memo"] = memo
    return ev


def _card(seq, amount, card_id="C-1", sec=None, acct="A-1"):
    return {
        "session_id": "T",
        "seq": seq,
        "type": "CARD_TXN",
        "ts": _ts(seq if sec is None else sec),
        "received_at": _ts(seq if sec is None else sec),
        "customer": _cust(),
        "account_id": acct,
        "card_id": card_id,
        "amount": amount,
        "device_id": "D-1",
        "geo": "Dhaka",
    }


def _bill(seq, amount, acct="A-1", sec=None):
    return {
        "session_id": "T",
        "seq": seq,
        "type": "BILL_PAY",
        "ts": _ts(seq if sec is None else sec),
        "received_at": _ts(seq if sec is None else sec),
        "customer": _cust(),
        "account_id": acct,
        "amount": amount,
    }


def _engine(decision="APPROVE", reasons=None, matched=None, freeze=False, facts=None):
    return EngineResult(
        decision=decision,
        reason_codes=reasons or ["NONE"],
        matched_rules=matched or [],
        freeze=freeze,
        facts=facts or {},
    )


def _recorder(session, event):
    session.history.record(event["seq"], event)


def test_time_utils():
    assert isinstance(epoch("2026-12-10T22:30:00+06:00"), int)
    assert epoch("2026-12-10T22:30:00+06:00") == epoch("2026-12-10T16:30:00Z")
    assert dhaka_hour("2026-12-10T22:30:00+06:00") == 22
    assert dhaka_hour("2026-12-10T22:30:00Z") == 4
    assert dhaka_date("2026-12-10T22:30:00Z").isoformat() == "2026-12-11"
    assert hour_bucket("2026-12-10T22:30:00+06:00") == ("2026-12-10", 22)
    assert floor_minutes("2026-12-10T22:30:00+06:00", "2026-12-10T22:00:00+06:00") == 30
    assert floor_minutes(_ts(30), _ts(0)) == 0
    assert floor_minutes(_ts(89), _ts(0)) == 1
    assert floor_minutes(_ts(90), _ts(0)) == 1
    assert days_since_dhaka("2026-12-10T22:30:00+06:00", "2026-12-01") == 9
    assert days_since_dhaka("2026-12-10T22:30:00+06:00", "2026-12-20") == -10


def test_registry():
    assert len(FEATURE_REGISTRY) == 49
    assert len(BUILTIN_FACTS) == 8
    assert BUILTIN_FACTS == (
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    )
    assert KNOWN_FACTS == set(FEATURE_REGISTRY) | set(BUILTIN_FACTS)

    fd = FEATURE_REGISTRY["f.failed_logins_45m"]
    assert fd.kind == "count"
    assert fd.types == ("LOGIN",)
    assert fd.key == "customer.id"
    assert fd.window_min == 45
    assert fd.include_current is False
    assert fd.value_field is None
    assert fd.filter == "success==false"

    assert FEATURE_REGISTRY["f.agents_90m"].include_current is True
    assert FEATURE_REGISTRY["f.last_memo"].window_min is None
    assert FEATURE_REGISTRY["f.last_memo"].value_field == "memo"


def test_feature_window_count():
    s = _sess()
    _recorder(s, _login(1, ok=True, sec=0))
    _recorder(s, _login(2, ok=False, sec=30))
    _recorder(s, _login(3, ok=False, sec=90))
    cur = _login(4, ok=False, sec=120)
    got = compute_facts(
        ["f.failed_logins_45m", "f.failed_25m", "f.failed_logins_60m", "f.failed_logins_20m"],
        s,
        cur,
    )
    assert got["f.failed_logins_45m"] == 2
    assert got["f.failed_25m"] == 2
    assert got["f.failed_logins_60m"] == 2
    assert got["f.failed_logins_20m"] == 2

    s2 = _sess()
    _recorder(s2, _login(1, ok=True, sec=0))
    cur2 = _login(2, ok=True, sec=1800)
    assert compute_facts(["f.dev_fail_30m"], s2, cur2)["f.dev_fail_30m"] == 0
    assert compute_facts(["f.devices_60m"], s2, cur2)["f.devices_60m"] == 1
    cur3 = _login(3, ok=True, sec=3601)
    assert compute_facts(["f.devices_60m"], s2, cur3)["f.devices_60m"] == 0


def test_feature_sum_and_money_in_scope():
    s = _sess()
    _recorder(s, _transfer(1, amount=1000, sec=0))
    _recorder(s, _cashout(2, amount=2000, sec=60))
    _recorder(s, _bill(3, amount=3000, sec=1800))
    _recorder(
        s,
        {
            "session_id": "T",
            "seq": 4,
            "type": "SALARY_CREDIT",
            "ts": _ts(61),
            "received_at": _ts(61),
            "customer": _cust(),
            "account_id": "A-1",
            "amount": 99999,
        },
    )
    cur = _transfer(5, amount=500, sec=1800)
    assert compute_facts(["f.out_sum_30m"], s, cur)["f.out_sum_30m"] == 6000


def test_feature_include_current():
    s = _sess()
    cur = _transfer(1, amount=500, sec=0)
    got = compute_facts(["f.out_sum_30m_inc", "f.out_sum_30m"], s, cur)
    assert got["f.out_sum_30m_inc"] == 500
    assert got["f.out_sum_30m"] == 0

    s2 = _sess()
    cur_cash = _cashout(1, amount=100, agent_id="AG-1", sec=0)
    assert compute_facts(["f.agents_90m"], s2, cur_cash)["f.agents_90m"] == 1
    assert compute_facts(["f.agents_90m"], s2, _login(2, sec=0))["f.agents_90m"] is None


def test_feature_key_match_and_missing_current_key():
    s = _sess()
    _recorder(s, _transfer(1, cp="A-9", amount=1000, sec=0))
    cur = _transfer(2, cp="A-2", amount=500, sec=60)
    assert compute_facts(["f.out_new_sum_90m"], s, cur)["f.out_new_sum_90m"] == 0

    s2 = _sess()
    _recorder(s2, _transfer(1, cp="A-9", amount=1000, first_seen=None, sec=0))
    cur2 = _transfer(2, cp="A-9", amount=500, first_seen=None, sec=60)
    assert compute_facts(["f.out_new_sum_90m"], s2, cur2)["f.out_new_sum_90m"] == 1000

    s3 = _sess()
    _recorder(s3, _transfer(1, acct="A-1", amount=1000, sec=0))
    cur3 = _cashout(2, acct="A-1", amount=100, sec=120)
    assert compute_facts(["f.mins_since_out"], s3, cur3)["f.mins_since_out"] == 2
    cur4 = _cashout(3, acct="A-9", amount=100, sec=120)
    assert compute_facts(["f.mins_since_out"], s3, cur4)["f.mins_since_out"] is None
    assert compute_facts(["f.mins_since_out"], s3, _login(4, sec=120))["f.mins_since_out"] is None
    assert compute_facts(["f.out_sum_30m"], s3, _login(5, sec=120))["f.out_sum_30m"] is None


def test_feature_filters():
    s = _sess()
    _recorder(s, _card(1, 50, sec=0))
    _recorder(s, _card(2, 5000, sec=60))
    cur = _card(3, 100, sec=120)
    assert compute_facts(["f.small_card_10m"], s, cur)["f.small_card_10m"] == 1

    s2 = _sess()
    _recorder(s2, _transfer(1, amount=5000, sec=0))
    _recorder(s2, _transfer(2, amount=10000, sec=60))
    _recorder(s2, _cashout(3, amount=True, dev="D-1", sec=90))
    cur2 = _cashout(4, amount=15000, dev="D-1", sec=120)
    assert compute_facts(["f.dev_big_60m"], s2, cur2)["f.dev_big_60m"] == 1

    s3 = _sess()
    _recorder(s3, _transfer(1, amount=1000, cp="A-2", first_seen=None, sec=0))
    _recorder(s3, _transfer(2, amount=2000, cp="A-3", first_seen="2026-12-01", sec=30))
    cur3 = _transfer(3, amount=500, cp="A-2", sec=60)
    assert compute_facts(["f.out_new_sum_90m"], s3, cur3)["f.out_new_sum_90m"] == 1000


def test_feature_max_distinct_latest_mins_since():
    s = _sess()
    _recorder(s, _card(1, 100, sec=0))
    _recorder(s, _card(2, 300, sec=30))
    cur = _card(3, 200, sec=60)
    assert compute_facts(["f.card_max_120m"], s, cur)["f.card_max_120m"] == 300
    s_empty = _sess()
    assert compute_facts(["f.card_max_120m"], s_empty, _card(1, 500, sec=0))["f.card_max_120m"] == 500
    assert compute_facts(["f.card_max_30m"], s_empty, _card(2, 500, sec=0))["f.card_max_30m"] is None

    s2 = _sess()
    _recorder(s2, _login(1, dev="D-1", sec=0))
    _recorder(s2, _login(2, dev="D-2", sec=30))
    cur2 = _login(3, dev="D-1", sec=60)
    assert compute_facts(["f.devices_60m"], s2, cur2)["f.devices_60m"] == 2

    s3 = _sess()
    _recorder(s3, _transfer(1, acct="A-1", cp="A-2", sec=0))
    _recorder(s3, _transfer(2, acct="A-1", cp="A-2", sec=30))
    cur3 = _transfer(3, acct="A-1", cp="A-2", sec=60)
    assert compute_facts(["f.cp_senders_30m"], s3, cur3)["f.cp_senders_30m"] == 1

    s4 = _sess()
    e1 = _login(1, dev="D-1", sec=0)
    e2 = _login(2, dev="D-1", sec=30)
    e2["customer"]["id"] = "C-1"
    _recorder(s4, e1)
    _recorder(s4, e2)
    cur4 = _login(3, dev="D-1", sec=60)
    assert compute_facts(["f.dev_people_60m"], s4, cur4)["f.dev_people_60m"] == 2

    s5 = _sess()
    _recorder(s5, _transfer(1, memo="hi", sec=0))
    _recorder(s5, _transfer(2, memo="bye", sec=30))
    _recorder(s5, _transfer(3, memo=None, sec=60))
    cur5 = _transfer(4, memo="new", sec=90)
    assert compute_facts(["f.last_memo"], s5, cur5)["f.last_memo"] is None
    s5b = _sess()
    _recorder(s5b, _transfer(1, memo="hi", sec=0))
    _recorder(s5b, _transfer(2, memo="bye", sec=30))
    assert compute_facts(["f.last_memo"], s5b, cur5)["f.last_memo"] == "bye"

    s6 = _sess()
    _recorder(s6, _cashout(1, memo="cash", sec=0))
    _recorder(s6, _transfer(2, memo="tr", sec=30))
    cur6 = _transfer(3, memo="x", sec=60)
    assert compute_facts(["f.last_out_memo"], s6, cur6)["f.last_out_memo"] == "tr"
    s6b = _sess()
    _recorder(s6b, _transfer(2, memo="tr", sec=0))
    _recorder(s6b, _cashout(1, memo="cash", sec=30))
    assert compute_facts(["f.last_out_memo"], s6b, cur6)["f.last_out_memo"] == "cash"

    s7 = _sess()
    _recorder(
        s7,
        {
            "session_id": "T",
            "seq": 1,
            "type": "SIM_SWAP",
            "ts": _ts(0),
            "received_at": _ts(0),
            "customer": _cust(),
        },
    )
    cur7 = _transfer(2, sec=2700)
    assert compute_facts(["f.mins_since_sim_swap"], s7, cur7)["f.mins_since_sim_swap"] == 45
    assert compute_facts(["f.mins_since_sim_swap"], _sess(), cur7)["f.mins_since_sim_swap"] is None

    s8 = _sess()
    _recorder(s8, _login(1, ok=True, sec=0))
    _recorder(s8, _login(2, ok=False, sec=1200))
    cur8 = _transfer(3, sec=1800)
    assert compute_facts(["f.mins_since_login"], s8, cur8)["f.mins_since_login"] == 30
    _recorder(s8, _login(4, ok=True, sec=1500))
    assert compute_facts(["f.mins_since_login"], s8, cur8)["f.mins_since_login"] == 5


def test_builtin_facts():
    s = _sess()
    cur = _transfer(1, amount=1000, sec=0)
    assert compute_facts(["account.balance"], s, cur)["account.balance"] == 100000
    process_money(s, _transfer(2, amount=3000, sec=1), lambda _s, _e: _engine("APPROVE"))
    assert compute_facts(["account.balance"], s, _transfer(3, amount=1000, sec=2))["account.balance"] == 97000

    ev_hour = _transfer(4, sec=0)
    ev_hour["ts"] = "2026-12-10T23:15:00+06:00"
    assert compute_facts(["txn.hour"], s, ev_hour)["txn.hour"] == 23
    assert compute_facts(["txn.hour"], s, _login(5, sec=0))["txn.hour"] is None

    ev_geo = _transfer(6, sec=0)
    ev_geo["geo"] = "Dhaka"
    assert compute_facts(["txn.geo_is_home"], s, ev_geo)["txn.geo_is_home"] is True
    ev_geo2 = _transfer(7, sec=0)
    ev_geo2["geo"] = "Ctg"
    assert compute_facts(["txn.geo_is_home"], s, ev_geo2)["txn.geo_is_home"] is False
    assert compute_facts(["txn.geo_is_home"], s, _bill(8, 100, sec=0))["txn.geo_is_home"] is None

    ev_amt = _transfer(9, amount=50000, sec=0)
    assert compute_facts(["txn.amount_pct_of_monthly_avg"], s, ev_amt)["txn.amount_pct_of_monthly_avg"] == 500
    ev_amt0 = _transfer(10, amount=50000, sec=0)
    ev_amt0["customer"]["avg_monthly_out"] = 0
    assert compute_facts(["txn.amount_pct_of_monthly_avg"], s, ev_amt0)["txn.amount_pct_of_monthly_avg"] == 5000000

    ev_new = _transfer(11, first_seen=None, sec=0)
    assert compute_facts(["counterparty.is_new"], s, ev_new)["counterparty.is_new"] is True
    ev_old = _transfer(12, first_seen="2026-12-01", sec=0)
    assert compute_facts(["counterparty.is_new"], s, ev_old)["counterparty.is_new"] is False
    assert compute_facts(["counterparty.is_new"], s, _login(13, sec=0))["counterparty.is_new"] is None

    ev_days = _transfer(14, first_seen="2026-12-01", sec=0)
    ev_days["ts"] = "2026-12-10T22:00:00+06:00"
    assert compute_facts(["counterparty.first_seen_days"], s, ev_days)["counterparty.first_seen_days"] == 9
    assert compute_facts(["counterparty.first_seen_days"], s, _transfer(15, first_seen=None, sec=0))["counterparty.first_seen_days"] is None
    assert compute_facts(["counterparty.first_seen_days"], s, _login(16, sec=0))["counterparty.first_seen_days"] is None

    s.ledger.confirmed_fraud.add("A-2")
    assert compute_facts(["counterparty.confirmed_fraud"], s, _transfer(17, cp="A-2", sec=0))["counterparty.confirmed_fraud"] is True
    assert compute_facts(["counterparty.confirmed_fraud"], s, _transfer(18, cp="A-9", sec=0))["counterparty.confirmed_fraud"] is False
    assert compute_facts(["counterparty.confirmed_fraud"], s, _login(19, sec=0))["counterparty.confirmed_fraud"] is None

    s2 = _sess()
    _recorder(
        s2,
        {
            "session_id": "T",
            "seq": 1,
            "type": "BENEFICIARY_ADD",
            "ts": _ts(0),
            "received_at": _ts(0),
            "customer": _cust(),
            "beneficiary": {"account_id": "A-2"},
        },
    )
    cur2 = _transfer(2, cp="A-2", sec=1800)
    assert compute_facts(["counterparty.mins_since_beneficiary_add"], s2, cur2)["counterparty.mins_since_beneficiary_add"] == 30
    assert compute_facts(["counterparty.mins_since_beneficiary_add"], s2, _transfer(3, cp="A-9", sec=1800))["counterparty.mins_since_beneficiary_add"] is None


def test_compute_facts_order_unknown_and_non_money():
    s = _sess()
    cur = _transfer(1, amount=1000, sec=0)
    got = compute_facts(["f.out_sum_30m", "unknown.fact", "account.balance", "f.out_sum_30m"], s, cur)
    assert list(got.keys()) == ["f.out_sum_30m", "account.balance"]

    login = _login(2, sec=0)
    got2 = compute_facts(BUILTIN_FACTS, s, login)
    assert all(v is None for v in got2.values())


def test_ledger_direct():
    s = _sess()
    ledger: Ledger = s.ledger
    assert ledger.available("A-1") == 100000
    assert ledger.is_frozen("A-1") is False
    assert ledger.hold_used(_ts(0)) == 0
    assert ledger.payee_confirmed_fraud("A-2") is False

    ledger.credits["A-1"] = 500
    ledger.approved_debits["A-1"] = 200
    ledger.holds_total["A-1"] = 100
    assert ledger.available("A-1") == 100200
    ledger.hold_bucket_count[hour_bucket(_ts(0))] = 3
    assert ledger.hold_used(_ts(3600)) == 0
    assert ledger.hold_used(_ts(0)) == 3


def test_process_money_money_in_and_declines():
    s = _sess()
    ev = {
        "session_id": "T",
        "seq": 1,
        "type": "SALARY_CREDIT",
        "ts": _ts(0),
        "received_at": _ts(0),
        "customer": _cust(),
        "account_id": "A-1",
        "amount": 50000,
    }
    status, body = process_money(s, ev, lambda _s, _e: _engine("DECLINE"))
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["balance_after"] == 150000
    assert "explanation" in body
    assert "facts" not in body
    assert s.ledger.available("A-1") == 150000

    s2 = _sess()
    freeze_ev = _transfer(1, amount=1000, sec=0)
    status, body = process_money(
        s2,
        freeze_ev,
        lambda _s, _e: _engine("DECLINE", reasons=["ACCOUNT_TAKEOVER"], matched=["R-X"], freeze=True),
    )
    assert body["decision"] == "DECLINE"
    assert body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    status2, body2 = process_money(s2, _transfer(2, amount=1000, sec=1), lambda _s, _e: _engine("APPROVE"))
    assert status2 == 200
    assert body2["decision"] == "DECLINE"
    assert body2["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert body2["balance_after"] == 100000
    assert "facts" not in body2

    s3 = _sess()
    called = []
    status3, body3 = process_money(
        s3,
        _transfer(1, amount=200000, sec=0),
        lambda _s, _e: called.append(1) or _engine("APPROVE"),
    )
    assert called == []
    assert body3["decision"] == "DECLINE"
    assert body3["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body3["balance_after"] == 100000
    assert "facts" not in body3


def test_process_money_approve_hold_decline_freeze_capacity():
    s = _sess()
    ev = _transfer(1, amount=1000, sec=0)
    status, body = process_money(
        s,
        ev,
        lambda _s, _e: _engine("APPROVE", reasons=["NONE"], matched=["R-1"], facts={"f.out_sum_30m": 0}),
    )
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["balance_after"] == 99000
    assert body["facts"] == {"f.out_sum_30m": 0}
    assert "explanation" in body
    assert s.ledger.available("A-1") == 99000

    s2 = _sess()
    ev2 = _transfer(1, amount=1000, sec=0)
    status, body = process_money(
        s2,
        ev2,
        lambda _s, _e: _engine("HOLD", reasons=["ACCOUNT_TAKEOVER"], matched=["R-ATO-03"], facts={"f.mins_since_sim_swap": 15}),
    )
    assert body["decision"] == "HOLD"
    assert body["balance_after"] == 99000
    assert body["facts"] == {"f.mins_since_sim_swap": 15}
    hold = s2.ledger.open_holds[1]
    assert hold["account_id"] == "A-1"
    assert hold["amount"] == 1000
    assert hold["receiver_account_id"] is None
    assert s2.ledger.hold_bucket_count[hour_bucket(ev2["ts"])] == 1

    s3 = _sess()
    status, body = process_money(
        s3,
        _transfer(1, amount=1000, sec=0),
        lambda _s, _e: _engine("DECLINE", reasons=["ACCOUNT_TAKEOVER"], matched=["R-X"], freeze=True),
    )
    assert body["decision"] == "DECLINE"
    assert body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert body["balance_after"] == 100000
    status2, body2 = process_money(s3, _transfer(2, amount=1000, sec=1), lambda _s, _e: _engine("APPROVE"))
    assert body2["decision"] == "DECLINE"
    assert body2["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert body2["balance_after"] == 100000

    s4 = _sess()
    status, body = process_money(s4, _transfer(1, amount=1000, sec=0), lambda _s, _e: _engine("DECLINE"))
    assert body["actions"] == []

    s5 = _sess(cap=1)
    process_money(s5, _transfer(1, amount=1000, sec=0), lambda _s, _e: _engine("HOLD", matched=["R-H"]))
    status, body = process_money(s5, _transfer(2, amount=1000, sec=1), lambda _s, _e: _engine("HOLD", matched=["R-H2"]))
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert body["matched_rules"] == ["R-H2"]
    assert body["balance_after"] == 98000
    assert 2 not in s5.ledger.open_holds
    assert s5.ledger.hold_bucket_count[hour_bucket(_ts(0))] == 1

    s6 = _sess(cap=0)
    status, body = process_money(s6, _transfer(1, amount=1000, sec=0), lambda _s, _e: _engine("HOLD", matched=["R-H"]))
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert s6.ledger.open_holds == {}

    s7 = _sess(cap=10)
    status, body = process_money(s7, _transfer(1, amount=1000, sec=0), lambda _s, _e: _engine("DECLINE", matched=["R-D"]))
    assert body["decision"] == "DECLINE"


def test_process_money_internal_and_hold_resolution():
    s = _sess()
    ev = _transfer(1, amount=3000, rail="INTERNAL", acct="A-1", cp="A-2", sec=0)
    status, body = process_money(s, ev, lambda _s, _e: _engine("APPROVE"))
    assert body["balance_after"] == 97000
    assert s.ledger.available("A-1") == 97000
    assert s.ledger.available("A-2") == 8000
    assert s.ledger.approved_debits["A-1"] == 3000
    assert s.ledger.credits["A-2"] == 3000

    s2 = _sess()
    ev2 = _transfer(1, amount=3000, rail="INTERNAL", acct="A-1", cp="A-2", sec=0)
    process_money(s2, ev2, lambda _s, _e: _engine("HOLD"))
    assert s2.ledger.open_holds[1]["receiver_account_id"] == "A-2"
    _recorder(s2, ev2)
    status, body = apply_verdict(s2, {"ref_seq": 1, "verdict": "LEGIT"})
    assert status == 200
    assert s2.ledger.available("A-1") == 97000
    assert s2.ledger.available("A-2") == 8000
    assert 1 not in s2.ledger.open_holds

    s3 = _sess()
    ev3 = _transfer(1, amount=3000, rail="INTERNAL", acct="A-1", cp="A-2", sec=0)
    process_money(s3, ev3, lambda _s, _e: _engine("HOLD"))
    _recorder(s3, ev3)
    apply_verdict(s3, {"ref_seq": 1, "verdict": "FRAUD"})
    assert s3.ledger.available("A-1") == 100000
    assert s3.ledger.available("A-2") == 5000
    assert 1 not in s3.ledger.open_holds

    s4 = _sess()
    ev4 = _transfer(1, amount=1000, rail="NPSB", acct="A-1", cp="A-2", sec=0)
    process_money(s4, ev4, lambda _s, _e: _engine("HOLD"))
    _recorder(s4, ev4)
    apply_verdict(s4, {"ref_seq": 1, "verdict": "LEGIT"})
    assert s4.ledger.available("A-1") == 99000
    assert s4.ledger.available("A-2") == 5000

    s5 = _sess()
    ev5 = _transfer(1, amount=1000, rail="NPSB", acct="A-1", cp="A-2", sec=0)
    process_money(s5, ev5, lambda _s, _e: _engine("HOLD"))
    _recorder(s5, ev5)
    apply_verdict(s5, {"ref_seq": 1, "verdict": "FRAUD"})
    assert s5.ledger.available("A-1") == 100000
    assert s5.ledger.available("A-2") == 5000


def test_apply_verdict_fraud_flags_and_idempotence():
    s = _sess()
    ev = _transfer(1, acct="A-2", amount=999999, cp="A-9", sec=0)
    status, body = process_money(s, ev, lambda _s, _e: _engine("APPROVE"))
    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    _recorder(s, ev)
    status, body = apply_verdict(s, {"ref_seq": 1, "verdict": "FRAUD"})
    assert status == 200
    assert body == ack()
    assert s.ledger.payee_confirmed_fraud("A-9") is True
    assert compute_facts(["counterparty.confirmed_fraud"], s, _transfer(2, cp="A-9", sec=1))["counterparty.confirmed_fraud"] is True

    apply_verdict(s, {"ref_seq": 1, "verdict": "LEGIT"})
    assert s.ledger.payee_confirmed_fraud("A-9") is True

    status, body = apply_verdict(s, {"ref_seq": 999, "verdict": "FRAUD"})
    assert status == 200
    assert body == ack()

    s2 = _sess()
    login = _login(1, sec=0)
    _recorder(s2, login)
    status, body = apply_verdict(s2, {"ref_seq": 1, "verdict": "FRAUD"})
    assert status == 200
    assert body == ack()
    assert s2.ledger.confirmed_fraud == set()

    s3 = _sess()
    ev3 = _transfer(1, amount=1000, rail="NPSB", acct="A-1", cp="A-2", sec=0)
    process_money(s3, ev3, lambda _s, _e: _engine("HOLD"))
    _recorder(s3, ev3)
    before = dict(s3.ledger.open_holds)
    apply_verdict(s3, {"ref_seq": 1, "verdict": "FRAUD"})
    after_first = dict(s3.ledger.open_holds)
    apply_verdict(s3, {"ref_seq": 1, "verdict": "FRAUD"})
    after_second = dict(s3.ledger.open_holds)
    assert 1 in before
    assert 1 not in after_first
    assert after_second == after_first