"""Debug: at which moment does Garena take a touch's stat? Compare the power_des attr with Garena's own
property value (property_data) at: the toucher's hit frame (after its changes), before them, the frame of
the previous touch by the other team (before / after its changes), the previous touch at all."""
from collections import Counter, defaultdict
from pathlib import Path
import calibrate, engine
res = defaultdict(Counter)
between = defaultdict(Counter)
log = []
for D in sorted(Path("../../game-capture-setup/decoded").glob("*match_msgs.json")):
    for info, rallies in calibrate.matches_in(D):
        stats = engine.stats_for(info)
        val = {}
        snaps = []  # (frame, team, before, after) per hit
        for fr in rallies:
            for f in fr:
                before = dict(val)
                for cp in f.property_data.changed_property:
                    for a in cp.attrs:
                        val[(cp.player_id, a.type)] = a.val
                        log.append((len(snaps), cp.player_id, a.type, cp.buff_id))
                if not (f.HasField("round_data") and f.round_data.HasField("hit_data")):
                    continue
                h = f.round_data.hit_data
                team = h.hit_player >= engine.TEAM_IDS
                m = calibrate.DES.search(h.power_des or "")
                if m and h.formula_type in engine.ATTR and h.hit_player in stats:
                    g = float(m.group(1))
                    prop = engine.ATTR[h.formula_type]
                    k = (h.hit_player, prop)
                    if abs(val.get((h.hit_player, 0), -1) - g) < abs(val.get(k, -1) - g):
                        k = (h.hit_player, 0)
                    near = lambda d: k in d and abs(d[k] - g) <= 0.02 + 1e-5 * g
                    opp = next((s for s in reversed(snaps) if s[1] != team), None)
                    prev = snaps[-1] if snaps else None
                    tags = []
                    if near(val): tags.append("own after")
                    if near(before): tags.append("own before")
                    if opp and near(opp[3]): tags.append("opp after")
                    if opp and near(opp[2]): tags.append("opp before")
                    if prev and near(prev[3]): tags.append("prev after")
                    res[h.formula_type][" + ".join(tags) or "none"] += 1
                    if opp and h.formula_type in (2, 7):
                        oi = snaps.index(opp)
                        grp = "opp" if ("opp after" in tags and "own after" not in tags) else "own" if ("own after" in tags and "opp after" not in tags and "opp before" not in tags) else None
                        if grp:
                            for i, p, t, b in log:
                                if i > oi and p == h.hit_player and t == k[1]:
                                    between[(grp, h.formula_type)][b] += 1
                snaps.append((f.frame_index, team, before, dict(val)))
            snaps.clear(); log.clear()
for fm in sorted(res):
    print("F%d" % fm, res[fm].most_common(8))
for g in sorted(between):
    print(g, between[g].most_common(12))
