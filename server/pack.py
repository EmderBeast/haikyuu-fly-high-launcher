"""
Using items from the bag: 0x0805 PackItemUseC2S{inst_id, number, chooses, config_id}.

Shown by the Garena captures (Haikyu-Fly-High-Analyse/capture, decrypted_3 and decrypted_runs4; only the
server's side was recorded, the request fields are from the proto):
  - gift boxes (item.json Useway 1, Droptype 1, Itemresult = gift.json ID) with random content
    (Gifttype 2): one draw per box, the same reward added up - 18 boxes 102000006 gave 18 pieces over 13
    kinds, 21 boxes 102000009 gave 21 over 8, 2 boxes 102000010 gave 2 card items
  - the order of the server's messages: PackItemChange (0x0802) for the used item (no count once it is
    used up), the changes for what was won (PackItemChange, one PlayerCardChange per new card),
    NotifyRewards (0x0404) with everything won, then the empty PackItemUseS2C
  - a card item among the rewards (item.json Droptype 2, Itemresult [card, star]) becomes that card at
    that star at once (603003106 -> card 3106 at star 4); the popup lists the card item

Assumptions (no capture):
  - fixed content (Gifttype 1, and the fixed part of Gifttype 3) is given once per box
  - the weight in front of a random entry ("weight:item:count") is a relative chance; every captured
    box has weight 1 throughout
  - a request that cannot be served (item missing, too few) is answered with error FAILED

Selection boxes (Gifttype 4): `chooses` = indexes into Optionalreward (capture dizzy2711e, see _use_choice);
served for potential groups (Itemtype 399) and plain items / currencies. Not served here (replayed as before):
selection boxes with cards, cheers or memories, and the other kinds of usable items.
"""
import logging
import random

import gameconfig
import matches
import pvp
import wire
from accounts import card_info

P = matches.P
log = logging.getLogger("hfh")

MSG_ITEM_CHANGE, MSG_ITEM_USE, MSG_CARD_CHANGE, MSG_NOTIFY_REWARDS = 0x0802, 0x0805, 0x0902, 0x0404
USE, DROP_GIFT, DROP_CARD = 1, 1, 2  # item.json Useway / Droptype
FIXED, RANDOM, FIXED_AND_RANDOM = 1, 2, 3  # gift.json Gifttype (4 = choose)
REWARD_ITEMS = 2  # gift.json Rewardtype of every captured box

ITEMS = {r["ID"]: r for r in pvp._cfg("item")}
GIFTS = {r["ID"]: r for r in pvp._cfg("gift")}


def _pairs(value) -> list[tuple[int, ...]]:
    """'a:b' or ['w:a:b', ...] -> [(a, b)] / [(w, a, b)]."""
    rows = [value] if isinstance(value, str) else (value if isinstance(value, list) else [])
    out = []
    for row in rows:
        try:
            out.append(tuple(int(x) for x in str(row).split(":")))
        except ValueError:
            pass
    return out


def gift_of(item_id: int) -> dict | None:
    """The gift.json row a bag item opens, if it is a box this module serves."""
    item = ITEMS.get(item_id, {})
    if item.get("Useway") != USE or item.get("Droptype") != DROP_GIFT:
        return None
    gift = GIFTS.get(item.get("Itemresult")) if isinstance(item.get("Itemresult"), int) else None
    if not gift or gift.get("Rewardtype") != REWARD_ITEMS or gift.get("Gifttype") not in (FIXED, RANDOM, FIXED_AND_RANDOM):
        return None
    return gift


def open_boxes(gift: dict, number: int, rng=random) -> list[tuple[int, int]]:
    """What `number` boxes give, the same reward added up (order of first appearance)."""
    won: dict[int, int] = {}
    kind = gift.get("Gifttype")
    if kind in (FIXED, FIXED_AND_RANDOM):
        for row in _pairs(gift.get("Fixedreward")):
            if len(row) == 2:
                won[row[0]] = won.get(row[0], 0) + row[1] * number
    if kind in (RANDOM, FIXED_AND_RANDOM):
        pool = [r for r in _pairs(gift.get("Randomreward")) if len(r) == 3 and r[0] > 0]
        if pool:
            for _, item, count in rng.choices(pool, weights=[r[0] for r in pool], k=number):
                won[item] = won.get(item, 0) + count
    return list(won.items())


