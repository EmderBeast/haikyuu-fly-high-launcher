"""Coach position skills reach every player of the position, also when other players of the team have
skill_extras (memory, potential sets): before, one card with extras left all the others without them."""
import calibrate, matches, skills

P = matches.P
info, _ = calibrate.matches_in(calibrate.DECODED / "garena2_match_msgs.json")[0]
room = P.PVPRoomInfo(); room.CopyFrom(info)
coach = room.home.formation.coach_card
jobs = {jb.job: skills._flat(skills.COACHBUFF.get(jb.buff_id, {}).get("CoachBuffId")) for jb in coach.job_buffs}
target = None
for i, p in enumerate(room.home.formation.players):
    job = skills._num((skills.PLAYERS.get(p.info.conf_id) or {}).get("Job"))
    if p.info.conf_id and jobs.get(job):
        target, want = i, [s for s in jobs[job] if s in skills.SKILLS]
        del p.skill_extras[:]  # as a card of ours without memory or set
        break
assert target is not None and want, "no player of a coached position in the captured room"
assert any(p.skill_extras for p in room.home.formation.players), "the rest of the team keeps its extras"
b = skills.Battle(room, {})
have = {sk["ID"] for sk, _ in b.skills[target]}
ok = all(s in have for s in want)
print(("ok  " if ok else "FAIL"), "coach skills", want, "for player", target)
raise SystemExit(0 if ok else 1)
