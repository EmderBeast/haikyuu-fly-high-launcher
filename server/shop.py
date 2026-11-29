"""
In-game shop purchases (0x1603 ShopBuyC2S{goods_id, num}) per player. Before, the request got the captured
empty reply: nothing was paid, nothing given, and the goods counters (0x1601) were always the capture's.

Evidenced (decoded_tshark.json: goods 1101305 x1 in shop 10611, the weekly activity's token shop;
goodsconfig.json):
  - price = goodsconfig.DiscountPrice x num of CurrencyID (1101305: 450 of item 202, 645 -> 195), reward =
    ItemID x AcquireNum x num (318 x1); LimitNum = most buys (1101305: 3, the capture's buy_num 2 -> 3);
  - order: cost (0x0802 item / 0x0405 currency), for the weekly token shop (weeklyactivity.ActivityShop)
    0x2F03 {shelves = goods RotationOrder, integral_cost = tokens spent on that shelf} (shelf 3: 900 -> 1350),
    the reward (0x0802) with its pop-up, 0x1602 ShopGoodsChangeS2C with the goods' GoodsData (buy_num raised,
    refresh_time as before), then the empty 0x1603 reply.
Assumed: too little to pay, an unknown goods id or a buy over LimitNum is refused with error 1 and nothing
else; the shelves' TokenLimit [0, 300, 600] is not checked; the tokens spent per shelf belong to the weekly
activity period (weekly.py state) and start at 0 in a new period.
Not built: when goods counters refresh (RefreshType / BigTimeType) - a bought-out goods stays bought out;
discount groups, limit groups, buy demands.
State: pvp.json "shop" {gid: {goods_id: buy_num}}; at login 0x1601 with these counters.

Random shops (mallconfig MallType 2 with Min groups; only 10101 "Daily Specials" can be refreshed by hand:
RefreshPropsID 108 = diamonds, FreeUserCostNum [0, 50, 100, 100, 200]), 0x1604 ShopRefreshC2S{shop_id} -> {err}.
Evidenced:
  - client Shop.RefreshConfirmViewLogic / ShopTabViewUtils.GetConsumeCount: the n-th refresh of the day costs
    FreeUserCostNum[min(refresh_num, len - 1)] of RefreshPropsID, refreshes left = len - refresh_num (none left:
    the client itself says so and sends nothing); a free one (cost 0) is sent without the confirm window;
  - client ShopMessageHandler.GetPartDataChange: a later 0x1601 with one shop of MallType != 1 replaces that shop's
    whole goods list (the reply itself only carries err);
  - goods = Min/Max {group: count} of the mall row drawn from goodsconfig rows of that SecondTabID and Group by
    Weight (WeightType 1): every captured Daily Specials list (baseline 22.11., garena4 26.11.) has exactly
    2 + 2 + 3 + 1 goods of groups 1, 2, 3, 5 (group 4 has no goods), buy_num 0, all with refresh_time = the shop's;
  - a new day gives a new list: the shop's refresh_time was 13:20 on 22.11. and 10:52 on 26.11. (the first login
    of the day after 06:00), refresh_num 0.
Assumed (no capture of 0x1604): order cost (0x0405 / 0x0802), 0x1601 with this shop, empty reply; no refresh
left, an unknown shop or too little to pay -> error 1 and nothing else; ShelfLevel is checked against the player
level; goods drawn without repeats inside a group.
State: pvp.json "shop_random" {gid: {shop_id: {day, num, time, goods [ids], bought {id: n}}}}.
"""
import random
import time

import pvp
import wire

MSG_INFO, MSG_GOODS, MSG_BUY, MSG_REFRESH = 0x1601, 0x1602, 0x1603, 0x1604
GOODS = {r["ID"]: r for r in pvp._cfg("goodsconfig")}
_WEEKLY = next(iter(pvp._cfg("weeklyactivity")), {})
WEEKLY_SHOP = _WEEKLY.get("ActivityShop", 10611)


def _pairs(v) -> list:
    """Min/Max of mallconfig as [(group, count)], from either form of the table ({1: g, 2: n} or tagged ints)."""
    if not isinstance(v, list):
        return []
    if all(isinstance(x, dict) for x in v):
        return [(x.get("1"), x.get("2")) for x in v]
    flat = []
    for x in v:
        flat.extend(x if isinstance(x, list) else [x])
    out = []
    for i in range(0, len(flat) - 3, 4):
        if flat[i] == 8 and flat[i + 2] == 16:
            out.append((flat[i + 1], flat[i + 3]))
    return out


RANDOM = {r["ID"]: r for r in pvp._cfg("mallconfig") if r.get("MallType") == 2 and _pairs(r.get("Min"))}


