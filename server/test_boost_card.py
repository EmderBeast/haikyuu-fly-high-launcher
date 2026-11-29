"""Boost cards (0x0807 PackUpgradeItemUseC2S, pack.handle_upgrade_use): a Player Boost Card brings a card whose
rarity is in [Itemresult[0], Itemresult[1]) to level [2], star [3] and training step [4] (with the training
skills); a Memory Boost Card brings a memory of that Star range to level [2]; cards / memories the client would
not offer are refused. Temporary accounts, no port.
  python test_boost_card.py
"""
import asyncio
import tempfile
from pathlib import Path

import accounts

TMP = Path(tempfile.mkdtemp(prefix="hfh-boost-"))
accounts.ACCOUNTS = TMP
import pvp  # noqa: E402
pvp.ACCOUNTS, pvp.STORE = TMP, TMP / "pvp.json"
import server  # noqa: E402
import gameconfig  # noqa: E402
import matches  # noqa: E402
import pack  # noqa: E402
import recalling  # noqa: E402
import wire  # noqa: E402
from missions import Missions  # noqa: E402

P = matches.P
checks = []
SSR_BOOST, MEMORY_BOOST = 106002001, 106003001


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


async def use(c, item, target):
    c.sent.clear()
    inst = c.account.items[item]["inst_id"]
    await server.MESSAGE_HANDLERS[pack.MSG_UPGRADE_USE](c, P.PackUpgradeItemUseC2S(
        inst_id=inst, number=1, item_id=item, level_inst_id=target).SerializeToString())
    return P.PackUpgradeItemUseS2C.FromString(c.sent[-1][1])


def cards_of(acc):
    out = {}
    for raw in list(acc.b.cards.values()) + list(acc.cards):
        f = wire.parse(raw)
        out[wire.get(f, 1)] = f
    return out


async def main():
    check("handler registered", pack.MSG_UPGRADE_USE in server.MESSAGE_HANDLERS)
    c = FakeClient(991501)
    c.account = accounts.Account(991501, accounts.CAPTURED)
    c.missions = Missions(c.account)
    acc = c.account
    res = pack.ITEMS[SSR_BOOST]["Itemresult"]
    cards = cards_of(acc)
    rare = lambda f: (gameconfig.PLAYERS.get(wire.get(f, 3, 0)) or {}).get("Rare")  # noqa: E731
    low = next(i for i, f in cards.items() if rare(f) == 4 and wire.get(f, 4, 1) < 80
               and any(k // 10 == wire.get(f, 3) for k in gameconfig.TRAIN))
    other = next(i for i, f in cards.items() if rare(f) not in (None, 4))
    acc.set_item(SSR_BOOST, 2)
    r = await use(c, SSR_BOOST, other)
    check("card of another rarity: refused, item kept", r.error != 0 and acc.item_count(SSR_BOOST) == 2)
    r = await use(c, SSR_BOOST, low)
    ids = [m for m, _ in c.sent]
    check("item, card update, empty reply", r.error == 0 and ids == [pack.MSG_ITEM_CHANGE, pack.MSG_CARD_CHANGE,
                                                                      pack.MSG_UPGRADE_USE], [hex(i) for i in ids])
    f = wire.parse(acc.get_card(low))
    conf = wire.get(f, 3)
    last = max(k % 10 for k in gameconfig.TRAIN if k // 10 == conf)
    check("level 80, star 6, last training step", (wire.get(f, 4), wire.get(f, 6), wire.get(f, 7))
          == (res[2], res[3], min(res[4], last)), (wire.get(f, 4), wire.get(f, 6), wire.get(f, 7)))
    have = []
    for num, wt, v in f:
        if num == 8:
            have += pack._packed_ints(v) if wt == 2 else [v]
    due = gameconfig.train_skills(conf)
    check("training skills present", all(any(h // 100 == s // 100 for h in have) for s in due), (have, due))
    check("item 2 -> 1", acc.item_count(SSR_BOOST) == 1)
    r = await use(c, SSR_BOOST, low)
    check("already maxed: refused", r.error != 0 and acc.item_count(SSR_BOOST) == 1)

    mres = pack.ITEMS[MEMORY_BOOST]["Itemresult"]
    mems = {i: P.PlayerRecalling.FromString(raw) for i, raw in acc.all_recallings().items()}
    mem = next((i for i, m in mems.items() if mres[0] <= recalling.star(m) < mres[1] and m.level < mres[2]), None)
    if mem is None:  # a new legendary memory at level 1 (max level 20 like every new one)
        conf = next(i for i, r in recalling.RECALLING.items() if mres[0] <= (r.get("Star") or 0) < mres[1])
        new = P.PlayerRecalling(inst_id=99150100001, conf_id=conf, level=1, max_level=20)
        acc.put_recalling(new.SerializeToString())
        mem, mems[99150100001] = 99150100001, new
    acc.set_item(MEMORY_BOOST, 1)
    if mem is None:
        check("a memory to boost in the baseline", False)
    else:
        r = await use(c, MEMORY_BOOST, mem)
        m = recalling.get(acc, mem)
        check("memory: level and max level 80, update sent", r.error == 0 and (m.level, m.max_level, m.exp)
              == (mres[2], max(mres[2], mems[mem].max_level), 0)
              and recalling.MSG_UPDATE in [i for i, _ in c.sent], (m.level, m.max_level))
    acc.set_item(MEMORY_BOOST, 1)
    r = await use(c, MEMORY_BOOST, low)
    check("memory boost on a card: refused", r.error != 0)
    print(f"\n{sum(checks)}/{len(checks)} checks passed")
    raise SystemExit(0 if all(checks) else 1)


asyncio.run(main())
