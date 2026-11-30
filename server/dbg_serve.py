"""Debug: every serve of a player with a 'HandServeControlResult NE 1' override skill in our replay: our
cooldown of that skill, did Garena use the override, the serve multiplier, was it a hand serve (0x0307 in
that rally)."""
import json
from collections import Counter
from pathlib import Path
import calibrate, skills
P = calibrate.P
trig = {}
for sid, s in skills.SKILLS.items():
    ks = {(t.get("Key"), t.get("Cmp"), t.get("Value")) for t in s.get("Trigger") or []}
    if ("HandServeControlResult", "NE", 1) in ks:
        trig[sid] = [e["V1"] for e in s.get("SkillEffect") or [] if e.get("Key") == "OverrideSkill"]
B = [None]
init = skills.Battle.__init__
def ninit(self, *a, **k):
    init(self, *a, **k); B[0] = self
skills.Battle.__init__ = ninit
c = Counter()
cur = {}
bt = skills.Battle.before_touch
def nbt(self, pid, formula, link, skill_id):
    if formula == 1:
        mine = [s["ID"] for s, lv in self.skills.get(pid, []) if s["ID"] in trig]
        if mine:
            s = mine[0]
            cd = self.cd.get((pid, s))
            used = skill_id in trig[s]
            c[(cur["file"], "hand" if cur["hand"] else "auto", "ourCD" if cd else "ready", "garena override" if used else "garena default", cur["mult"])] += 1
    return bt(self, pid, formula, link, skill_id)
skills.Battle.before_touch = nbt
for path in sorted((Path(__file__).parent.parent.parent / "game-capture-setup" / "decoded").glob("*match_msgs.json")):
    # rallies with a hand serve: (match no, game, round)
    hands, mi = set(), -1
    for m in json.loads(path.read_text()):
        if m["dir"] != "S->C":
            continue
        if m["msg_id"] == "0x0302":
            mi += 1
        elif m["msg_id"] == "0x0307":
            x = P.PVPHandleServeS2C.FromString(calibrate.body(m))
            if x.frames:
                f = P.FrameData.FromString(x.frames[0]); hands.add((mi, f.game_id, f.round_id))
    for mi, (info, rallies) in enumerate(calibrate.matches_in(path)):
        # one rally at a time so we know whether it had a hand serve
        orig = calibrate.morale_casts
        sv = {}
        for frames in rallies:
            for f in frames:
                if f.HasField("round_data") and f.round_data.HasField("hit_data") and f.round_data.hit_data.formula_type == 1:
                    mt = calibrate.DES.search(f.round_data.hit_data.power_des or "")
                    sv[id(frames)] = mt.group(2) if mt else "-"
        def mc(frames):
            cur.update(file=path.name[:14], hand=(mi, frames[0].game_id, frames[0].round_id) in hands, mult=sv.get(id(frames), "-"))
            return orig(frames)
        calibrate.morale_casts = mc
        calibrate.replay(info, rallies, [])
        calibrate.morale_casts = orig
tot = Counter()
for k, v in sorted(c.items(), key=str):
    tot[k[1:4]] += v
    print(k, v)
print(tot)
