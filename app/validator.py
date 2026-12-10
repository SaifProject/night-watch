import json
import re
from datetime import date

from app.models import ERROR_STATUS, EVENT_TYPES, MONEY_TYPES, parse_ts


class ValidationError(Exception):
    def __init__(self, code: str):
        self.code = code
        self.status = ERROR_STATUS[code]
        super().__init__(code)


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _is_str(v):
    return isinstance(v, str)


def _is_nonempty_str(v):
    return isinstance(v, str) and len(v) > 0


def _is_int(v):
    return type(v) is int


def _is_int_gt0(v):
    return type(v) is int and v > 0


def _is_int_ge0(v):
    return type(v) is int and v >= 0


def _is_int_ge1(v):
    return type(v) is int and v >= 1


def _is_bool(v):
    return type(v) is bool


def _is_obj(v):
    return isinstance(v, dict)


def _is_ts(v):
    return parse_ts(v) is not None


def _enum(values):
    return lambda v: isinstance(v, str) and v in values


def _is_date(v):
    if not isinstance(v, str) or not _DATE_RE.match(v):
        return False
    try:
        date.fromisoformat(v)
        return True
    except ValueError:
        return False


def parse_body(raw: bytes) -> dict:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValidationError("MALFORMED_JSON")

    def reject_constant(x):
        raise ValueError(x)

    try:
        obj = json.loads(text, parse_constant=reject_constant)
    except (json.JSONDecodeError, ValueError):
        raise ValidationError("MALFORMED_JSON")
    if not isinstance(obj, dict):
        raise ValidationError("MALFORMED_JSON")
    return obj


