"""Offline test of the Team Morale counter (skills.Battle.gain_morale, team property 137 AddMorale): skills with
TeamGetMoraleBuff / AddBuffBySelfTeamProperty / GetOwnTeamProperty 137 run when the team gains Morale.
Discord report 18.12.2026: Bokuto (School Festival) showed "Power Attack stat Up ... by 0 points" on the private server.
Skill text 5505 S1: "for every 10 points of Morale your side gains, Power Attack increases by 25/35/50 points, up to 20000".
Read from the skill tables and texts (no capture shows the stacks).
  python test_morale_gain.py
"""
import copy

import engine
import livematch as L
import matches
import skills

P = matches.P
checks = []
COUNTER, POWER3 = 55051111, 55051114  # [morale counter] and S1 Lv 3 Power Attack (55051112 + level - 1)


def check(name, ok, detail=""):
    checks.append(ok)
    print(("ok   " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def info_with_bokuto():
    c = matches._captured('0x0302', P.PVPCreateS2C)
    info = copy.deepcopy(c.info)
    p = info.home.formation.players[0]
    p.info.conf_id = 5505
    del p.info.skills[:]
    p.info.skills.extend([5505103, 5505203, 5505303, 5505405])
    p.info.skill_resonance_unlock_level = 0
    del p.skill_extras[:]
    return info


def main():
    if not skills.AVAILABLE or COUNTER not in skills.SKILLS:
        print("skill tables without 5505: nothing to test")
        return
    info = info_with_bokuto()
    b = skills.Battle(info, engine.stats_for(info))
    me = ("p", 0)
    b.on_court = {0}
    b.gain_morale(0, 25)
    check("25 Morale: 2 counter stacks", b.stacks(me, COUNTER) == 2, b.stacks(me, COUNTER))
    check("morale_gained counts", b.morale_gained == [25.0, 0.0], b.morale_gained)
    b.gain_morale(0, 5)
    check("the rest is kept: 30 Morale = 3 stacks", b.stacks(me, COUNTER) == 3, b.stacks(me, COUNTER))
    pw = b.buffs.get(me, {}).get(POWER3)
    val = b._buff_value(pw, 0) if pw else 0
    check("Power Attack +50 points per stack (Lv 3)", pw is not None and val == 3 * 500000, val)
    b.gain_morale(1, 40)
    check("the other team's Morale does not count", b.stacks(me, COUNTER) == 3)
    b.gain_morale(0, -20)
    check("a loss is no gain", b.morale_gained[0] == 30.0 and b.stacks(me, COUNTER) == 3)
    b.morale[0] = skills.MORALE_MAX
    b.gain_morale(0, 10)
    check("full bar: the gain still counts", b.morale_gained[0] == 40.0 and b.stacks(me, COUNTER) == 4)
    check("GetOwnTeamProperty 137 = gained x10000",
          b._value("GetOwnTeamProperty", 137, 0, skills.Ctx("touch")) == 400000)
    snap = b.snapshot()
    b.gain_morale(0, 100)
    b.restore(snap)
    check("snapshot / restore keep the counter", b.morale_gained == [40.0, 40.0], b.morale_gained)

    off = skills.Battle(info, engine.stats_for(info))
    off.on_court = set()
    off.gain_morale(0, 50)
    check("not on the court: no stacks (ComeOnPlayer)", off.stacks(("p", 0), COUNTER) == 0)

    old = skills.MORALE_GAIN_EVENT
    skills.MORALE_GAIN_EVENT = False
    try:
        x = skills.Battle(info, engine.stats_for(info))
        x.on_court = {0}
        x.gain_morale(0, 50)
        check("switch off: old behaviour (no stacks)", x.stacks(("p", 0), COUNTER) == 0)
    finally:
        skills.MORALE_GAIN_EVENT = old

    m = L.LiveMatch(info_with_bokuto(), 0.5)
    for _ in range(3):
        if m.over:
            break
        m.next_rally()
    check("a played match gives the stacks", m.battle.stacks(("p", 0), COUNTER) > 0,
          f"{m.battle.stacks(('p', 0), COUNTER)} stacks, {m.battle.morale_gained} gained")
    f = P.FrameData()
    m._properties(f)
    team = [pc for pc in f.property_data.changed_property if pc.team_id == 0]
    v137 = [a.val for a in team[0].attrs if a.type == 137] if team else []
    check("team property 137 goes to the client", v137 and abs(v137[0] - m.battle.morale_gained[0]) < 1e-6, v137)

    # RemoveDeBuffRandom (5505 R4 / 5502): V1 stacks off random debuffs of the target V2
    rows = [r for r in skills.SKILLS.values() if any(e.get("Key") == "RemoveDeBuffRandom"
                                                      and skills._num(e.get("V2")) == 1 for e in r.get("SkillEffect") or [])]
    debuff = next(i for i, r in sorted(skills.BUFFS.items())
                  if skills._num(r.get("BuffType2")) == 1 and skills._num(r.get("OverlayType")) == 1
                  and skills._num(r.get("OverlayLimit"), 0) >= 3 and skills._num(r.get("MountType"), 1) == 1)
    if rows:
        y = skills.Battle(info, engine.stats_for(info))
        y.add_buff(("p", 0), debuff, 3, 13)
        before = y.stacks(("p", 0), debuff)
        y._effects(rows[0], 0, 1, skills.Ctx("start"))
        n = skills._num(next(e for e in rows[0]["SkillEffect"] if e.get("Key") == "RemoveDeBuffRandom")["V1"])
        check(f"RemoveDeBuffRandom {rows[0]['ID']}: {n} stack(s) of the debuff off",
              y.stacks(("p", 0), debuff) == before - n, f"{before} -> {y.stacks(('p', 0), debuff)}")
    print(f"{sum(checks)} of {len(checks)} checks ok")
    raise SystemExit(0 if all(checks) else 1)


if __name__ == "__main__":
    main()
