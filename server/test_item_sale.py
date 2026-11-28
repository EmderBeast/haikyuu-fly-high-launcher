"""Selling an item from the bag (0x0803 PackItemSaleC2S, pack.handle_item_sale): Sale 1 items sell for Price
per piece in Getcurrent (as the client's sell window shows). Temporary accounts, no port.
  python test_item_sale.py
"""
import asyncio
import tempfile
from pathlib import Path

import accounts

TMP = Path(tempfile.mkdtemp(prefix="hfh-sale-"))
accounts.ACCOUNTS = TMP
import pvp  # noqa: E402
pvp.ACCOUNTS, pvp.STORE = TMP, TMP / "pvp.json"
import server  # noqa: E402
import matches  # noqa: E402
import pack  # noqa: E402
from missions import Missions  # noqa: E402

P = matches.P
checks = []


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


async def sell(c, inst, n):
    c.sent.clear()
    await server.MESSAGE_HANDLERS[pack.MSG_ITEM_SALE](c, P.PackItemSaleC2S(inst_id=inst, number=n).SerializeToString())
    return P.PackItemSaleS2C.FromString(c.sent[-1][1])


async def main():
    c = FakeClient(991301)
    c.account = accounts.Account(991301, accounts.CAPTURED)
    c.missions = Missions(c.account)
    acc = c.account
    row = next(r for r in pack.ITEMS.values() if r.get("Sale") == 1 and isinstance(r.get("Price"), int) and r["Price"] > 0
               and r.get("Getcurrent") == 100)
    item, cur, price = row["ID"], row["Getcurrent"], row["Price"]
    acc.set_item(item, 5)
    inst = acc.items[item]["inst_id"]
    before = acc.get_currency(cur)
    r = await sell(c, inst, 3)
    check("reply: the currency and amount received", r.error == 0 and r.currency.conf_id == cur and r.currency.number == 3 * price,
          f"{r.currency.conf_id} x{r.currency.number}")
    check("item count 5 -> 2, currency +3 x Price", acc.item_count(item) == 2 and acc.get_currency(cur) - before == 3 * price,
          f"count {acc.item_count(item)}, +{acc.get_currency(cur) - before} (item {item} -> {cur})")
    r = await sell(c, inst, 3)
    check("more than owned: refused", r.error != 0 and acc.item_count(item) == 2)
    nosale = next(r for r in pack.ITEMS.values() if r.get("Sale") != 1)
    acc.set_item(nosale["ID"], 1)
    r = await sell(c, acc.items[nosale["ID"]]["inst_id"], 1)
    check("item that cannot be sold: refused", r.error != 0)
    print(f"\n{sum(checks)}/{len(checks)} checks passed")
    raise SystemExit(0 if all(checks) else 1)


asyncio.run(main())
