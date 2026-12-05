"""Placing, moving and putting away furniture (0x2304) and ending the editing (0x2323), homestead.handle_furniture_*.
Before, every edit got one captured reply with someone else's furniture. Temporary accounts, no port.
  python test_furniture.py
"""
import asyncio
import tempfile
from pathlib import Path

import accounts

TMP = Path(tempfile.mkdtemp(prefix="hfh-furn-"))
accounts.ACCOUNTS = TMP
import pvp  # noqa: E402
pvp.ACCOUNTS, pvp.STORE = TMP, TMP / "pvp.json"
import server  # noqa: E402
import matches  # noqa: E402
import homestead as H  # noqa: E402
import wire  # noqa: E402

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


async def edit(c, **kw):
    c.sent.clear()
    clear = kw.pop("clear_all", False)
    req = P.HomeFurnitureEditC2S(scene_id=3, update=P.HomeFurnitureEdit(**kw), clear_all=clear)
    await server.MESSAGE_HANDLERS[H.MSG_FURN_EDIT](c, req.SerializeToString())
    reply = P.HomeFurnitureEditS2C.FromString(next(p for m, p in c.sent if m == H.MSG_FURN_EDIT))
    pack = [P.FurniturePackItemChangeS2C.FromString(p) for m, p in c.sent if m == H.MSG_PACK_CHANGE]
    return reply, pack


async def finish(c, save):
    c.sent.clear()
    await server.MESSAGE_HANDLERS[H.MSG_FURN_FINISH](c, P.HomeFurnitureEditFinishC2S(scene_id=3, save=save).SerializeToString())
    return P.HomeFurnitureEditFinishS2C.FromString(c.sent[-1][1])


async def main():
    c = FakeClient(991401)
    await server.handle_login(c, wire.build([(1, 0, 991401), (7, 2, b"token")]))
    start = P.FurniturePackItemInfoS2C.FromString(c.account.b.pb("0x2201"))
    table = start.items[0]
    check("new account: one piece in the pack (the table)", len(start.items) == 1 and table.number == 1, table.conf_id)

    # place it (as the capture: pack_inst_id, room, direction, coord)
    r, pack = await edit(c, pack_inst_id=table.inst_id, room_id=301, direction=1, coord=P.HomeCoordFile(x=24, z=26))
    u = r.update
    check("placed: new home id, config id filled in, pack id and place echoed", u.home_inst_id and u.config_id == table.conf_id
          and u.pack_inst_id == table.inst_id and u.room_id == 301 and u.coord.x == 24 and u.coord.z == 26, str(u).replace("\n", " "))
    check("placed: the same entry in updates", len(r.updates) == 1 and r.updates[0] == u)
    check("then the pack change: none left", pack and pack[0].items[0].inst_id == table.inst_id and pack[0].items[0].number == 0)
    home = u.home_inst_id
    r, _ = await edit(c, pack_inst_id=table.inst_id, room_id=301)
    check("placing a second one: refused (pack empty)", r.err != 0)

    # move it
    r, pack = await edit(c, home_inst_id=home, room_id=302, direction=2, coord=P.HomeCoordFile(x=5, z=6))
    check("moved: new place, no pack change", r.err == 0 and r.update.room_id == 302 and r.update.coord.x == 5 and not pack)
    await finish(c, True)
    li = P.HomeInfoS2C.FromString(H.patch_info(c, c.account.b.pb("0x2301")))
    placed = [f for sc in li.furnitures_scene if sc.scene_id == 3 for f in sc.furnitures]
    check("saved: login HomeInfo has the piece where it was moved", len(placed) == 1 and placed[0].room_id == 302 and placed[0].inst_id == home)
    lp = P.FurniturePackItemInfoS2C.FromString(H.patch_pack(c, c.account.b.pb("0x2201")))
    check("saved: login pack without it", all(i.conf_id != table.conf_id for i in lp.items))

    # put it away, then cancel: back as it was
    r, pack = await edit(c, home_inst_id=home, room_id=302, is_home_delete=True)
    check("put away: delete echoed with config id, pack +1", r.update.is_home_delete and r.update.config_id == table.conf_id
          and pack and pack[0].items[0].number == 1)
    f = await finish(c, False)
    check("cancelled: reply save false", f.save is False and f.scene_id == 3)
    st = H._furn(c)
    check("cancelled: the piece is placed again, pack empty", str(home) in st["scenes"]["3"]
          and st["pack"][str(table.conf_id)]["number"] == 0)
    # clear all
    r, pack = await edit(c, clear_all=True)
    check("clear all: piece back in the pack", r.clear_all and len(r.updates) == 1 and pack and pack[0].items[0].number == 1)
    await finish(c, True)
    print(f"\n{sum(checks)}/{len(checks)} checks passed")
    raise SystemExit(0 if all(checks) else 1)


asyncio.run(main())
