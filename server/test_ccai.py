"""CC-KI (ccai.py): off by default, only in club boss rooms, no choice windows for the client, the choices follow the
plan, its substitutions are shown in the rally's frames, and other matches stay as they are."""
import json, random, tempfile
from pathlib import Path
import accounts
TMP = Path(tempfile.mkdtemp()); accounts.ACCOUNTS = TMP
import pvp; pvp.ACCOUNTS, pvp.STORE = TMP, TMP / "pvp.json"
import server, matches, livematch, ccai  # noqa: F401  (server wires the modules up)
P = matches.P
fails = []


def check(name, ok, info=""):
    print(("ok  " if ok else "FAIL"), name, info)
    if not ok:
        fails.append(name)


def room(seed, kind=None):
    random.seed(seed)
    args = P.PVPRoomArgs(pvp_type=P.FIGHT_ASSOC_BOSS if kind is None else kind, pvp_args=[0, 1000201])
    return matches.build_room(args.SerializeToString(), accounts.Account(9992), 9992, "x")[1].live


def switch(on):
    (TMP / ccai.SWITCH).write_text(json.dumps({"on": on}), encoding="utf-8")


check("off without the switch file", room(1).policy is None)
switch(False)
check("off when switched off", room(1).policy is None)
switch(True)
live = room(1)
check("on in a club boss room", live.policy is not None and not live.show_windows)

windows = 0
wrong = []
real = live.policy.choose


def choose(kind, offered, front, setter, spikes):
    r = real(kind, offered, front, setter, spikes)
    for pid, sid in r:
        if (pid, sid) not in offered or (kind == "spike" and pid == setter):
            wrong.append((kind, pid, sid))
    return r


live.policy.choose = choose
while not live.over and live.rally_no < 11:
    for b in live.next_rally():
        windows += bool(P.FrameData.FromString(b).skill_data.ultimate_skills)
check("rallies run without choice windows", windows == 0, f"{windows}")
check("only offered choices, never the setter", not wrong, str(wrong[:3]))
check("the match is played through", live.rally_no >= 5, f"{live.rally_no} rallies {live.score}")

# the plan on a line-up that has its cards (any room, cards renamed: only the choice logic is looked at)
live = room(3)
pol = ccai.Policy(live)
ids = [5203, 5701, 5702, 5302, 1508, 5104, 1513, 5402, 5102, 1105, 5501]
pol.conf = dict(enumerate(ids))
pol.pid = {c: i for i, c in enumerate(ids)}
at = {c: i for i, c in enumerate(ids)}
plain = lambda *c: [(at[x], 10300) for x in c]
who = lambda r: ids[r[0][0]]
live.rally_no = 1
check("rally 1: Futakuchi first", who(pol.choose("spike", plain(5701, 5104, 5302), (), at[5102], 0)) == 5104)
check("then Korai", who(pol.choose("spike", plain(5701, 5104, 5302), (), at[5102], 1)) == 5701)
live.rally_no = 2
check("rally 2: Korai first", who(pol.choose("spike", plain(5701, 1105), (), at[5102], 0)) == 5701)
check("then Tanaka", who(pol.choose("spike", plain(5701, 1105), (), at[5102], 1)) == 1105)
live.rally_no = 3
front = (at[5302], at[5702], at[5701])
ult = lambda c, sid: (at[c], sid)
check("block: Kuroo's ultimate first",
      who(pol.choose("defense", plain(5701) + [ult(5702, 57024111), ult(5302, 53024111)], front, 0, 0)) == 5302)
check("block: then Hirugami's",
      who(pol.choose("defense", plain(5701, 5302) + [ult(5702, 57024111)], front, 0, 0)) == 5702)
check("block: no ultimate, Korai in front", who(pol.choose("defense", plain(5302, 5702, 5701), front, 0, 0)) == 5701)
check("block: no ultimate, Korai in the back",
      who(pol.choose("defense", plain(5302, 5702), front[:2], 0, 0)) == 5302)
live.stance[0] = [0, 1, 2, 3, 4, 5]
live.libero[0] = 6
live.subs_left[0] = 4
live.rally_no = 2
got = [(ids[a], ids[b]) for a, b in pol.substitutions()]
check("substitutions after rally 1", got == [(1105, 1508), (5402, 5104)], str(got))
live.rally_no = 4
got = [(ids[a], ids[b]) for a, b in pol.substitutions()]
check("Aone goes after rally 3", got == [(5102, 5203)], str(got))

switch(True)
other = room(1, P.FIGHT_TOKYO) if hasattr(P, "FIGHT_TOKYO") else None
check("other matches stay without it", other is None or other.policy is None)

print("FAILED: " + ", ".join(fails) if fails else "all ok")
raise SystemExit(bool(fails))
