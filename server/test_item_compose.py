"""Composing items in the bag (0x0804 PackItemComposeC2S, pack.handle_item_compose): conf_id = the item made,
Mergeamount of item Merge and Consumeamount of Consumeid per piece, as the client's merge window shows
(Healthy Milk 204000002 = 20 x 204000001 + 200 gold). Temporary accounts, no port.
  python test_item_compose.py
"""
import asyncio
import tempfile
from pathlib import Path

import accounts

TMP = Path(tempfile.mkdtemp(prefix="hfh-compose-"))
accounts.ACCOUNTS = TMP
import pvp  # noqa: E402
pvp.ACCOUNTS, pvp.STORE = TMP, TMP / "pvp.json"
import server  # noqa: E402
import matches  # noqa: E402
import pack  # noqa: E402
from missions import Missions  # noqa: E402

P = matches.P
checks = []
TARGET, MATERIAL, GOLD = 204000002, 204000001, 100


def check(name, ok, detail=""):
    checks.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


class FakeClient:
    def __init__(self, gid):
        self.gid, self.sent = gid, []

    async def send_packet(self, msg_id, payload, encrypted=True, compress=False):
        self.sent.append((msg_id, payload))

    async def send_raw(self, msg_id, flags, body):
        self.sent.append((msg_id, None))


async def compose(c, conf, n):
    c.sent.clear()
    await server.MESSAGE_HANDLERS[pack.MSG_ITEM_COMPOSE](
        c, P.PackItemComposeC2S(conf_id=conf, number=n).SerializeToString())
    return P.PackItemComposeS2C.FromString(c.sent[-1][1])


async def main():
    check("handler registered", pack.MSG_ITEM_COMPOSE in server.MESSAGE_HANDLERS)
    row = pack.ITEMS[TARGET]
    check("table: 20 x 204000001 + 200 gold", (row["Merge"], row["Mergeamount"], row["Consumeid"], row["Consumeamount"])
          == (MATERIAL, 20, GOLD, 200))
    c = FakeClient(991401)
    c.account = accounts.Account(991401, accounts.CAPTURED)
    c.missions = Missions(c.account)
    acc = c.account
    acc.set_item(MATERIAL, 45)
    acc.set_item(TARGET, 1)
    acc.set_currency(GOLD, 1000)
    r = await compose(c, TARGET, 2)
    ids = [m for m, _ in c.sent]
    check("reply without error, last", r.error == 0 and ids[-1] == pack.MSG_ITEM_COMPOSE and c.sent[-1][1] == b"",
          [hex(i) for i in ids])
    check("material first, then the gold", ids[:2] == [pack.MSG_ITEM_CHANGE, 0x0405], [hex(i) for i in ids])
    check("no reward pop-up", pack.MSG_NOTIFY_REWARDS not in ids)
    check("45 -> 5 material, 1000 -> 600 gold, 1 -> 3 made",
          (acc.item_count(MATERIAL), acc.get_currency(GOLD), acc.item_count(TARGET)) == (5, 600, 3),
          (acc.item_count(MATERIAL), acc.get_currency(GOLD), acc.item_count(TARGET)))
    r = await compose(c, TARGET, 1)
    check("too few material: refused, nothing taken", r.error != 0 and len(c.sent) == 1
          and (acc.item_count(MATERIAL), acc.get_currency(GOLD)) == (5, 600))
    acc.set_item(MATERIAL, 40)
    acc.set_currency(GOLD, 300)
    r = await compose(c, TARGET, 2)
    check("too little gold: refused, nothing taken", r.error != 0
          and (acc.item_count(MATERIAL), acc.get_currency(GOLD)) == (40, 300))
    nomerge = next(i for i, r in pack.ITEMS.items() if not (isinstance(r.get("Merge"), int) and r["Merge"] > 0))
    r = await compose(c, nomerge, 1)
    check("item without Merge: refused", r.error != 0)
    r = await compose(c, TARGET, 0)
    check("number 0: refused", r.error != 0)
    print(f"\n{sum(checks)}/{len(checks)} checks passed")
    raise SystemExit(0 if all(checks) else 1)


asyncio.run(main())
