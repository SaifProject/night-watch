from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any
import re

Response = tuple[int, dict]

EVENT_TYPES = frozenset({
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
    "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
})
MONEY_IN = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES = MONEY_IN | MONEY_OUT

DHAKA = timezone(timedelta(hours=6))
GAP_CAP_S = 6.0
HTTP_WAIT_S = 7.5
COMPILE_BUDGET_S = 5.0

ERROR_STATUS = {
    "MALFORMED_JSON": 400,
    "MISSING_FIELD": 400,
    "INVALID_FIELD": 400,
    "UNKNOWN_TYPE": 400,
    "UNKNOWN_SESSION": 400,
    "UNKNOWN_ACCOUNT": 400,
    "PAYLOAD_MISMATCH": 409,
    "STALE_SEQ": 409,
    "COMPILATION_FAILED": 422,
}

_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})$"
)


def parse_ts(s) -> datetime | None:
    if not isinstance(s, str):
        return None
    m = _TS_RE.match(s)
    if not m:
        return None
    y, mo, d, h, mi, se = map(int, m.groups()[:6])
    frac = m.group(7)
    micro = int((frac + "000000")[:6]) if frac else 0
    off = m.group(8)
    try:
        if off == "Z":
            tz = timezone.utc
        else:
            sign = 1 if off[0] == "+" else -1
            oh = int(off[1:3])
            om = int(off[4:6])
            if oh > 23 or om > 59:
                return None
            tz = timezone(sign * timedelta(hours=oh, minutes=om))
        return datetime(y, mo, d, h, mi, se, micro, tzinfo=tz)
    except ValueError:
        return None


def ack() -> dict:
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def err(code: str) -> Response:
    return ERROR_STATUS[code], {"error": code}


async def stub_process(session, event) -> Response:
    return 200, ack()


@dataclass
class EngineResult:
    decision: str
    reason_codes: list[str]
    matched_rules: list[str]
    freeze: bool
    facts: dict[str, Any]


@dataclass
class Pending:
    seq: int
    fingerprint: str
    event: dict
    future: Any


@dataclass(frozen=True)
class Stored:
    fingerprint: str
    status: int
    body: dict


@dataclass
class Session:
    session_id: str
    config: dict
    account_ids: frozenset
    gap_timeout_s: float
    next_seq: int = 1
    pending: dict = field(default_factory=dict)
    stored: dict = field(default_factory=dict)
    pumping: bool = False
    gap_task: Any = None
    gap_slot: int | None = None
    last_touch: float = 0.0
    ledger: Any = None
    history: Any = None
    ruleset: Any = None
    compile_gate: Any = None
    compile_deadline: float = 0.0
    ext: dict = field(default_factory=dict)