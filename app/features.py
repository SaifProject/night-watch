from dataclasses import dataclass
from typing import Any, Iterable

from app.models import Session, MONEY_OUT
from app.time_utils import epoch, floor_minutes, dhaka_hour, days_since_dhaka


@dataclass(frozen=True)
class FeatureDef:
    name: str
    kind: str
    types: tuple[str, ...]
    key: str
    window_min: int | None
    include_current: bool
    value_field: str | None
    filter: str | None


FEATURE_REGISTRY: dict[str, FeatureDef] = {
    "f.agents_90m": FeatureDef("f.agents_90m", "distinct", ("MFS_CASHOUT",), "account_id", 90, True, "agent_id", None),
    "f.bills_20m": FeatureDef("f.bills_20m", "count", ("BILL_PAY",), "account_id", 20, False, None, None),
    "f.card_30m": FeatureDef("f.card_30m", "count", ("CARD_TXN",), "card_id", 30, False, None, None),
    "f.card_cnt_5m": FeatureDef("f.card_cnt_5m", "count", ("CARD_TXN",), "card_id", 5, False, None, None),
    "f.card_count_10m": FeatureDef("f.card_count_10m", "count", ("CARD_TXN",), "card_id", 10, False, None, None),
    "f.card_max_120m": FeatureDef("f.card_max_120m", "max", ("CARD_TXN",), "card_id", 120, True, None, None),
    "f.card_max_30m": FeatureDef("f.card_max_30m", "max", ("CARD_TXN",), "card_id", 30, False, None, None),
    "f.card_txn_15m": FeatureDef("f.card_txn_15m", "count", ("CARD_TXN",), "card_id", 15, False, None, None),
    "f.cash_count_60m": FeatureDef("f.cash_count_60m", "count", ("MFS_CASHOUT",), "customer.id", 60, False, None, None),
    "f.cash_max_45m": FeatureDef("f.cash_max_45m", "max", ("MFS_CASHOUT",), "account_id", 45, False, None, None),
    "f.cashouts_10m": FeatureDef("f.cashouts_10m", "count", ("MFS_CASHOUT",), "account_id", 10, False, None, None),
    "f.cp_senders_30m": FeatureDef("f.cp_senders_30m", "distinct", ("TRANSFER",), "counterparty.account_id", 30, True, "account_id", None),
    "f.cust_amt_60m": FeatureDef("f.cust_amt_60m", "sum", ("TRANSFER", "LOGIN"), "customer.id", 60, False, None, None),
    "f.dev_big_60m": FeatureDef("f.dev_big_60m", "count", ("TRANSFER", "MFS_CASHOUT"), "device_id", 60, False, None, "amount>=10000"),
    "f.dev_fail_30m": FeatureDef("f.dev_fail_30m", "count", ("LOGIN",), "device_id", 30, False, None, "success==false"),
    "f.dev_people_60m": FeatureDef("f.dev_people_60m", "distinct", ("LOGIN", "TRANSFER"), "device_id", 60, False, "customer.id", None),
    "f.devices_60m": FeatureDef("f.devices_60m", "distinct", ("LOGIN",), "customer.id", 60, False, "device_id", None),
    "f.failed_25m": FeatureDef("f.failed_25m", "count", ("LOGIN",), "customer.id", 25, False, None, "success==false"),
    "f.failed_logins_20m": FeatureDef("f.failed_logins_20m", "count", ("LOGIN",), "customer.id", 20, False, None, "success==false"),
    "f.failed_logins_30m": FeatureDef("f.failed_logins_30m", "count", ("LOGIN",), "customer.id", 30, False, None, "success==false"),
    "f.failed_logins_45m": FeatureDef("f.failed_logins_45m", "count", ("LOGIN",), "customer.id", 45, False, None, "success==false"),
    "f.failed_logins_60m": FeatureDef("f.failed_logins_60m", "count", ("LOGIN",), "customer.id", 60, False, None, "success==false"),
    "f.last_memo": FeatureDef("f.last_memo", "latest", ("TRANSFER",), "account_id", None, False, "memo", None),
    "f.last_out_memo": FeatureDef("f.last_out_memo", "latest", ("TRANSFER", "MFS_CASHOUT"), "account_id", None, False, "memo", None),
    "f.last_reset_method": FeatureDef("f.last_reset_method", "latest", ("PASSWORD_RESET",), "customer.id", None, False, "method", None),
    "f.mins_since_device_change": FeatureDef("f.mins_since_device_change", "mins_since", ("DEVICE_CHANGE",), "customer.id", None, False, None, None),
    "f.mins_since_fail": FeatureDef("f.mins_since_fail", "mins_since", ("LOGIN",), "customer.id", None, False, None, "success==false"),
    "f.mins_since_login": FeatureDef("f.mins_since_login", "mins_since", ("LOGIN",), "customer.id", None, False, None, "success==true"),
    "f.mins_since_out": FeatureDef("f.mins_since_out", "mins_since", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", None, False, None, None),
    "f.mins_since_reset": FeatureDef("f.mins_since_reset", "mins_since", ("PASSWORD_RESET",), "customer.id", None, False, None, None),
    "f.mins_since_sim_swap": FeatureDef("f.mins_since_sim_swap", "mins_since", ("SIM_SWAP",), "customer.id", None, False, None, None),
    "f.new_device": FeatureDef("f.new_device", "latest", ("DEVICE_CHANGE",), "customer.id", None, False, "new_device_id", None),
    "f.out_cnt_60m": FeatureDef("f.out_cnt_60m", "count", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 60, False, None, None),
    "f.out_count_10m": FeatureDef("f.out_count_10m", "count", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 10, False, None, None),
    "f.out_count_15m": FeatureDef("f.out_count_15m", "count", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 15, False, None, None),
    "f.out_count_20m": FeatureDef("f.out_count_20m", "count", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 20, False, None, None),
    "f.out_count_25m": FeatureDef("f.out_count_25m", "count", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 25, False, None, None),
    "f.out_count_30m": FeatureDef("f.out_count_30m", "count", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 30, False, None, None),
    "f.out_new_sum_90m": FeatureDef("f.out_new_sum_90m", "sum", ("TRANSFER",), "account_id", 90, False, None, "counterparty.first_seen missing/null"),
    "f.out_sum_30m_inc": FeatureDef("f.out_sum_30m_inc", "sum", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 30, True, None, None),
    "f.out_sum_15m": FeatureDef("f.out_sum_15m", "sum", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 15, False, None, None),
    "f.out_sum_30m": FeatureDef("f.out_sum_30m", "sum", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 30, False, None, None),
    "f.out_sum_60m": FeatureDef("f.out_sum_60m", "sum", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 60, False, None, None),
    "f.out_sum_90m": FeatureDef("f.out_sum_90m", "sum", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 90, False, None, None),
    "f.payers_60m": FeatureDef("f.payers_60m", "distinct", ("TRANSFER",), "counterparty.account_id", 60, False, "account_id", None),
    "f.senders_15m": FeatureDef("f.senders_15m", "distinct", ("TRANSFER",), "counterparty.account_id", 15, True, "account_id", None),
    "f.senders_to_cp_60m": FeatureDef("f.senders_to_cp_60m", "distinct", ("TRANSFER",), "counterparty.account_id", 60, True, "account_id", None),
    "f.small_card_10m": FeatureDef("f.small_card_10m", "count", ("CARD_TXN",), "card_id", 10, False, None, "amount<=100"),
    "f.tr_max_60m": FeatureDef("f.tr_max_60m", "max", ("TRANSFER",), "account_id", 60, False, None, None),
}

BUILTIN_FACTS = (
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
)

KNOWN_FACTS = frozenset(BUILTIN_FACTS) | frozenset(FEATURE_REGISTRY.keys())


class History:
    def __init__(self):
        self._events: dict[int, dict] = {}

    def record(self, seq: int, event: dict) -> None:
        self._events[seq] = event

    def lookup(self, seq: int) -> dict | None:
        return self._events.get(seq)

    def iter_events(self):
        for seq in sorted(self._events):
            yield seq, self._events[seq]


def _resolve(event: dict, dotted: str) -> tuple[bool, Any]:
    cur: Any = event
    for part in dotted.split("."):
        if not isinstance(cur, dict):
            return False, None
        if part not in cur:
            return False, None
        cur = cur[part]
        if cur is None:
            return False, None
    return True, cur


def _passes_filter(event: dict, filter_name: str | None) -> bool:
    if filter_name is None or filter_name == "-":
        return True
    if filter_name == "amount>=10000":
        present, value = _resolve(event, "amount")
        return present and type(value) is int and value >= 10000
    if filter_name == "amount<=100":
        present, value = _resolve(event, "amount")
        return present and type(value) is int and value <= 100
    if filter_name == "success==false":
        present, value = _resolve(event, "success")
        return present and type(value) is bool and value is False
    if filter_name == "success==true":
        present, value = _resolve(event, "success")
        return present and type(value) is bool and value is True
    if filter_name == "counterparty.first_seen missing/null":
        present_cp, _ = _resolve(event, "counterparty")
        if not present_cp:
            return True
        present_fs, _ = _resolve(event, "counterparty.first_seen")
        return not present_fs
    return False


def _in_window(ts: str, current_epoch: int, window_min: int | None) -> bool:
    if window_min is None:
        return True
    e = epoch(ts)
    return current_epoch - (window_min * 60) <= e <= current_epoch


def _compute_feature(fd: FeatureDef, session: Session, event: dict) -> Any:
    try:
        current_present, current_key = _resolve(event, fd.key)
        if not current_present:
            return None

        current_epoch = epoch(event.get("ts", ""))
        matched: list[dict] = []

        for _, past in session.history.iter_events():
            if past.get("type") not in fd.types:
                continue
            present, past_key = _resolve(past, fd.key)
            if not present:
                continue
            if past_key != current_key:
                continue
            if not _passes_filter(past, fd.filter):
                continue
            if not _in_window(past.get("ts", ""), current_epoch, fd.window_min):
                continue
            matched.append(past)

        if fd.include_current and event.get("type") in fd.types and _passes_filter(event, fd.filter):
            matched.append(event)

        if fd.kind == "count":
            return len(matched)

        if fd.kind == "sum":
            total = 0
            for ev in matched:
                amount = ev.get("amount")
                if type(amount) is int:
                    total += amount
            return total

        if fd.kind == "max":
            values = [ev.get("amount") for ev in matched if type(ev.get("amount")) is int]
            return max(values) if values else None

        if fd.kind == "distinct":
            seen: set[tuple[str, Any]] = set()
            for ev in matched:
                if fd.value_field is None:
                    continue
                present, value = _resolve(ev, fd.value_field)
                if not present:
                    continue
                try:
                    seen.add((type(value).__name__, value))
                except TypeError:
                    seen.add((type(value).__name__, repr(value)))
            return len(seen)

        if fd.kind == "latest":
            if not matched:
                return None
            latest = max(matched, key=lambda ev: epoch(ev.get("ts", "")))
            if fd.value_field is None:
                return None
            present, value = _resolve(latest, fd.value_field)
            return value if present else None

        if fd.kind == "mins_since":
            if not matched:
                return None
            latest = max(matched, key=lambda ev: epoch(ev.get("ts", "")))
            return floor_minutes(event.get("ts", ""), latest.get("ts", ""))

        return None
    except Exception:
        return None


def _compute_builtin(name: str, session: Session, event: dict) -> Any:
    try:
        if name == "account.balance":
            if event.get("type") not in MONEY_OUT:
                return None
            present, acct = _resolve(event, "account_id")
            if not present or session.ledger is None:
                return None
            return session.ledger.available(acct)

        if name == "txn.hour":
            if event.get("type") not in MONEY_OUT:
                return None
            return dhaka_hour(event.get("ts", ""))

        if name == "txn.geo_is_home":
            if event.get("type") not in MONEY_OUT:
                return None
            present_geo, geo = _resolve(event, "geo")
            if not present_geo:
                return None
            present_home, home = _resolve(event, "customer.home_geo")
            if not present_home:
                return None
            return bool(geo == home)

        if name == "txn.amount_pct_of_monthly_avg":
            if event.get("type") not in MONEY_OUT:
                return None
            present_amt, amount = _resolve(event, "amount")
            if not present_amt or type(amount) is not int:
                return None
            present_avg, avg = _resolve(event, "customer.avg_monthly_out")
            if not present_avg or type(avg) is not int:
                return None
            return (amount * 100) // max(1, avg)

        if name == "counterparty.is_new":
            if event.get("type") != "TRANSFER":
                return None
            present_cp, _ = _resolve(event, "counterparty")
            if not present_cp:
                return None
            present_fs, _ = _resolve(event, "counterparty.first_seen")
            return not present_fs

        if name == "counterparty.first_seen_days":
            if event.get("type") != "TRANSFER":
                return None
            present_fs, first_seen = _resolve(event, "counterparty.first_seen")
            if not present_fs or not isinstance(first_seen, str):
                return None
            return days_since_dhaka(event.get("ts", ""), first_seen)

        if name == "counterparty.confirmed_fraud":
            if event.get("type") != "TRANSFER":
                return None
            present_payee, payee = _resolve(event, "counterparty.account_id")
            if not present_payee or session.ledger is None:
                return None
            return bool(session.ledger.payee_confirmed_fraud(payee))

        if name == "counterparty.mins_since_beneficiary_add":
            if event.get("type") != "TRANSFER":
                return None
            present_cust, cust_id = _resolve(event, "customer.id")
            present_payee, payee = _resolve(event, "counterparty.account_id")
            if not present_cust or not present_payee:
                return None
            best_epoch: int | None = None
            best_ts: str | None = None
            for _, past in session.history.iter_events():
                if past.get("type") != "BENEFICIARY_ADD":
                    continue
                present_pcust, pcust = _resolve(past, "customer.id")
                present_pben, pben = _resolve(past, "beneficiary.account_id")
                if not present_pcust or not present_pben:
                    continue
                if pcust != cust_id or pben != payee:
                    continue
                ts = past.get("ts", "")
                e = epoch(ts)
                if best_epoch is None or e > best_epoch:
                    best_epoch = e
                    best_ts = ts
            if best_ts is None:
                return None
            return floor_minutes(event.get("ts", ""), best_ts)

        return None
    except Exception:
        return None


def compute_facts(names: Iterable[str], session: Session, event: dict) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    for name in names:
        if name in facts:
            continue
        if name in FEATURE_REGISTRY:
            facts[name] = _compute_feature(FEATURE_REGISTRY[name], session, event)
        elif name in BUILTIN_FACTS:
            facts[name] = _compute_builtin(name, session, event)
    return facts