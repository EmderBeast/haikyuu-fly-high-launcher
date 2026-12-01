"""Ultimate windows of the user's team like Garena's (club boss room as the example):
- every player on court is in the attack window, the setter too, and the ultimates that cannot be used
  come with their reason (failed_skill_infos, plus the morale skill 300);
- in auto play the windows are still sent (the client shows them and picks itself) and the client's pick
  is played;
- the user may send the setter to attack: someone else sets and the setter spikes with his ultimate."""
import random, tempfile
from pathlib import Path
import accounts
TMP = Path(tempfile.mkdtemp()); accounts.ACCOUNTS = TMP
import pvp; pvp.ACCOUNTS, pvp.STORE = TMP, TMP / "pvp.json"
import server, matches, engine  # noqa: F401  (server wires the modules up)
P = matches.P
fails = []


def check(name, ok, info=""):
    print(("ok  " if ok else "FAIL"), name, info)
    if not ok:
        fails.append(name)


def room(seed):
    random.seed(seed)
    acc = accounts.Account(9991)
    _, m = matches.build_room(P.PVPRoomArgs(pvp_type=P.FIGHT_ASSOC_BOSS, pvp_args=[0, 1000201]).SerializeToString(),
                              acc, 9991, "x")
    return m.live


def windows(frames):
    out = []
    act = None
    for f in frames:
        if f.HasField("round_data") and f.round_data.action_data.ByteSize():
            act = f.round_data.action_data
        if f.skill_data.ultimate_skills:
            out.append((f, act))
    return out


def hits(frames):
    return [f.round_data.hit_data for f in frames if f.HasField("round_data") and f.round_data.HasField("hit_data")]


def frames_of(raw):
    return [P.FrameData.FromString(b) for b in raw]


# 1. manual play: windows with the setter and failed reasons
live = room(1)
attack = setter_in = with_failed = morale = 0
for _ in range(6):
    frs = frames_of(live.next_rally())
    for f, act in windows(frs):
        offered = {u.player_id for u in f.skill_data.ultimate_skills}
        with_failed += bool(f.skill_data.failed_skill_infos)
        morale += any(x.skill_id == 300 for x in f.skill_data.failed_skill_infos)
        if act is not None and act.formula_type == 4 and act.hit_player < 13:
            attack += 1
            setter_in += act.hit_player in offered
check("attack windows are sent", attack > 0, f"{attack}")
check("the setter is offered in the attack window", setter_in == attack, f"{setter_in}/{attack}")
check("windows list the ultimates that cannot be used", with_failed > 0, f"{with_failed}")
check("morale skill listed while not ready", morale > 0, f"{morale}")
reasons = {x.failed_condition for f, _ in windows(frs) for x in f.skill_data.failed_skill_infos}
check("reasons are Garena's names", reasons <= {"CD", "RemainEnergy", "SelfProfile", "BlockTrigger", "CatchTrigger",
                                                 "PlayerPosition", "RecentTouchBallMan", "SelfIsLastTouchBallMan",
                                                 "Morale", "OwnNotInMoraleActive", "ExceptCatchS", "NoSlienced",
                                                 "OwnFRWithStep", "OtherFRWithStep", "ComeOnPlayer", "DrivingCast"},
      str(sorted(reasons)))

# 2. auto play: windows still go to the client, and its pick is played
live = room(2)
live.auto_skill = True
shown = played = 0
for _ in range(8):
    frs = frames_of(live.next_rally())
    w = [(f, a) for f, a in windows(frs) if a is not None and a.formula_type == 4 and a.hit_player < 13]
    shown += len(w)
    if not w:
        continue
    f, act = w[0]
    char = [(u.player_id, u.skill_id) for u in f.skill_data.ultimate_skills if u.skill_id >= 100000]
    if not char:
        continue
    pid, sid = char[-1]
    body = P.PVPUltimateSkillC2S()
    v = body.values.add(); v.player_id, v.skill_id = pid, sid
    body.base.frame_index = f.frame_index + 10  # a tap while the window waits (live test: window 127, tap 137)
    frs2 = frames_of(live.apply_input(0x030A, body.SerializeToString()))
    after = [h for h in hits(frs2) if h.formula_type == 5 and h.hit_player < 13]
    played += bool(after) and after[0].hit_player == pid and after[0].skill_id == sid
