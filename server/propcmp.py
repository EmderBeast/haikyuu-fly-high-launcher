"""Per-touch check of one card's attribute against Garena's property_data.

Garena reports a player's attribute value after every single buff change (property_data: player, buff,
value), cumulative over the match. This replays the captures (calibrate.replay) and, at each touch of the
card, compares our battle.attr with Garena's last value before the cut frame; at the first mismatches it
prints Garena's steps (buff, value) and our buffs, so a missing / extra stack shows as its exact amount.

Usage: python propcmp.py CONF PROP [FORMULAS]   e.g. python propcmp.py 5702 3 6  (5702, Block, blocks)
CUT=ann (default) cuts at the touch's announcement, CUT=hit at its hit frame. Garena works a touch out at
its announcement: its before-skills' buffs follow the announcement, its after-touch ones are already sent
before the hit, so neither cut is exact; compare both.
"""
import sys, collections, statistics
sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
import calibrate, skills, engine
CONF, PROP = int(sys.argv[1]), int(sys.argv[2])
FORMS = {int(x) for x in sys.argv[3].split(",")} if len(sys.argv) > 3 else None
import os
CUT = os.environ.get('CUT', 'ann')
res = []; cur = {}; SHOW = []
ob = skills.Battle.before_touch
def bt(self, pid, formula, link, sid):
    cur["k"] += 1
    ctx = ob(self, pid, formula, link, sid)
    if self.cards[pid].conf_id == CONF and (FORMS is None or formula in FORMS) and cur["k"] < len(cur["hits"]):
        hf = cur["hits"][cur["k"]]
        g = cur["base"].get((pid, PROP))
        seqg = list(cur["seq"].get(pid, []))
        for f in cur["frames"]:
            if f.frame_index >= hf: break
            for pc in f.property_data.changed_property:
                if pc.player_id == pid:
                    for a in pc.attrs:
                        if a.type == PROP:
                            g = a.val; seqg.append((pc.buff_id, round(a.val)))
        if g:
            ours = self.attr(pid, PROP)
            res.append((ours / g, ours, g, formula, cur["name"], cur["rally"], hf))
            if abs(ours / g - 1) > 0.005 and len(SHOW) < 3 and cur["rally"] >= int(os.environ.get("MINRALLY", "0")):
                SHOW.append(1)
                print("MISMATCH", cur["name"], "rally", cur["rally"], "hit", hf, "ours", round(ours), "garena", round(g))
                print("   garena steps", seqg[-25:])
                print("   ours", sorted((b.id, b.stacks) for b in self._active(pid) if PROP in skills._flat(b.row.get("ModifyTarget")) and skills._num(b.row.get("Type")) == 2), "base", self.stats[pid].get(PROP))
    return ctx
skills.Battle.before_touch = bt
for path in sorted(calibrate.DECODED.glob("*match_msgs.json")):
    for info, rallies in calibrate.matches_in(path):
        if not any(p.info.conf_id == CONF for p in list(info.home.formation.players) + list(info.away.formation.players)): continue
        cur["base"] = {}; cur["seq"] = {}; cur["name"] = path.name
        class RL(list):
            def __iter__(s):
                prev = None
                for i, frames in enumerate(list.__iter__(s)):
                    if prev is not None:
                        for f in prev:
                            for pc in f.property_data.changed_property:
                                for a in pc.attrs:
                                    cur["base"][(pc.player_id, a.type)] = a.val
                                    if a.type == PROP: cur["seq"].setdefault(pc.player_id, []).append((pc.buff_id, round(a.val)))
                    cur["frames"] = frames; cur["k"] = -1; cur["rally"] = i + 1
                    hits = []
                    for f in frames:
                        if f.HasField("round_data") and f.round_data.HasField("hit_data") and f.round_data.hit_data.formula_type in engine.ATTR:
                            h = f.round_data.hit_data
                            ann = [g.frame_index for g in frames if g.frame_index <= f.frame_index and g.HasField("round_data")
                                   and g.round_data.action_data.ByteSize() and g.round_data.action_data.hit_player == h.hit_player
                                   and g.round_data.action_data.formula_type == h.formula_type]
                            hits.append(max(ann) if ann and CUT == "ann" else f.frame_index)
                    cur["hits"] = hits
                    prev = frames
                    yield frames
        calibrate.replay(info, RL(rallies), [])
ok = sum(abs(r[0] - 1) <= 0.005 for r in res)
print(f"{CONF} prop {PROP}: {ok}/{len(res)} within 0.5 %, median {statistics.median(r[0] for r in res):.4f}")
print(collections.Counter(round(r[0], 3) for r in res).most_common(10))
for r in [r for r in res if abs(r[0] - 1) > 0.005][:12]: print("  ", [round(x, 3) if isinstance(x, float) else x for x in r])