def _P():
    import matches
    return matches.P


def _num(v) -> int:
    return v if isinstance(v, int) and v > 0 else 0


def _bought(gid: int) -> dict:
    return pvp.state().setdefault("shop", {}).setdefault(str(gid), {})


def _base_goods(acc) -> dict:
    """goods_id -> GoodsData of the baseline's 0x1601."""
    out = {}
    try:
        for s in _P().ShopInfoS2C.FromString(acc.b.pb("0x1601")).shop_list:
            for g in s.goods_list:
                out[g.goods_id] = g
    except Exception:
        pass
    return out


def goods_data(gid: int, acc, goods_id: int):
    P = _P()
    g = P.GoodsData()
    base = _base_goods(acc).get(goods_id)
    if base is not None:
        g.CopyFrom(base)
    g.goods_id = goods_id
    mine = pvp.state().get("shop", {}).get(str(gid), {}).get(str(goods_id))
    if mine is not None:
        g.buy_num = mine
    return g


def _day(now: int) -> int:
    import freepack
    return freepack.day_start(now)


def _draw(shop_id: int, level: int, rng=random) -> list:
    """Goods ids of a new list: per (group, count) of Min/Max, drawn by Weight without repeats."""
    cfg = RANDOM[shop_id]
    hi = dict(_pairs(cfg.get("Max")))
    out = []
    for group, n in _pairs(cfg.get("Min")):
        m = hi.get(group, n)
        n = rng.randint(min(n, m), max(n, m))
        pool = []
        for r in GOODS.values():
            lv = r.get("ShelfLevel")
            if (r.get("SecondTabID") == shop_id and r.get("Group") == group and _num(r.get("Weight"))
                    and (not isinstance(lv, list) or len(lv) < 2 or lv[0] <= level <= lv[1])):
                pool.append(r)
        for _ in range(min(n, len(pool))):
            pick = rng.choices(pool, weights=[r["Weight"] for r in pool])[0]
            pool.remove(pick)
            out.append(pick["ID"])
    return out


def _base_shops(acc) -> list:
    try:
        return list(_P().ShopInfoS2C.FromString(acc.b.pb("0x1601")).shop_list)
    except Exception:
        return []


def random_state(gid: int, acc, shop_id: int, now: int | None = None) -> dict:
    """This player's goods of a random shop; a new list at the first look of a new day."""
    now = int(time.time()) if now is None else now
    shops = pvp.state().setdefault("shop_random", {}).setdefault(str(gid), {})
    st = shops.get(str(shop_id))
    if st is None:  # the baseline's list while it is today's
        base = next((s for s in _base_shops(acc) if s.shop_data.shop_id == shop_id), None)
        if base is not None and base.shop_data.refresh_time >= _day(now):
            st = shops[str(shop_id)] = {
                "day": _day(now), "num": base.shop_data.refresh_num, "time": base.shop_data.refresh_time,
                "goods": [g.goods_id for g in base.goods_list],
                "bought": {str(g.goods_id): g.buy_num for g in base.goods_list if g.buy_num}}
            pvp.save()
    if st is None or st.get("day") != _day(now):
        st = shops[str(shop_id)] = {"day": _day(now), "num": 0, "time": now,
                                    "goods": _draw(shop_id, getattr(acc, "level", 1) or 1), "bought": {}}
        pvp.save()
    return st


def random_shop_info(gid: int, acc, shop_id: int, now: int | None = None):
    """ShopInfo of a random shop with this player's list, refresh count and buys."""
    P = _P()
    st = random_state(gid, acc, shop_id, now)
    s = P.ShopInfo()
    s.shop_data.shop_id, s.shop_data.refresh_time = shop_id, st["time"]
    if st["num"]:
        s.shop_data.refresh_num = st["num"]
    for goods_id in st["goods"]:
        s.goods_list.add(goods_id=goods_id, buy_num=st["bought"].get(str(goods_id), 0), refresh_time=st["time"])
    return s


def info(gid: int, acc) -> bytes:
    """The baseline's ShopInfoS2C with this player's goods counters."""
    P = _P()
    out = P.ShopInfoS2C()
    try:
        out.CopyFrom(P.ShopInfoS2C.FromString(acc.b.pb("0x1601")))
    except Exception:
        pass
    for s in out.shop_list:
        if s.shop_data.shop_id in RANDOM:
            s.CopyFrom(random_shop_info(gid, acc, s.shop_data.shop_id))
    mine = {int(k): v for k, v in pvp.state().get("shop", {}).get(str(gid), {}).items()}
    shops = {s.shop_data.shop_id: s for s in out.shop_list}
    for goods_id, n in mine.items():
        tab = (GOODS.get(goods_id) or {}).get("SecondTabID")
        if tab in RANDOM:
            continue
        shop = shops.get(tab)
        if shop is None:
            shop = shops[tab] = out.shop_list.add()
            shop.shop_data.shop_id = tab
        g = next((x for x in shop.goods_list if x.goods_id == goods_id), None) or shop.goods_list.add(goods_id=goods_id)
        g.buy_num = n
    return out.SerializeToString()


