"""Profile choices (0x2105-0x2111) and gender (0x2103) come back at the next login (personal.info_message).
Before 28.11.2026 they were kept but the login PersonalInfoS2C still had the baseline's. Temporary accounts.
  python test_profile_login.py
"""
import asyncio
import tempfile
from pathlib import Path

import accounts

TMP = Path(tempfile.mkdtemp(prefix="hfh-profile-"))
accounts.ACCOUNTS = TMP
import pvp  # noqa: E402
pvp.ACCOUNTS, pvp.STORE = TMP, TMP / "pvp.json"
import server  # noqa: E402
import matches  # noqa: E402
import personal  # noqa: E402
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


async def main():
    gid = 991201
    c = FakeClient(gid)
    await server.handle_login(c, wire.build([(1, 0, gid), (7, 2, b"token")]))
    H = server.MESSAGE_HANDLERS
    await H[0x2107](c, P.PersonalSentenceSetC2S(sentence="Hallo").SerializeToString())
    await H[0x210C](c, P.PersonalBirthSetC2S(birth="0101").SerializeToString())
    await H[0x2103](c, P.PersonalSexSetC2S(sex=2).SerializeToString())
    r = P.PersonalSexSetS2C.FromString(c.sent[-1][1])
    check("gender reply: the new value and a time", r.err == 0 and r.sex == 2 and r.last_set_sex > 0)
    info = P.PersonalInfoS2C.FromString(personal.info_message(gid, c.account, c.account.b.pb("0x2101")))
    check("login: sentence and birthday as chosen", info.sentence == "Hallo" and info.birth == "0101", f"{info.sentence!r} {info.birth!r}")
    check("login: gender as chosen", info.sex_type == 2 and info.last_set_sex == r.last_set_sex)
    print(f"\n{sum(checks)}/{len(checks)} checks passed")
    raise SystemExit(0 if all(checks) else 1)


asyncio.run(main())