def card_of(item_id: int) -> tuple[int, int] | None:
    """(card conf id, star) for a card item."""
    item = ITEMS.get(item_id, {})
    res = item.get("Itemresult")
    if item.get("Droptype") == DROP_CARD and isinstance(res, list) and len(res) == 2 and res[0] in gameconfig.PLAYERS:
        return res[0], res[1]
    return None


async def handle_item_use(client, pb: bytes):
    req = P.PackItemUseC2S.FromString(pb)
    acc = client.account
    item_id = acc.item_by_inst(req.inst_id) or req.config_id
    number = max(1, req.number)
    gift = gift_of(item_id)
    choose = chosen(item_id, list(req.chooses))
    if gift is None and choose is not None:
        return await _use_choice(client, item_id, number, choose)
    if gift is None:  # not a box we can open: as before
        log.info(f"  ITEM USE {item_id} x{number}: not served, captured reply")
        await pvp.HOOKS["generic"](client, pb, MSG_ITEM_USE)
        return
    have = acc.item_count(item_id)
    if have < number:
        log.info(f"  ITEM USE {item_id} x{number}: only {have}")
        await client.send_packet(MSG_ITEM_USE, P.PackItemUseS2C(error=P.FAILED).SerializeToString())
        return
    await client.send_packet(MSG_ITEM_CHANGE, wire.build([(1, 2, acc.set_item(item_id, have - number))]))
    won = open_boxes(gift, number)
    plain = [(i, n) for i, n in won if card_of(i) is None]
    await pvp.HOOKS["grant_rewards"](client, plain, False)
    for item, n in won:
        card = card_of(item)
        for _ in range(n if card else 0):
            inst, raw = acc.add_card(card[0])
            raw = wire.build(wire.replace(wire.parse(raw), 6, card[1]))
            acc.cards[-1] = raw
            await client.send_packet(MSG_CARD_CHANGE, wire.build([(1, 2, card_info(raw))]))
    acc.save()
    await client.send_packet(MSG_NOTIFY_REWARDS,
                             wire.build([(1, 2, wire.build([(2, 0, i), (3, 0, n)])) for i, n in won]))
    await client.send_packet(MSG_ITEM_USE, b"")
    log.info(f"  ITEM USE {item_id} x{number} (gift {gift['ID']}): {won}")


POTENTIAL_ITEM = 399  # item.json Itemtype of a potential group (suit * 10 + rarity)


def chosen(item_id: int, chooses: list[int]) -> list[tuple[int, int]] | None:
    """(item, count) a selection box (gift Gifttype 4, Optionalreward) gives for the chosen entries
    (`chooses` = indexes into Optionalreward, capture dizzy2711e: [0] = the first icon), or None when the box
    is no such box or a choice is one this module does not serve (only potential groups and plain items /
    currencies)."""
    item = ITEMS.get(item_id, {})
    gift = GIFTS.get(item.get("Itemresult")) if isinstance(item.get("Itemresult"), int) else None
    if not gift or gift.get("Gifttype") != 4 or item.get("Useway") != USE:
        return None
    rows = _pairs(gift.get("Optionalreward"))
    want = max(1, gift.get("Optionalamount") or 1)
    picks = [rows[i] for i in chooses if 0 <= i < len(rows) and len(rows[i]) == 2]
    if len(picks) != want or len(picks) != len(chooses):
        return None
    for reward, _ in picks:
        kind = ITEMS.get(reward, {}).get("Itemtype")
        if kind != POTENTIAL_ITEM and (kind is None or card_of(reward) or kind in (404, 505, 1001, 1101)):
            return None
    return picks


