import asyncio
import json
from pathlib import Path
import httpx
import pytest
from app.main import app
from app import processor, sequencer
from app.rule_engine import from_rl_json

N0_PATH = (
    Path("tests/data/Night_Watch_Night_0.json")
    if Path("tests/data/Night_Watch_Night_0.json").exists()
    else Path("Night_Watch_Night_0.json")
)

GOLD_N0 = {
    "R-ATO-02": {
        "id": "R-ATO-02",
        "when": {
            "all": [
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                {"fact": "counterparty.is_new", "op": "eq", "value": True},
                {
                    "any": [
                        {"fact": "event.amount", "op": "gte", "value": 50000},
                        {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                    ]
                },
            ]
        },
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
        "stop": True,
    },
    "R-ATO-03": {
        "id": "R-ATO-03",
        "when": {
            "all": [
                {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            ]
        },
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
        "stop": False,
    },
}


@pytest.mark.asyncio
async def test_night0_full_replay(monkeypatch):
    assert N0_PATH.exists(), f"Missing {N0_PATH}"
    sequencer.reset_registry()
    sequencer.set_processor(processor.process)
    monkeypatch.setattr(
        processor,
        "begin_compile",
        lambda session, ruleset_json: setattr(session, "ruleset", from_rl_json(ruleset_json, GOLD_N0)),
    )

    data = json.loads(N0_PATH.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]

    # Group consecutive non-"seq" deliveries into concurrent waves (e.g. [4, 3])
    batches: list[list[dict]] = []
    for d in deliveries:
        if d.get("wave") != "seq" and batches and batches[-1][0].get("wave") == d.get("wave"):
            batches[-1].append(d)
        else:
            batches.append([d])

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        for batch in batches:
            async def _send(item: dict, delay_s: float):
                if delay_s > 0:
                    await asyncio.sleep(delay_s)
                r = await client.post("/decide", json=item["event"])
                return item, r

            results = await asyncio.gather(*(_send(item, i * 0.03) for i, item in enumerate(batch)))
            for item, resp in results:
                seq = item["event"]["seq"]
                assert resp.status_code == item["status"], f"seq {seq}: {resp.status_code} != {item['status']} ({resp.text})"
                got = resp.json()
                exp = item["body"]
                for key in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
                    if key in exp:
                        assert got.get(key) == exp[key], f"seq {seq} [{key}]: {got.get(key)} != {exp[key]}"