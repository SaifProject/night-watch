from typing import Any, Callable

from app.models import EngineResult, Response, Session, ack, MONEY_IN, MONEY_OUT
from app.time_utils import hour_bucket
from app.features import History


class Ledger:
    def __init__(self, config: dict):
        self.opening: dict[str, int] = {}
        self.credits: dict[str, int] = {}
        self.approved_debits: dict[str, int] = {}
        self.holds_total: dict[str, int] = {}
        self.frozen: set[str] = set()
        self.hold_bucket_count: dict[tuple, int] = {}
        self.open_holds: dict[int, dict] = {}
        self.confirmed_fraud: set[str] = set()

        for acct in config.get("accounts", []):
            account_id = acct.get("account_id")
            if account_id is None:
                continue
            self.opening[account_id] = acct.get("balance", 0)
            self.credits[account_id] = 0
            self.approved_debits[account_id] = 0
            self.holds_total[account_id] = 0

    def available(self, acct: str) -> int:
        return (
            self.opening.get(acct, 0)
            + self.credits.get(acct, 0)
            - self.approved_debits.get(acct, 0)
            - self.holds_total.get(acct, 0)
        )

    def is_frozen(self, acct: str) -> bool:
        return acct in self.frozen

    def hold_used(self, ts: str) -> int:
        return self.hold_bucket_count.get(hour_bucket(ts), 0)

    def payee_confirmed_fraud(self, payee_acct: str) -> bool:
        return payee_acct in self.confirmed_fraud


def init_session_state(session: Session) -> None:
    session.ledger = Ledger(session.config)
    session.history = History()


def process_money(session: Session, event: dict, engine: Callable[[Session, dict], EngineResult]) -> Response:
    ledger: Ledger = session.ledger
    event_type = event.get("type")

    if event_type in MONEY_IN:
        acct = event["account_id"]
        amt = event["amount"]
        ledger.credits[acct] = ledger.credits.get(acct, 0) + amt
        body = {
            "decision": "APPROVE",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
            "balance_after": ledger.available(acct),
            "explanation": f"Credited {event_type} of {amt} to {acct}.",
        }
        return (200, body)

    if event_type not in MONEY_OUT:
        return (200, ack())

    acct = event["account_id"]
    amt = event["amount"]

    if ledger.is_frozen(acct):
        body = {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_FROZEN"],
            "matched_rules": [],
            "actions": [],
            "balance_after": ledger.available(acct),
            "explanation": f"Declined: account {acct} is frozen.",
        }
        return (200, body)

    if ledger.available(acct) < amt:
        body = {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": ledger.available(acct),
            "explanation": f"Declined: insufficient funds (available={ledger.available(acct)}, amount={amt}).",
        }
        return (200, body)

    result: EngineResult = engine(session, event)
    decision = result.decision
    reason_codes = list(result.reason_codes)
    matched_rules = list(result.matched_rules)
    facts = dict(result.facts)
    freeze_flag = bool(result.freeze)

    if decision == "HOLD":
        if ledger.hold_used(event["ts"]) >= int(session.config["hold_capacity_per_hour"]):
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]

    actions: list[dict] = []
    if decision == "DECLINE" and freeze_flag:
        actions = [{"type": "FREEZE", "account_id": acct}]
        ledger.frozen.add(acct)

    seq = event["seq"]
    is_internal = event.get("type") == "TRANSFER" and event.get("rail") == "INTERNAL"
    receiver = None
    if is_internal:
        receiver = (event.get("counterparty") or {}).get("account_id")

    if decision == "APPROVE":
        ledger.approved_debits[acct] = ledger.approved_debits.get(acct, 0) + amt
        if is_internal and receiver is not None:
            ledger.credits[receiver] = ledger.credits.get(receiver, 0) + amt
    elif decision == "HOLD":
        ledger.holds_total[acct] = ledger.holds_total.get(acct, 0) + amt
        hb = hour_bucket(event["ts"])
        ledger.hold_bucket_count[hb] = ledger.hold_bucket_count.get(hb, 0) + 1
        ledger.open_holds[seq] = {
            "account_id": acct,
            "amount": amt,
            "receiver_account_id": receiver,
            "ts": event["ts"],
        }

    balance_after = ledger.available(acct)
    explanation = f"{decision} by {matched_rules} ({reason_codes}); balance_after={balance_after}."
    body = {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": balance_after,
        "facts": facts,
        "explanation": explanation,
    }
    return (200, body)


def apply_verdict(session: Session, event: dict) -> Response:
    ledger: Ledger = session.ledger
    ref_seq = event["ref_seq"]
    verdict = event["verdict"]
    ref_event = session.history.lookup(ref_seq)
    if ref_event is None:
        return (200, ack())

    if verdict == "FRAUD" and ref_event.get("type") == "TRANSFER":
        payee = (ref_event.get("counterparty") or {}).get("account_id")
        if payee is not None:
            ledger.confirmed_fraud.add(payee)

    if ref_seq in ledger.open_holds:
        hold = ledger.open_holds.pop(ref_seq)
        acct = hold["account_id"]
        amt = hold["amount"]
        receiver = hold["receiver_account_id"]
        if verdict == "FRAUD":
            ledger.holds_total[acct] = ledger.holds_total.get(acct, 0) - amt
        elif verdict == "LEGIT":
            ledger.holds_total[acct] = ledger.holds_total.get(acct, 0) - amt
            ledger.approved_debits[acct] = ledger.approved_debits.get(acct, 0) + amt
            if receiver is not None:
                ledger.credits[receiver] = ledger.credits.get(receiver, 0) + amt

    return (200, ack())