async def _use_choice(client, item_id: int, number: int, picks):
    """Selection box. Garena capture dizzy2711e (A2, Legendary Potential Selection Box 105000036, first
    entry 301014): PackItemChange of the box (20 -> 19), PlayerSpecialtyUpdateS2C (CREATE) with the new
    potential, NotifyRewards with {inst_id, conf_id = the potential, number 1}, the empty reply."""
    import specialty
    acc = client.account
    have = acc.item_count(item_id)
    if have < number:
        await client.send_packet(MSG_ITEM_USE, P.PackItemUseS2C(error=P.FAILED).SerializeToString())
        return
    await client.send_packet(MSG_ITEM_CHANGE, wire.build([(1, 2, acc.set_item(item_id, have - number))]))
    specs, plain = [], []
    for reward, count in picks:
        if ITEMS.get(reward, {}).get("Itemtype") == POTENTIAL_ITEM:
            for _ in range(count * number):
                spec = specialty.roll(reward, acc._new_inst())
                if spec is not None:
                    specialty.put(acc, spec)
                    specs.append(spec)
        else:
            plain.append((reward, count * number))
    acc.save()
    if specs:
        await client.send_packet(specialty.MSG_UPDATE, specialty.update_msg(specs, specialty.CREATE))
    if plain:
        await pvp.HOOKS["grant_rewards"](client, plain, False)
    shown = [wire.build([(1, 0, s.inst_id), (2, 0, s.conf_id), (3, 0, 1)]) for s in specs]
    shown += [wire.build([(2, 0, i), (3, 0, n)]) for i, n in plain]
    await client.send_packet(MSG_NOTIFY_REWARDS, wire.build([(1, 2, e) for e in shown]))
    await client.send_packet(MSG_ITEM_USE, b"")
    log.info(f"  ITEM USE {item_id} x{number} (selection {picks}): {[s.conf_id for s in specs]} {plain}")


# --- selling (0x0803) -------------------------------------------------------------------------------------
# PackItemSaleC2S{inst_id, number} -> PackItemSaleS2C{error, currency{conf_id, number}}. Had no handler: the
# empty reply has currency conf_id 0, so ItemSellViewLogic::OnItemSaled found no item and the sell window
# stayed. From the client (ItemSellViewLogic::BuildViewData): an item of item.json with Sale 1 sells for
# Price per piece in the item Getcurrent; the reply's currency is the amount received. Assumed (no capture):
# the item and the currency change go out as 0x0402 before the reply; not sellable / not enough -> FAILED.
MSG_ITEM_SALE = 0x0803


async def handle_item_sale(client, pb: bytes):
    req = P.PackItemSaleC2S.FromString(pb)
    acc = client.account
    item_id = acc.item_by_inst(req.inst_id)
    row = ITEMS.get(item_id) or {}
    number = max(1, req.number)
    price, currency = row.get("Price"), row.get("Getcurrent")
    have = acc.item_count(item_id) if item_id else 0
    if row.get("Sale") != 1 or not isinstance(price, int) or price < 0 or not isinstance(currency, int)             or currency <= 0 or have < number:
        log.info(f"  ITEM SALE inst {req.inst_id} ({item_id}) x{number}: refused")
        await client.send_packet(MSG_ITEM_SALE, P.PackItemSaleS2C(error=P.FAILED).SerializeToString())
        return
    await client.send_packet(MSG_ITEM_CHANGE, wire.build([(1, 2, acc.set_item(item_id, have - number))]))
    gain = price * number
    await pvp.HOOKS["grant_rewards"](client, [(currency, gain)], False)
    acc.save()
    out = P.PackItemSaleS2C()
    out.currency.conf_id, out.currency.number = currency, gain
    await client.send_packet(MSG_ITEM_SALE, out.SerializeToString())
    log.info(f"  ITEM SALE {item_id} x{number}: +{gain} of {currency}")


