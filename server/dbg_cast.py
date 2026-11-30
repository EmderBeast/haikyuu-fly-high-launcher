"""Debug: rallies where Garena casts a skill and our replay does not (or the other way round).
Usage: dbg_cast.py skill_id [max] files..."""
import sys
from pathlib import Path
import calibrate, skills
sid, most = int(sys.argv[1]), int(sys.argv[2])
import os
MODE = os.environ.get("MODE", "")
paths = [Path(p) for p in sys.argv[3:]] or sorted((Path(__file__).parent.parent.parent / "game-capture-setup" / "decoded").glob("*match_msgs.json"))
ours = []
run = skills.Battle._run
def nrun(self, skill, pid, lv, ctx, **k):
    r = run(self, skill, pid, lv, ctx, **k)
    if r and skill["ID"] == sid:
        ours.append(self._rally_no)
    return r
skills.Battle._run = nrun
rs = skills.Battle.rally_start
def nrs(self, *a, **k):
    self._rally_no = getattr(self, "_rally_no", -1) + 1
    return rs(self, *a, **k)
skills.Battle.rally_start = nrs
shown = 0
tot = [0, 0, 0]
for path in paths:
    for info, rallies in calibrate.matches_in(path):
        ours.clear()
        calibrate.replay(info, rallies, [])
        for i, frames in enumerate(rallies):
            g = sum(c.skill_id == sid for f in frames for c in f.skill_data.casting_skills)
            o = ours.count(i)
            tot[0] += g; tot[1] += o; tot[2] += g != o
            if (g > o if MODE == ">" else g < o if MODE == "<" else g != o) and shown < most:
                shown += 1
                print(path.name, "rally", i, "garena", g, "ours", o)
                for f in frames:
                    cs = [c.skill_id for c in f.skill_data.casting_skills if c.skill_id == sid]
                    if f.HasField("round_data") and f.round_data.HasField("hit_data"):
                        h = f.round_data.hit_data
                        print("   ", f.frame_index, "hit p%d F%d res%d" % (h.hit_player, h.formula_type, h.hit_result), "CAST" if cs else "")
                    elif cs:
                        print("   ", f.frame_index, "CAST")
print("garena casts", tot[0], "ours", tot[1], "rallies differing", tot[2])