async def handle_buy(client, pb: bytes):
    P = _P()
    gid, acc = int(client.gid), client.account
    req = P.ShopBuyC2S.FromString(pb)
    row, num = GOODS.get(req.goods_id), req.num or 1
    tab = (row or {}).get("SecondTabID")
    rand = random_state(gid, acc, tab) if tab in RANDOM else None
    if rand is not None:
        cur = P.GoodsData(goods_id=req.goods_id, buy_num=rand["bought"].get(str(req.goods_id), 0),
                          refresh_time=rand["time"])
        if req.goods_id not in rand["goods"]:
            row = None  # not on today's list
    else:
        cur = goods_data(gid, acc, req.goods_id)
    price = _num((row or {}).get("DiscountPrice")) or _num((row or {}).get("Price"))
    cost_id, limit = (row or {}).get("CurrencyID"), _num((row or {}).get("LimitNum"))
    is_currency = bool(cost_id) and acc.is_currency(cost_id)
    have = (acc.get_currency(cost_id) if is_currency else acc.item_count(cost_id)) if cost_id else 0
    if (row is None or num <= 0 or not row.get("ItemID") or have < price * num
            or (limit and cur.buy_num + num > limit)):
        await client.send_packet(MSG_BUY, P.ShopBuyS2C(err=1).SerializeToString())
        return
    spent = price * num
    if spent:
        if is_currency:
            await client.send_packet(0x0405, wire.build([(1, 2, acc.set_currency(cost_id, have - spent))]))
        else:
            await client.send_packet(0x0802, wire.build([(1, 2, acc.set_item(cost_id, have - spent))]))
    acc.save()
    if row.get("SecondTabID") == WEEKLY_SHOP and spent:
        import weekly
        shelf = _num(row.get("RotationOrder")) or 1
        await client.send_packet(weekly.MSG_COST, weekly.spend(gid, acc, shelf, spent))
    await pvp.HOOKS["grant_rewards"](client, [(row["ItemID"], (_num(row.get("AcquireNum")) or 1) * num)], True)
    cur.buy_num += num
    if rand is not None:
        rand["bought"][str(req.goods_id)] = cur.buy_num
    else:
        _bought(gid)[str(req.goods_id)] = cur.buy_num
    pvp.save()
    await client.send_packet(MSG_GOODS, P.ShopGoodsChangeS2C(goods_list=[cur]).SerializeToString())
    await client.send_packet(MSG_BUY, b"")


async def handle_refresh(client, pb: bytes):
    """0x1604: a new list of a random shop for the day's next refresh cost."""
    P = _P()
    gid, acc = int(client.gid), client.account
    shop_id = P.ShopRefreshC2S.FromString(pb).shop_id
    cfg = RANDOM.get(shop_id)
    costs = [c if isinstance(c, int) and c > 0 else 0 for c in (cfg or {}).get("FreeUserCostNum") or []]
    st = random_state(gid, acc, shop_id) if cfg else None
    cost_id = (cfg or {}).get("RefreshPropsID")
    cost = costs[st["num"]] if st is not None and st["num"] < len(costs) else None
    is_currency = bool(cost) and acc.is_currency(cost_id)
    have = (acc.get_currency(cost_id) if is_currency else acc.item_count(cost_id)) if cost else 0
    if cost is None or have < cost:
        await client.send_packet(MSG_REFRESH, P.ShopRefreshS2C(err=1).SerializeToString())
        return
    if cost:
        if is_currency:
            await client.send_packet(0x0405, wire.build([(1, 2, acc.set_currency(cost_id, have - cost))]))
        else:
            await client.send_packet(0x0802, wire.build([(1, 2, acc.set_item(cost_id, have - cost))]))
        acc.save()
    st.update(num=st["num"] + 1, time=int(time.time()), bought={},
              goods=_draw(shop_id, getattr(acc, "level", 1) or 1))
    pvp.save()
    shops = P.ShopInfoS2C(shop_list=[random_shop_info(gid, acc, shop_id)])
    await client.send_packet(MSG_INFO, shops.SerializeToString())
    await client.send_packet(MSG_REFRESH, b"")


HANDLERS = {MSG_BUY: handle_buy, MSG_REFRESH: handle_refresh}
