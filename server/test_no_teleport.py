"""Players never teleport: every run and animation starts where the client shows the player, also after a
user input (ultimate, morale skill) replays the rally - the client keeps what it showed up to the input
and goes on with the new frames from there (Emder 14.12.2026: players jumped into blocks and skills)."""
import collections
import random

import check_jumps as C
import livematch as L
import matches

P = matches.P


def frames(lst):
    return [P.FrameData.FromString(x) for x in lst]


def run(seed: int, rallies: int = 20):
    random.seed(seed)
    c = matches._captured('0x0302', P.PVPCreateS2C)
    c.info.bo_score = 60
    m = L.LiveMatch(c.info, 0.5)
    n = collections.Counter()
    jumps = collections.Counter()
    ex = []
    for k in range(rallies):
        of = frames(m.next_rally())
        C.scan(of, {}, jumps, ex, k)
        n['rallies'] += 1
        for idx, wf in list(m.windows):
            opts = [(u.player_id, u.skill_id) for f in of if f.frame_index == wf for u in f.skill_data.ultimate_skills]
            if not opts:
                continue
            msg = P.PVPUltimateSkillC2S()
            msg.base.frame_index = wf + random.choice([-1, 0, 1, 3])
            v = msg.values.add()
            v.player_id, v.skill_id = random.choice(opts)
            nf = frames(m.apply_input(0x030A, msg.SerializeToString()))
            shown = [f for f in of if f.frame_index <= m.cut] + [f for f in nf if f.frame_index > m.cut]
            C.scan(shown, {}, jumps, ex, k)
            n['ultimates'] += 1
            of = nf
        hits = [f.frame_index for f in of if f.round_data.HasField('hit_data')]
        if len(hits) >= 3:
            hi = random.randint(1, len(hits) - 2)
            msg = P.PVPMoraleSkillC2S(hit_index=hi)
            msg.base.frame_index = max(hits[hi] - 4, m.cut)
            nf = frames(m.apply_input(0x030B, msg.SerializeToString()))
            shown = [f for f in of if f.frame_index <= m.cut] + [f for f in nf if f.frame_index > m.cut]
            C.scan(shown, {}, jumps, ex, k)
            n['morale'] += 1
        if m.over:
            break
    return n, jumps, ex


if __name__ == "__main__":
    total = collections.Counter()
    bad = collections.Counter()
    for seed in (1, 2):
        n, j, ex = run(seed)
        total.update(n)
        bad.update(j)
        for e in ex[:5]:
            print("   jump", e)
    print(dict(total), "jumps:", dict(bad) or "none")
    assert not bad, "players teleport"
    print("ok   no player teleports (runs and animations start where he is, also after inputs)")
