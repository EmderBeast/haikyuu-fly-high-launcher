"""Debug: for every captured touch, find where in Garena's property log (property_data of that player and
stat since the previous touch) the value equals the touch's attr, and count which buffs came in before
(counted) and after (not counted for this touch). Grouped by the TimePoint of the skill that gives the buff."""
import sys
from collections import Counter, defaultdict
from pathlib import Path
import calibrate, engine, skills

paths = [Path(p) for p in sys.argv[1:]] or sorted((Path(__file__).parent.parent.parent / "game-capture-setup" / "decoded").glob("*match_msgs.json"))
giver = defaultdict(set)  # buff id -> TimePoints of skills that give it
for sid, s in skills.SKILLS.items():
    for e in s.get("SkillEffect") or []:
        if str(e.get("Key", "")).startswith("AddBuff") and isinstance(e.get("V1"), int):
            for lv in range(0, 6):
                giver[e["V1"] + (lv if "ByLevel" in e["Key"] else 0)].add(skills._num(s.get("TimePoint")))
counted, late = Counter(), Counter()
bytp = defaultdict(Counter)
found = nf = 0
for path in paths:
    for info, rallies in calibrate.matches_in(path):
        stats = engine.stats_for(info)
        log = defaultdict(list)  # (pid, prop) -> [(frame, val, buff)] since that player's last touch
        for frames in rallies:
            for f in frames:
                for cp in f.property_data.changed_property:
                    for at in cp.attrs:
                        log[(cp.player_id, at.type)].append((f.frame_index, at.val, cp.buff_id))
                if not (f.HasField("round_data") and f.round_data.HasField("hit_data")):
                    continue
                h = f.round_data.hit_data
                m = calibrate.DES.search(h.power_des or "")
                if not m or h.formula_type not in engine.ATTR or h.hit_player not in stats:
                    continue
                g = float(m.group(1))
                pid = h.hit_player
                for prop in (engine.ATTR[h.formula_type], 0):
                    seq = log.get((pid, prop), [])
                    idx = [i for i, x in enumerate(seq) if abs(x[1] - g) <= 0.01 + 1e-5 * g]
                    if idx:
                        break
                if not idx or len(seq) < 2:
                    nf += bool(seq)
                    continue
                i = idx[-1]
                # the run of changes after i up to the hit frame (frame-local: same frame as i or later)
                after = [x for x in seq[i + 1:] if x[2] > 0]
                if after:
                    found += 1
                    for fr, v, b in after:
                        late[(b, h.formula_type)] += 1
                        for tp in giver.get(b, {-1}):
                            bytp[(tp, h.formula_type)]["late"] += 1
                    for fr, v, b in seq[max(0, i - 3):i + 1]:
                        if b > 0 and fr == seq[i][0]:
                            counted[(b, h.formula_type)] += 1
                            for tp in giver.get(b, {-1}):
                                bytp[(tp, h.formula_type)]["counted"] += 1
                for k in list(log):
                    if k[0] == pid:
                        log[k] = log[k][-1:]  # keep the current value only
print("touches with buffs after the value used:", found, "value not found:", nf)
print("late buffs:", late.most_common(40))
print("TP5 by buff:", sorted(((k, late[k], counted[k]) for k in set(late) | set(counted) if 5 in giver.get(k[0], ())), key=lambda x: -x[1] - x[2])[:40])
print("counted (same frame, before):", counted.most_common(20))
print("by giver TimePoint:", {k: dict(v) for k, v in sorted(bytp.items())})
