"""Debug: gaps between override serves in several units; which unit makes every reuse >= the CD value."""
from collections import Counter, defaultdict
from pathlib import Path
import calibrate, skills
over = {}
for sid, s in skills.SKILLS.items():
    ks = {(t.get("Key"), t.get("Cmp"), t.get("Value")) for t in s.get("Trigger") or []}
    if ("HandServeControlResult", "NE", 1) in ks:
        for e in s.get("SkillEffect") or []:
            if e.get("Key") == "OverrideSkill":
                over[e["V1"]] = (sid, s.get("CDType"), s.get("CDValue"))
res = defaultdict(Counter)
for path in sorted((Path(__file__).parent.parent.parent / "game-capture-setup" / "decoded").glob("*match_msgs.json")):
    for info, rallies in calibrate.matches_in(path):
        n = Counter()
        last = {}
        for fr in rallies:
            hits = [f.round_data.hit_data for f in fr if f.HasField("round_data") and f.round_data.HasField("hit_data")]
            prev = None
            for h in hits:
                side = h.hit_player >= 10
                if h.formula_type == 1:
                    p = h.hit_player
                    USED = h.skill_id in over
                    if True:
                        if p in last:
                            d = {u: n[u] - last[p][u] for u in ("rally", "touch", "cross", "h0", "h1")}
                            mine, theirs = ("h1", "h0") if p >= 10 else ("h0", "h1")
                            d["ownteam"], d["oppteam"] = d.pop(mine), d.pop(theirs)
                            for u, v in d.items():
                                res[(USED, u)][min(v, 15)] += 1
                        if USED:
                            last[p] = Counter(n)
                if prev is not None and side != prev:
                    n["cross"] += 1
                prev = side
                n["touch"] += 1
                n["h1" if side else "h0"] += 1
            n["rally"] += 1
for k in sorted(res):
    print(k, sorted(res[k].items()))
