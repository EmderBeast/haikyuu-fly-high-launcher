"""Potential set skills (specialtysuitconf SkillB) in skill_extras like Garena's: for every captured card the
set skills we derive from its equipped potentials are exactly the ones Garena listed."""
import calibrate, matches, power, skills

suit_sk = {x for r in power.SUITS.values() for x in skills._flat(r.get("SkillB"))}
ok = bad = 0
for path in sorted(calibrate.DECODED.glob("*match_msgs.json")):
    for info, _ in calibrate.matches_in(path):
        for p in list(info.home.formation.players):
            if not p.info.conf_id:
                continue
            mine = [e.skill_id for e in matches.suit_skills(p.specialtys_entity)]
            garena = [e.skill_id for e in p.skill_extras if e.skill_id in suit_sk]
            ok += mine == garena
            bad += mine != garena
print(f"{ok} cards equal, {bad} differ")
raise SystemExit(1 if bad or not ok else 0)
