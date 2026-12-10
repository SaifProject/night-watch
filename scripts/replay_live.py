import asyncio, json, sys, time
import httpx

BASE = sys.argv[1].rstrip("/")

async def main():
    async with httpx.AsyncClient(timeout=15.0) as c:
        h = await c.get(f"{BASE}/health")
        print(f"GET /health -> {h.status_code} {h.text}")
        assert h.status_code == 200, "Health check failed!"

        data = json.load(open("tests/data/Night_Watch_Night_0.json", encoding="utf-8"))
        # Use a unique session_id so you can re-run the smoke test repeatedly
        sid = f"SMOKE-{int(time.time())}"
        batches = []
        for d in data["deliveries"]:
            ev = json.loads(json.dumps(d["event"]))
            ev["session_id"] = sid
            item = {**d, "event": ev}
            if d.get("wave") != "seq" and batches and batches[-1][0].get("wave") == d.get("wave"):
                batches[-1].append(item)
            else:
                batches.append([item])

        t0 = time.monotonic()
        for b in batches:
            async def _send(item, delay):
                if delay > 0:
                    await asyncio.sleep(delay)
                r = await c.post(f"{BASE}/decide", json=item["event"])
                return item, r
            res = await asyncio.gather(*(_send(x, i * 0.05) for i, x in enumerate(b)))
            for x, r in res:
                seq = x["event"]["seq"]
                assert r.status_code == x["status"], f"seq {seq}: HTTP {r.status_code} != {x['status']} ({r.text})"
                got, exp = r.json(), x["body"]
                for k in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
                    if k in exp:
                        if k == "facts":
                            assert all(exp[k].get(fk) == fv for fk, fv in (got.get(k) or {}).items()), f"seq {seq} [{k}]: {got.get(k)} not subset of {exp[k]}"
                        else:
                            assert got.get(k) == exp[k], f"seq {seq} [{k}]: {got.get(k)} != {exp[k]}"
                print(f"  seq {seq} ({x['event']['type']}): {got.get('decision')} OK")
        print(f"\nLIVE DEPLOYMENT VERIFIED: 100% PASS in {time.monotonic()-t0:.2f}s!")

asyncio.run(main())