# --- composing (0x0804) -----------------------------------------------------------------------------------
# PackItemComposeC2S{conf_id, number} -> PackItemComposeS2C{error}. Had no handler (empty confirmation). From the
# client (Bag.ItemMergeViewLogic::BuildItemData / On_MergeButtonEvent): the merge window is opened for an item
# row with Merge set; conf_id is that row (the item made), the material is item Merge, Mergeamount of it per
# piece (most = material count // Mergeamount), and Consumeamount of Consumeid per piece (shown as unit price,
# e.g. 20 x 204000001 + 200 gold -> 1 x 204000002); after the reply the client shows its own success prompt
# (1096) or the error. Assumed (no capture): material (0x0802) and price (0x0405 / 0x0802) are taken, then the
# made items arrive without a reward pop-up, then the reply; too few material or too little to pay -> FAILED.
MSG_ITEM_COMPOSE = 0x0804


def _pos(v) -> int:
    return v if isinstance(v, int) and v > 0 else 0


async def handle_item_compose(client, pb: bytes):
    req = P.PackItemComposeC2S.FromString(pb)
    acc = client.account
    row = ITEMS.get(req.conf_id) or {}
    number = req.number
    material, per = _pos(row.get("Merge")), _pos(row.get("Mergeamount"))
    price_id, price = _pos(row.get("Consumeid")), _pos(row.get("Consumeamount")) * max(number, 0)
    is_currency = bool(price_id) and acc.is_currency(price_id)
    have_price = (acc.get_currency(price_id) if is_currency else acc.item_count(price_id)) if price_id else 0
    have = acc.item_count(material) if material else 0
    if number <= 0 or not material or not per or have < per * number or (price and have_price < price):
        log.info(f"  ITEM COMPOSE {req.conf_id} x{number}: refused")
        await client.send_packet(MSG_ITEM_COMPOSE, P.PackItemComposeS2C(error=P.FAILED).SerializeToString())
        return
    await client.send_packet(MSG_ITEM_CHANGE, wire.build([(1, 2, acc.set_item(material, have - per * number))]))
    if price:
        if is_currency:
            await client.send_packet(0x0405, wire.build([(1, 2, acc.set_currency(price_id, have_price - price))]))
        else:
            await client.send_packet(MSG_ITEM_CHANGE,
                                     wire.build([(1, 2, acc.set_item(price_id, acc.item_count(price_id) - price))]))
    await pvp.HOOKS["grant_rewards"](client, [(req.conf_id, number)], False)
    acc.save()
    await client.send_packet(MSG_ITEM_COMPOSE, b"")
    log.info(f"  ITEM COMPOSE {req.conf_id} x{number}: -{per * number} of {material}, -{price} of {price_id}")


# --- boost cards (0x0807) ---------------------------------------------------------------------------------
# PackUpgradeItemUseC2S{inst_id = the item, number 1, item_id, level_inst_id = the chosen card / memory}
# -> {error}. Had no handler (empty confirmation). Items 106002001-3 ("SSR / UR / SP Player Boost Card",
# Itemtype 108: "max out their Level, Star Level, and Training Level") and 106003001-3 (Legendary / Mythic /
# Supreme Memory, Itemtype 109: "max out its Level"). From the client (Bag.SelectionUpgradeViewLogic::UpdateView,
# the list it offers): a card with Itemresult[0] <= playerrare < Itemresult[1] and level < Itemresult[2] or
# star < Itemresult[3]; a memory with Itemresult[0] <= recalling.Star < Itemresult[1] and level < Itemresult[2].
# So the card gets level [2] (80), star [3] (6) and training step [4] (7, at most the card's last step, with
# the training skills that come with the steps, as 0x0908); the memory gets level and max level [2] (80), EXP 0.
# Assumed (no capture): item -1 (0x0802), the card (0x0902 UPDATE) or memory (0x3C02 update), the empty reply;
# a card / memory the client would not offer, or no such item -> FAILED.
MSG_UPGRADE_USE = 0x0807
CARD_BOOST, MEMORY_BOOST = 108, 109  # item.json Itemtype


