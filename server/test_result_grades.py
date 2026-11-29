"""Result screen grades ("Power", MVP) of a server-streamed match: each player's attack + defence power of
the match, as in the last power_hit_ball_data sent (Garena: 157 of 171 captured grades); in a club boss
match their sum is the contest score."""
import random, tempfile
from pathlib import Path
import accounts
TMP = Path(tempfile.mkdtemp()); accounts.ACCOUNTS = TMP
import pvp; pvp.ACCOUNTS, pvp.STORE = TMP, TMP / "pvp.json"
import server, matches, clubs  # noqa: F401
P = matches.P
fails = []


def check(name, ok, info=""):
    print(("ok  " if ok else "FAIL"), name, info)
    if not ok:
        fails.append(name)


random.seed(4)
acc = accounts.Account(9992)
_, m = matches.build_room(P.PVPRoomArgs(pvp_type=P.FIGHT_ASSOC_BOSS, pvp_args=[0, 1000201]).SerializeToString(),
                          acc, 9992, "x")
live = m.live
live.auto_skill = True
for _ in range(6):
    live.next_rally()
res = P.PVPResultS2C.FromString(matches.build_result(m.info, True, 7, [], matches.played_of(m))).battle_result
last = [P.FrameData.FromString(b) for b in live.played[live.rally_no][0]]
tot = {p.hit_player: p.formidable_attack + p.formidable_defend for f in last for p in f.power_hit_ball_data}
inst = {p.info.inst_id: i for i, p in enumerate(m.info.home.formation.players)}
grades = {inst[g.inst_id]: g.grade for g in res.player_grade.home.grades}
check("grades = attack + defence power of the match", all(abs(grades[i] - tot.get(i, 0)) <= max(1, tot.get(i, 0) * 1e-6) for i in grades),  # grade is a float32
      str(sorted(grades.items())[:4]))
best = max(grades, key=grades.get)
check("MVP = best grade", inst[res.player_grade.home.max_grade_inst_id] == best)
check("club boss score = sum of the grades", clubs.boss_score(m) == sum(tot.get(i, 0) for i in range(13)),
      f"{clubs.boss_score(m)} {sum(grades.values())}")
print("FAILED:" if fails else "all passed", fails or "")
raise SystemExit(1 if fails else 0)
