"""Morale point counter (moralecount.py): only the last reply of a rally counts, a rally is taken into the totals
when the next one (or the result) arrives, "now" is the morale at the current rally's start, awakenings count."""
import json, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent / "proto_gen"))
import moralecount as M
P = M.P


def frames(values, release=()):
    """values: [(frame, team, morale)]; release: [(frame, team)] morale skill Released."""
    out = []
    for fi in sorted({v[0] for v in values} | {r[0] for r in release}):
        f = P.FrameData(frame_index=fi)
        for _, team, v in (x for x in values if x[0] == fi):
            pc = f.property_data.changed_property.add(player_id=M.INT_MIN, team_id=team, buff_id=M.INT_MIN)
            pc.attrs.add(type=M.ATTR_MORALE, val=v, base_val=18)
        for _, team in (x for x in release if x[0] == fi):
            td = f.team_data.add(team_id=team)
            td.morale_skill.state, td.morale_skill.skill_id = P.Released, 300
        out.append(f.SerializeToString())
    return out


def reply(cls, values, release=()):
    m = getattr(P, cls)()
    m.frames.extend(frames(values, release))
    return m.SerializeToString()


path = Path(tempfile.mkdtemp()) / "morale_status.json"
c = M.MoraleCounter(path)
c.feed(M.CREATE, b"")
c.feed(M.MATCH, reply("PVPMatchDataS2C", [(8, 0, 18), (8, 1, 18), (80, 0, 24), (100, 1, 30), (200, 0, 60)]))
s = json.loads(path.read_text(encoding="utf-8"))
assert s["active"] and s["rally"] == 1
assert [t["now"] for t in s["teams"]] == [18, 18] and [t["gained"] for t in s["teams"]] == [18, 18], s
# an ultimate re-simulates the rally: this reply replaces the first one
c.feed(M.ULTIMATE, reply("PVPUltimateSkillS2C", [(8, 0, 18), (8, 1, 18), (80, 0, 120), (90, 0, 100)], [(85, 0)]))
c.feed(M.MATCH, reply("PVPMatchDataS2C", [(2, 0, 100), (2, 1, 18), (50, 1, 40)]))
s = c.status()
assert s["rally"] == 2 and s["teams"][0] == {"now": 100, "gained": 120, "awaken": 1}, s
assert s["teams"][1] == {"now": 18, "gained": 18, "awaken": 0}, s
# a rise at the start of a rally (e.g. a round-start bonus) counts as gained
c.feed(M.MATCH, reply("PVPMatchDataS2C", [(2, 0, 110), (2, 1, 46)]))
s = c.status()
assert s["teams"][0]["now"] == 110 and s["teams"][0]["gained"] == 130, s
assert s["teams"][1]["now"] == 46 and s["teams"][1]["gained"] == 46, s
c.feed(M.RESULT, b"")
assert not c.active and json.loads(path.read_text(encoding="utf-8"))["active"] is False
# wire bodies (leading status byte, gzip) and garbage never raise
import gzip
c.feed_body(M.CREATE, b"\x00")
c.feed_body(M.MATCH, gzip.compress(b"\x00" + reply("PVPMatchDataS2C", [(2, 0, 30), (2, 1, 20)])), 0x03)
assert c.status()["teams"][0]["now"] == 30
c.feed(M.MATCH, b"\xff\xff\xff")
c.feed(0x0101, b"whatever")
print("ok")
