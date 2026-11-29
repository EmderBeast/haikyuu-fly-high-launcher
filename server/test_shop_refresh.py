"""Offline test of the random shop "Daily Specials" (shop.py, 0x1604 ShopRefresh, shop 10101): the login's list
has 2 + 2 + 3 + 1 goods of groups 1, 2, 3, 5 like every captured list; refreshes cost 0 / 50 / 100 / 100 / 200
diamonds (108), each sends 0x1601 with only this shop (new list, refresh_num + 1, buys cleared), then the empty
reply; too little to pay and a sixth refresh are refused; buys count per list and only goods on the list can be
bought; the list and counter come back at the next login; a new day draws a new list. Temporary accounts.
  python test_shop_refresh.py
"""
import asyncio
import tempfile
from collections import Counter
from pathlib import Path

import accounts

TMP = Path(tempfile.mkdtemp(prefix="hfh-shoprefresh-"))
accounts.ACCOUNTS = TMP
import pvp  # noqa: E402
pvp.ACCOUNTS, pvp.STORE = TMP, TMP / "pvp.json"
import server  # noqa: E402
import admin  # noqa: E402
admin.CONFIG = TMP / "admin.json"  # no Admin Mode for the temporary accounts
import matches  # noqa: E402
import shop  # noqa: E402
import wire  # noqa: E402

P = matches.P
SHOP, DIAMOND = 10101, 108
REFRESH = P.ShopRefreshC2S(shop_id=SHOP).SerializeToString()


class FakeClient:
    def __init__(self, gid):
        self.gid, self.sent, self.writer = gid, [], None

    async def send_packet(self, msg_id, payload, encrypted=True, compress=False):
        self.sent.append((msg_id, payload))

    async def send_raw(self, msg_id, flags, body):
        self.sent.append((msg_id, None))


async def login(gid):
    c = FakeClient(gid)
    await server.handle_login(c, wire.build([(1, 0, gid), (7, 2, b"token")]))
    return c


def daily(payload):
    info = P.ShopInfoS2C.FromString(payload)
    return next(s for s in info.shop_list if s.shop_data.shop_id == SHOP)


def groups(s):
    return Counter(shop.GOODS[g.goods_id]["Group"] for g in s.goods_list)


def diamonds(acc):
    return acc.get_currency(DIAMOND) if acc.is_currency(DIAMOND) else acc.item_count(DIAMOND)


def set_diamonds(acc, n):
    if acc.is_currency(DIAMOND):
        acc.set_currency(DIAMOND, n)
    else:
        acc.set_item(DIAMOND, n)


async def refresh(c):
    c.sent.clear()
    await server.MESSAGE_HANDLERS[shop.MSG_REFRESH](c, REFRESH)
    return [m for m, _ in c.sent]


async def main():
    assert shop.MSG_REFRESH in server.MESSAGE_HANDLERS
    c = await login(9961)
    acc = c.account
    s0 = daily(next(p for m, p in c.sent if m == shop.MSG_INFO))
    assert groups(s0) == {1: 2, 2: 2, 3: 3, 5: 1}, groups(s0)
    assert s0.shop_data.refresh_num == 0 and all(g.buy_num == 0 for g in s0.goods_list)
    assert {g.refresh_time for g in s0.goods_list} == {s0.shop_data.refresh_time}

    set_diamonds(acc, 120)
    assert await refresh(c) == [shop.MSG_INFO, shop.MSG_REFRESH]  # the first one is free
    info = P.ShopInfoS2C.FromString(c.sent[0][1])
    assert [s.shop_data.shop_id for s in info.shop_list] == [SHOP] and c.sent[1][1] == b""
    s1 = info.shop_list[0]
    assert s1.shop_data.refresh_num == 1 and groups(s1) == {1: 2, 2: 2, 3: 3, 5: 1}
    assert diamonds(acc) == 120

    ids = await refresh(c)  # 50 diamonds
    assert ids[1:] == [shop.MSG_INFO, shop.MSG_REFRESH] and ids[0] in (0x0405, 0x0802), [hex(i) for i in ids]
    assert diamonds(acc) == 70 and daily(c.sent[1][1]).shop_data.refresh_num == 2

    assert await refresh(c) == [shop.MSG_REFRESH]  # 100 > 70
    assert P.ShopRefreshS2C.FromString(c.sent[0][1]).err == 1 and diamonds(acc) == 70

    set_diamonds(acc, 1000)
    for left in (900, 800, 600):
        ids = await refresh(c)
        assert ids[1:] == [shop.MSG_INFO, shop.MSG_REFRESH] and diamonds(acc) == left, (ids, diamonds(acc))
    assert daily(c.sent[1][1]).shop_data.refresh_num == 5
    assert await refresh(c) == [shop.MSG_REFRESH]  # no refresh left today
    assert P.ShopRefreshS2C.FromString(c.sent[0][1]).err == 1 and diamonds(acc) == 600

    # buying: a goods on the list counts on the list, one not on it is refused
    st = shop.random_state(9961, acc, SHOP)
    on = next(g for g in st["goods"] if shop.GOODS[g]["CurrencyID"] == DIAMOND)
    off = next(g for g, r in shop.GOODS.items() if r.get("SecondTabID") == SHOP and g not in st["goods"]
               and r["CurrencyID"] == DIAMOND)
    set_diamonds(acc, 1000)
    c.sent.clear()
    await server.MESSAGE_HANDLERS[shop.MSG_BUY](c, P.ShopBuyC2S(goods_id=on, num=1).SerializeToString())
    assert c.sent[-1] == (shop.MSG_BUY, b""), c.sent[-1]
    g = P.ShopGoodsChangeS2C.FromString(next(p for m, p in c.sent if m == shop.MSG_GOODS)).goods_list[0]
    assert (g.goods_id, g.buy_num) == (on, 1)
    c.sent.clear()
    await server.MESSAGE_HANDLERS[shop.MSG_BUY](c, P.ShopBuyC2S(goods_id=off, num=1).SerializeToString())
    assert [m for m, _ in c.sent] == [shop.MSG_BUY] and P.ShopBuyS2C.FromString(c.sent[0][1]).err == 1
    assert str(on) not in pvp.state().get("shop", {}).get("9961", {})

    c2 = await login(9961)  # list, refresh count and buy come back
    s2 = daily(next(p for m, p in c2.sent if m == shop.MSG_INFO))
    assert [g.goods_id for g in s2.goods_list] == st["goods"] and s2.shop_data.refresh_num == 5
    assert {g.goods_id: g.buy_num for g in s2.goods_list}[on] == 1

    nxt = shop.random_state(9961, c2.account, SHOP, now=st["time"] + 86400)  # a new day: new list, no refreshes
    assert nxt["num"] == 0 and nxt["bought"] == {} and len(nxt["goods"]) == 8 and nxt["time"] == st["time"] + 86400

    c3 = FakeClient(9961)  # unknown shop
    c3.account = c2.account
    await server.MESSAGE_HANDLERS[shop.MSG_REFRESH](c3, P.ShopRefreshC2S(shop_id=10102).SerializeToString())
    assert [m for m, _ in c3.sent] == [shop.MSG_REFRESH] and P.ShopRefreshS2C.FromString(c3.sent[0][1]).err == 1
    print("OK", TMP)


asyncio.run(main())