def validate_schema(obj: dict) -> None:
    for key in ("session_id", "seq", "type", "ts", "received_at"):
        if key not in obj or obj[key] is None:
            raise ValidationError("MISSING_FIELD")

    typ = obj["type"]
    if not isinstance(typ, str) or typ not in EVENT_TYPES:
        raise ValidationError("UNKNOWN_TYPE")

    flags = {"missing": False, "invalid": False}

    def miss():
        flags["missing"] = True

    def inv():
        flags["invalid"] = True

    def field(o, k, pred):
        if k not in o or o[k] is None:
            miss()
            return None
        v = o[k]
        if not pred(v):
            inv()
        return v

    def opt_str(o, k):
        if k in o and o[k] is not None and not isinstance(o[k], str):
            inv()

    def block(o, k):
        if k not in o or o[k] is None:
            miss()
            return None
        v = o[k]
        if not isinstance(v, dict):
            inv()
            return None
        return v

    def customer(o, k="customer"):
        c = block(o, k)
        if c is None:
            return
        field(c, "id", _is_str)
        field(c, "segment", _enum({"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}))
        field(c, "age_band", _enum({"18-25", "26-35", "36-45", "46-59", "60+"}))
        field(c, "account_age_days", _is_int_ge0)
        field(c, "last_active_days", _is_int_ge0)
        field(c, "avg_monthly_out", _is_int_ge0)
        field(c, "home_geo", _is_str)

    def beneficiary(o):
        b = block(o, "beneficiary")
        if b is None:
            return
        field(b, "account_id", _is_str)
        field(b, "bank", _is_str)
        field(b, "name", _is_str)

    def merchant(o):
        m = block(o, "merchant")
        if m is None:
            return
        field(m, "id", _is_str)
        field(m, "category", _is_str)
        field(m, "country", _is_str)

    def counterparty(o):
        cp = block(o, "counterparty")
        if cp is None:
            return
        field(cp, "account_id", _is_str)
        field(cp, "bank", _is_str)
        field(cp, "name", _is_str)
        if "first_seen" not in cp:
            miss()
        else:
            v = cp["first_seen"]
            if v is not None and not _is_date(v):
                inv()

    def config(o):
        c = block(o, "config")
        if c is None:
            return
        field(c, "night_start", _is_ts)
        field(c, "night_end", _is_ts)
        field(c, "hold_capacity_per_hour", _is_int_ge0)
        field(c, "gap_timeout_ms", _is_int_ge0)
        if "accounts" not in c or c["accounts"] is None:
            miss()
        elif not isinstance(c["accounts"], list):
            inv()
        else:
            for acc in c["accounts"]:
                if not isinstance(acc, dict):
                    inv()
                    continue
                field(acc, "account_id", _is_nonempty_str)
                field(acc, "customer_id", _is_nonempty_str)
                field(acc, "balance", _is_int_ge0)
        field(c, "rules", _is_obj)

    field(obj, "session_id", _is_nonempty_str)
    field(obj, "seq", _is_int_ge1)
    field(obj, "ts", _is_ts)
    field(obj, "received_at", _is_ts)

    if typ == "ANALYST_VERDICT":
        field(obj, "ref_seq", _is_int_ge1)
        field(obj, "verdict", _enum({"FRAUD", "LEGIT"}))
    elif typ == "BENEFICIARY_ADD":
        customer(obj)
        beneficiary(obj)
    elif typ == "BILL_PAY":
        customer(obj)
        field(obj, "account_id", _is_str)
        field(obj, "amount", _is_int_gt0)
        field(obj, "biller_category", _is_str)
    elif typ == "CARD_TXN":
        customer(obj)
        field(obj, "account_id", _is_str)
        field(obj, "amount", _is_int_gt0)
        field(obj, "card_id", _is_str)
        merchant(obj)
        field(obj, "entry_mode", _enum({"ONLINE", "POS"}))
    elif typ == "DEVICE_CHANGE":
        customer(obj)
        field(obj, "old_device_id", _is_str)
        field(obj, "new_device_id", _is_str)
    elif typ == "LOGIN":
        customer(obj)
        field(obj, "device_id", _is_str)
        field(obj, "geo", _is_str)
        field(obj, "success", _is_bool)
    elif typ == "MFS_CASHOUT":
        customer(obj)
        field(obj, "account_id", _is_str)
        field(obj, "amount", _is_int_gt0)
        field(obj, "agent_id", _is_str)
        field(obj, "geo", _is_str)
        opt_str(obj, "memo")
    elif typ == "PASSWORD_RESET":
        customer(obj)
        field(obj, "device_id", _is_str)
        field(obj, "method", _is_str)
    elif typ == "REMITTANCE_IN":
        customer(obj)
        field(obj, "account_id", _is_str)
        field(obj, "amount", _is_int_gt0)
        field(obj, "source_country", _is_str)
    elif typ == "RULES_UPDATE":
        field(obj, "rules", _is_obj)
    elif typ == "SALARY_CREDIT":
        customer(obj)
        field(obj, "account_id", _is_str)
        field(obj, "amount", _is_int_gt0)
        field(obj, "source", _is_str)
    elif typ == "SESSION_END":
        pass
    elif typ == "SESSION_START":
        if type(obj.get("seq")) is int and obj["seq"] != 1:
            inv()
        config(obj)
    elif typ == "SIM_SWAP":
        customer(obj)
    elif typ == "TRANSFER":
        customer(obj)
        field(obj, "account_id", _is_str)
        field(obj, "amount", _is_int_gt0)
        field(obj, "rail", _enum({"NPSB", "BEFTN", "RTGS", "INTERNAL"}))
        field(obj, "device_id", _is_str)
        field(obj, "geo", _is_str)
        counterparty(obj)
        opt_str(obj, "memo")

    if flags["missing"]:
        raise ValidationError("MISSING_FIELD")
    if flags["invalid"]:
        raise ValidationError("INVALID_FIELD")


def validate_context(obj: dict, session) -> None:
    if obj["type"] == "SESSION_START":
        return
    if session is None:
        raise ValidationError("UNKNOWN_SESSION")
    if obj["type"] in MONEY_TYPES and obj["account_id"] not in session.account_ids:
        raise ValidationError("UNKNOWN_ACCOUNT")
    if (
        obj["type"] == "TRANSFER"
        and obj["rail"] == "INTERNAL"
        and obj["counterparty"]["account_id"] not in session.account_ids
    ):
        raise ValidationError("UNKNOWN_ACCOUNT")