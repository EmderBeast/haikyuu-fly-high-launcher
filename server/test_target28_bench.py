"""Buff target 28 ("own players with a skill of tag arg", stateTargetDef) reaches bench players too: in the Garena CC
captures Aone After-School's buffs with target 28 (51033131, R2 51035221/31) sit on bench players with a block skill
as well. 7 cards use the target (1112, 5103, 5104, 5603, 5702, 5801, 5902). skills.T28_BENCH = False: court only.
  python test_target28_bench.py
"""
import skills

checks = []


def check(name, ok, detail=""):
    checks.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def skill_of_tag(tag):
    return next(s for s in skills.SKILLS.values() if skills._stag(s) == tag)


BLOCK, SET = 2, 5
b = skills.Battle.__new__(skills.Battle)
# home 0..6 (0-5 on the court, 6 on the bench), guest player TEAM_IDS on the court
guest = skills.TEAM_IDS
b.cards = {p: None for p in [0, 1, 2, 3, 4, 5, 6, 7, guest]}
b.on_court = {0, 1, 2, 3, 4, 5, guest}
blk, st = skill_of_tag(BLOCK), skill_of_tag(SET)
b.skills = {0: [(st, 1)], 1: [(blk, 1)], 2: [], 3: [(blk, 1)], 4: [], 5: [], 6: [(blk, 1)], 7: [(st, 1)], guest: [(blk, 1)]}
ctx = skills.Ctx("touch", actor=0, formula=6)
ids = lambda ents: sorted(p for _, p in ents)

skills.T28_BENCH = True
check("block players on court and bench, not the guest's", ids(b._targets(28, 0, ctx, BLOCK)) == [1, 3, 6], ids(b._targets(28, 0, ctx, BLOCK)))
check("tag arg is respected (set skill: 0 and bench 7)", ids(b._targets(28, 0, ctx, SET)) == [0, 7], ids(b._targets(28, 0, ctx, SET)))
skills.T28_BENCH = False
check("T28_BENCH off: court only, as before", ids(b._targets(28, 0, ctx, BLOCK)) == [1, 3], ids(b._targets(28, 0, ctx, BLOCK)))
skills.T28_BENCH = True

uses = sorted({str(sid)[:4] for sid, s in skills.SKILLS.items() for e in s.get("SkillEffect") or []
               if 28 in (skills._num(e.get("V2")), skills._num(e.get("V3")))})
check("7 cards use target 28", len(uses) == 7, uses)

print(f"\n{sum(checks)}/{len(checks)} checks passed")
raise SystemExit(0 if all(checks) else 1)