check("auto play still sends the user's windows", shown > 0, f"{shown}")
check("the client's pick in auto play is played (tap 10 frames late)", played > 0, f"{played}")

# 3. the setter sent to attack
ok = tried = stand_in = stand_tried = 0
for seed in range(3, 12):
    live = room(seed)
    for _ in range(4):
        frs = frames_of(live.next_rally())
        w = [(f, a) for f, a in windows(frs) if a is not None and a.formula_type == 4 and a.hit_player < 13]
        if not w:
            continue
        f, act = w[0]
        mine = [(u.player_id, u.skill_id) for u in f.skill_data.ultimate_skills if u.player_id == act.hit_player]
        if not mine:
            continue
        tried += 1
        body = P.PVPUltimateSkillC2S()
        v = body.values.add(); v.player_id, v.skill_id = mine[0]
        body.base.frame_index = f.frame_index
        frs2 = frames_of(live.apply_input(0x030A, body.SerializeToString()))
        hs = [h for h in hits(frs2) if h.hit_player < 13]
        sets = [h for h in hs if h.formula_type == 4]
        spikes = [h for h in hs if h.formula_type == 5]
        if spikes and spikes[0].hit_player == act.hit_player and sets and sets[0].hit_player != act.hit_player:
            ok += 1
            # the stand-in is the best setter on court but the one who touched the ball before
            before = [h for h in hits(frs2) if h.hit_player < 13]
            i = before.index(sets[0])
            court = {p.player_id for f in frs2 for p in f.player_data if p.player_id < 13 and not p.clear_curve}
            pool = [p for p in court if p not in (act.hit_player, before[i - 1].hit_player if i else -1)]
            if pool:
                best = max(pool, key=lambda p: live.stats.get(p, {}).get(engine.ATTR[engine.SET], 0))
                stand_in += live.stats[sets[0].hit_player].get(engine.ATTR[engine.SET], 0) == \
                    live.stats[best].get(engine.ATTR[engine.SET], 0)
                stand_tried += 1
        break
check("the setter can be sent to attack", tried > 0 and ok == tried, f"{ok}/{tried}")
check("someone sets for him: the best setter left (Garena cc3011: the libero)",
      stand_tried > 0 and stand_in == stand_tried, f"{stand_in}/{stand_tried}")

# 4. the user's blocker and digger (Garena cc0112: a defence pick comes as a pair, e.g. (3, 10501) +
#    (6, 25134111); the chosen player blocks with 10501, the chosen one digs; unchosen touches keep 10500 / 10600)
blk_ok = blk_tried = 0
for seed in range(20, 40):
    live = room(seed)
    for _ in range(4):
        frs = frames_of(live.next_rally())
        w = [(f, a) for f, a in windows(frs) if a is not None and a.formula_type == 4 and a.hit_player >= 13]
        if not w:
            continue
        f, act = w[0]
        offered = [(u.player_id, u.skill_id) for u in f.skill_data.ultimate_skills]
        blocks = [o for o in offered if o[1] == 10501]
        if not blocks:
            continue
        pid, sid = blocks[-1]
        body = P.PVPUltimateSkillC2S()
        v = body.values.add(); v.player_id, v.skill_id = pid, sid
        body.base.frame_index = f.frame_index
        frs2 = frames_of(live.apply_input(0x030A, body.SerializeToString()))
        after = [h for h in hits(frs2) if h.formula_type == 6 and h.hit_player < 13]
        blk_tried += 1
        blk_ok += bool(after) and after[0].hit_player == pid and after[0].skill_id == 10501
        break
check("the user's blocker blocks, with 10501 (Garena cc0112)", blk_tried > 0 and blk_ok == blk_tried,
      f"{blk_ok}/{blk_tried}")

print("FAILED:" if fails else "all passed", fails or "")
raise SystemExit(1 if fails else 0)