def _boost_card(acc, inst: int, res: list):
    card = acc.get_card(inst)
    if card is None or len(res) < 5:
        return None
    f = wire.parse(card)
    conf, level, star, train = wire.get(f, 3, 0), wire.get(f, 4, 1), wire.get(f, 6, 0), wire.get(f, 7, 0)
    rare = (gameconfig.PLAYERS.get(conf) or {}).get("Rare") or 0
    if not (res[0] <= rare < res[1]) or (level >= res[2] and star >= res[3]):
        return None
    steps = [k % 10 for k in gameconfig.TRAIN if k // 10 == conf and k % 10 <= res[4]]
    train = max([train] + steps)
    f = wire.set_varint(wire.set_varint(f, 4, max(level, res[2])), 6, max(star, res[3]))
    f = [x for x in wire.set_varint(f, 7, train) if x[0] != 5]  # no leftover EXP
    have = []
    for num, wt, v in f:
        if num == 8:
            have += _packed_ints(v) if wt == 2 else [v]
    due = [sid for sid, at in gameconfig.train_skills(conf).items()
           if at <= train and not any(h // 100 == sid // 100 for h in have)]
    if due:
        f = [x for x in f if x[0] != 8] + [(8, 2, b"".join(wire.varint(x) for x in have + due))]
        f.sort(key=lambda x: x[0])
    return wire.build(f)


def _packed_ints(b: bytes) -> list:
    out, i = [], 0
    while i < len(b):
        v, shift = 0, 0
        while True:
            c = b[i]
            i += 1
            v |= (c & 0x7F) << shift
            shift += 7
            if not c & 0x80:
                break
        out.append(v)
    return out


async def handle_upgrade_use(client, pb: bytes):
    import recalling
    from accounts import card_info
    req = P.PackUpgradeItemUseC2S.FromString(pb)
    acc = client.account
    item_id = acc.item_by_inst(req.inst_id) or req.item_id
    row = ITEMS.get(item_id) or {}
    res = [x for x in (row.get("Itemresult") or []) if isinstance(x, int)]
    have = acc.item_count(item_id) if item_id else 0
    card = memory = None
    if have >= 1 and row.get("Itemtype") == CARD_BOOST:
        card = _boost_card(acc, req.level_inst_id, res)
    elif have >= 1 and row.get("Itemtype") == MEMORY_BOOST and len(res) >= 3:
        memory = recalling.get(acc, req.level_inst_id)
        if memory is None or not (res[0] <= recalling.star(memory) < res[1]) or memory.level >= res[2]:
            memory = None
    if card is None and memory is None:
        log.info(f"  BOOST item {item_id} on {req.level_inst_id}: refused")
        await client.send_packet(MSG_UPGRADE_USE, P.PackUpgradeItemUseS2C(error=P.FAILED).SerializeToString())
        return
    await client.send_packet(MSG_ITEM_CHANGE, wire.build([(1, 2, acc.set_item(item_id, have - 1))]))
    if card is not None:
        acc.put_card(card)
        await client.send_packet(MSG_CARD_CHANGE, wire.build([(1, 2, card_info(card)), (2, 0, 1)]))  # UPDATE
    else:
        memory.level, memory.max_level, memory.exp = res[2], max(memory.max_level, res[2]), 0
        acc.put_recalling(memory.SerializeToString())
        await client.send_packet(recalling.MSG_UPDATE, recalling._update(updates=[memory]))
    acc.save()
    await client.send_packet(MSG_UPGRADE_USE, b"")
    log.info(f"  BOOST item {item_id} on {req.level_inst_id}: done")


HANDLERS = {MSG_ITEM_USE: handle_item_use, MSG_ITEM_SALE: handle_item_sale, MSG_ITEM_COMPOSE: handle_item_compose,
            MSG_UPGRADE_USE: handle_upgrade_use}
