"""Debug: compare the buffs acting on a touch's property in our replay with Garena's (property_data:
every change of a player's property carries the buff that made it; the sum of a buff's deltas since the
match start is what it adds right now).
Usage: dbg_gbuffs.py [--conf C] [--formula F] [--key attr] [--show N] files..."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
import calibrate, engine, skills

ap = argparse.ArgumentParser()
ap.add_argument("--conf", type=int)
ap.add_argument("--formula", type=int)
ap.add_argument("--show", type=int, default=0)
ap.add_argument("--all", action="store_true", help="also touches that match")
ap.add_argument("files", nargs="*")
a = ap.parse_args()
paths = [Path(p) for p in a.files] or sorted((Path(__file__).parent.parent.parent / "game-capture-setup" / "decoded").glob("*match_msgs.json"))

B = [None]
init = skills.Battle.__init__
def ninit(self, *x, **k):
    init(self, *x, **k); B[0] = self
skills.Battle.__init__ = ninit

ours_only, garena_only, nbad, shown = Counter(), Counter(), [0], [0]
for path in paths:
    for info, rallies in calibrate.matches_in(path):
        # Garena's contributions at each hit frame, in replay order
        snaps = []
        contrib = defaultdict(float)  # (pid, prop, buff) -> value
        stats = engine.stats_for(info)
        for frames in rallies:
            for f in frames:
                for cp in f.property_data.changed_property:
                    for at in cp.attrs:
                        if cp.buff_id > 0:
                            contrib[(cp.player_id, at.type, cp.buff_id)] += at.delta
                if f.HasField("round_data") and f.round_data.HasField("hit_data"):
                    h = f.round_data.hit_data
                    if (h.formula_type in engine.ATTR and calibrate.DES.search(h.power_des or "")
                            and h.hit_player in stats):
                        snaps.append(dict(contrib))

        it = iter(snaps)
        class R(list):
            def append(s, r):
                g = next(it)
                if a.conf and r["conf"] != a.conf or a.formula and r["formula"] != a.formula:
                    return
                o, gv = r["attr"]
                if not gv or (abs(o / gv - 1) <= 0.02 and not a.all):
                    return
                nbad[0] += 1
                pid, b_ = r["pid"], B[0]
                prop = engine.ATTR[r["formula"]]
                if r["formula"] == engine.SPIKE and b_.attr(pid, 0) > b_.attr(pid, 1):
                    prop = 0
                base = b_.stats[pid].get(prop, 0)
                mine = {}
                for b in b_._active(pid):
                    t = skills._flat(b.row.get("ModifyTarget"))
                    if skills._num(b.row.get("Type")) == 2 and (prop in t or 200 + prop in t):
                        v = b_._buff_value(b, pid) * b.stacks
                        pct = skills._num(b.row.get("ModifyType"), 1) == 2 or 200 + prop in t
                        mine[b.id] = base * v / 10000 if pct else v / 10000
                theirs = {k[2]: v for k, v in g.items() if k[0] == pid and k[1] == prop and abs(v) > 0.5}
                for k in mine.keys() - theirs.keys():
                    ours_only[k] += 1
                for k in theirs.keys() - mine.keys():
                    garena_only[k] += 1
                for k in mine.keys() & theirs.keys():
                    if abs(mine[k] - theirs[k]) > 0.01 * max(abs(theirs[k]), 1):
                        ours_only[(k, "value")] += 1
                if shown[0] < a.show:
                    shown[0] += 1
                    print(path.name, "p", pid, "conf", r["conf"], "F", r["formula"], "ours %.0f garena %.0f" % (o, gv))
                    for k in sorted(mine.keys() | theirs.keys()):
                        print("    %10s ours %8.1f garena %8.1f" % (k, mine.get(k, 0), theirs.get(k, 0)))
                list.append(s, r)
        calibrate.replay(info, rallies, R())
print("touches", nbad[0])
print("ours only:", ours_only.most_common(25))
print("garena only:", garena_only.most_common(25))
