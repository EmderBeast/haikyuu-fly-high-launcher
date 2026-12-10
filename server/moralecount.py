"""
Morale point counter for the launcher: follows the rally replies of a match and writes each team's Team Morale
to accounts/morale_status.json (the launcher shows it next to the run light).

Source: the team block of every rally frame's property_data (player_id INT_MIN, team_id 0/1, attr 7 = ATTR_MORALE,
0..120), and TeamData.morale_skill state Released = the team entered [Team Morale Awakening] (as matches.py counts
morale_num). Captures (hfa_peak2111, garena_relay 06.12.2026): a 0x0303 reply holds the whole rally; hand serve /
ultimate / morale inputs (0x0307/0x030A/0x030B) re-simulate it, so only the last reply of a rally counts. A rally is
taken into the totals when the next rally (0x0303) or the result (0x0304) arrives; its first frame already carries
the morale at rally start, so the counter never shows values the client has not played yet.

  now     = Team Morale at the start of the current rally (after the last one: at match end)
  gained  = all morale the team gained this match (every rise, the start value included; drops not subtracted)
  awaken  = how often the team entered Team Morale Awakening
Team 0 = own team (host), team 1 = opponent.

Used by server.py (private server, everything it sends) and garena_relay.py (Garena through the relay).
"""
import gzip
import json
import logging
import time
from pathlib import Path

try:
    import haikyuu_pb2 as P
except ImportError:  # run from the project folder
    from proto_gen import haikyuu_pb2 as P

log = logging.getLogger("moralecount")

STATUS_FILE = Path(__file__).parent / "accounts" / "morale_status.json"
INT_MIN = -2147483648
ATTR_MORALE = 7
MORALE_MAX = 120
CREATE, MATCH, RESULT, SERVE, ULTIMATE, MORALE = 0x0302, 0x0303, 0x0304, 0x0307, 0x030A, 0x030B
REPLIES = {MATCH: "PVPMatchDataS2C", SERVE: "PVPHandleServeS2C", ULTIMATE: "PVPUltimateSkillS2C",
           MORALE: "PVPMoraleSkillS2C"}
WATCHED = set(REPLIES) | {CREATE, RESULT}


def rally_track(frames):
    """[(team, morale)] in frame order and the set of teams that released their morale skill in these frames."""
    seq, released = [], set()
    for raw in frames:
        f = P.FrameData.FromString(raw) if isinstance(raw, (bytes, bytearray)) else raw
        for pc in f.property_data.changed_property:
            if pc.player_id == INT_MIN and pc.team_id in (0, 1):
                for a in pc.attrs:
                    if a.type == ATTR_MORALE:
                        seq.append((pc.team_id, float(a.val)))
        for t in f.team_data:
            if t.team_id in (0, 1) and t.morale_skill.state == P.Released and t.morale_skill.skill_id:
                released.add(t.team_id)
    return seq, released


class MoraleCounter:
    def __init__(self, path: Path | None = None):
        self.path = path or STATUS_FILE
        self.reset(active=False)

    def reset(self, active=True):
        self.active = active
        self.rally = 0
        self.last = [0.0, 0.0]      # morale after the committed rallies
        self.gained = [0.0, 0.0]
        self.awaken = [0, 0]
        self.pending = None        # (seq, released) of the rally being played (last reply wins)

    # ------------------------------------------------------------------ feeding
    def feed(self, mid: int, payload: bytes, write=True):
        """payload: the protobuf body of a server->client message (no leading status byte, not gzipped)."""
        if mid not in WATCHED:
            return
        try:
            if mid == CREATE:
                self.reset(active=True)
            elif mid == RESULT:
                if self.active:
                    self._commit()
                    self.active = False
                else:
                    return
            else:
                msg = getattr(P, REPLIES[mid]).FromString(payload)
                if not msg.frames:
                    return
                if mid == MATCH:
                    self._commit()
                    self.rally += 1
                    self.active = True
                elif self.pending is None:
                    return  # an input reply without a rally (should not happen)
                self.pending = rally_track(msg.frames)
        except Exception as e:  # never break the match traffic for the counter
            log.debug(f"moralecount 0x{mid:04X}: {e!r}")
            return
        if write:
            self.write()

    def feed_body(self, mid: int, body: bytes, flags: int = 0, write=True):
        """body as on the wire after decryption: leading status byte, maybe gzipped (flags & 0x02)."""
        if mid not in WATCHED or not body:
            return
        try:
            if body[:2] == b"\x1f\x8b":  # gzip (flags & 0x02 on the wire)
                body = gzip.decompress(body)
        except OSError:
            return
        self.feed(mid, body[1:], write)

    def _commit(self):
        if self.pending is None:
            return
        seq, released = self.pending
        self.pending = None
        for team, v in seq:
            self._rise(team, v)
        for team in released:
            self.awaken[team] += 1

    def _rise(self, team, v):
        if v > self.last[team]:
            self.gained[team] += v - self.last[team]
        self.last[team] = v

    # ------------------------------------------------------------------ view
    def now(self):
        """Morale at the start of the current rally (first value of each team in its frames)."""
        cur = list(self.last)
        if self.pending:
            seen = set()
            for team, v in self.pending[0]:
                if team not in seen:
                    cur[team] = v
                    seen.add(team)
        return cur

    def gained_now(self):
        """gained incl. a rise up to the current rally's start (e.g. morale given at the start of a round)."""
        g = list(self.gained)
        for team, v in enumerate(self.now()):
            if v > self.last[team]:
                g[team] += v - self.last[team]
        return g

    def status(self):
        now, gained = self.now(), self.gained_now()
        return {"active": self.active, "rally": self.rally, "max": MORALE_MAX, "ts": round(time.time(), 1),
                "teams": [{"now": round(now[t]), "gained": round(gained[t]), "awaken": self.awaken[t]}
                          for t in (0, 1)]}

    def write(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.status()), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.debug(f"moralecount write: {e!r}")
