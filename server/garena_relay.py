"""Smart TCP relay for CC-KI on Garena.

Sits between the game client and Garena's server (iptables DNAT keeps the redirect active,
the launcher runs this instead of server.py). All packets are forwarded transparently except
during a Club Contest match with CC-KI enabled.

Timer stall at 05:00 (order_bias): the client only latches its countdown start (roundStartTime)
when it receives a rally reply whose input counter `order` is 0, and then GetMatchRemainTime
counts down from the stage time; if roundStartTime is never set, GetMatchRemainTime keeps
returning the full stage time, so the countdown stays at 05:00 (client IL:
MatchFeature.MatchLoadingEventSystem::RecordRoundStartTime, Utils/Match::GetMatchRemainTime,
decoded/analysis/client_logic.md). So in a CC match the relay adds +order_bias to the `order`
of every rally reply going to the client (0x0303/0x0307/0x030A/0x030B/0x0309), so the client
never sees order 0 and the countdown never starts. The relay subtracts the bias again from the
client's own inputs (adjust_order) before forwarding them to Garena, so Garena keeps its own
unshifted order sequence and accepts everything (no "Matchdaten-Fehler"). The relay sends no
inputs of its own. With the countdown frozen the client never sends 0x0304 TIME_END; after 2
minutes of client silence (TIME_GRACE) the TimeKeeper sends it so the result still counts.

The Garena server IP is the original destination of the game's socket in the emulator (RELAY_ADB, RELAY_SERIAL:
read over adb from /proc/net/tcp, each instance has its own server), else accounts/garena_host_<RELAY_PROXY_PORT>.json (this instance's proxy port), else
from accounts/garena_host.json (last login of any instance), written by the proxy (patch/mitm_redirect.py) from the
AuthUseRoleS2C response.

Usage: python garena_relay.py [--listen PORT]
       (normally started by the launcher as --run-garena-relay)
"""
import asyncio
import base64
import gzip
import json
import logging
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent / "proto_gen"))

try:
    import haikyuu_pb2 as P
except ImportError:
    import subprocess
    subprocess.run([sys.executable, str(Path(__file__).parent / "build_proto.py")], check=True)
    import haikyuu_pb2 as P

import ccai
import moralecount  # morale point counter for the launcher (accounts/morale_status.json)

logging.basicConfig(level=logging.DEBUG if os.environ.get("RELAY_DEBUG") else logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    handlers=[logging.StreamHandler(),
                              logging.FileHandler(Path(__file__).parent / "server.log", encoding="utf-8")])
log = logging.getLogger("garena-relay")

HEADER = 8
FLAG_ENCRYPT = 0x01
FLAG_COMPRESS = 0x02
LCG_A, LCG_B, LCG_MOD = 214003, 2531012, 2**32

MSG_CREATE = 0x0302
MSG_MATCH = 0x0303
MSG_RESULT = 0x0304
MSG_ULTIMATE = 0x030A
MSG_MORALE = 0x030B
MSG_SETTING = 0x030C
MSG_FORMATION = 0x0309
MSG_SERVE = 0x0307
MSG_CLOSE = 0x0305
FRAME_REPLIES = {
    MSG_MATCH: P.PVPMatchDataS2C,
    MSG_SERVE: P.PVPHandleServeS2C,
    MSG_ULTIMATE: P.PVPUltimateSkillS2C,
    MSG_MORALE: P.PVPMoraleSkillS2C,
}

# pvp_type of the rooms the relay freezes: 5-min countdown (time_end=300), match ends with a
# PVP_RESULT_TIME_END result carrying home_serve_ball_num/home_great_skill_num/home_hand_great_skill_num.
# Club Contest (FIGHT_ASSOC_BOSS) and Speciality Trial (FIGHT_SPECIFIC_TRIAL) are identical here
# (capture 2026-12-07: both time_end=300, both end with type=2 TIME_END and the same temp_args shape),
# so the order_bias stall + TimeKeeper transfer 1:1 between them.
TIMED_TYPES = (P.FIGHT_ASSOC_BOSS, P.FIGHT_SPECIFIC_TRIAL)

CAPTURE_DIR = Path(__file__).parent.parent / "captures" / (
    "private_relay" if os.environ.get("RELAY_TARGET") else "garena_relay")  # relay in front of our own server
CAPTURE_SKIP = {0x0301, 0x1B07, 0x1002}  # heartbeat and chat/broadcasts (other players' names)


def capture(direction, mid, flags, body):
    """Local record of one decrypted packet (jsonl per day) for offline analysis; never leaves the PC."""
    if mid in CAPTURE_SKIP:
        return
    try:
        CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
        rec = {"t": round(time.time(), 3), "d": direction, "mid": mid, "flags": flags,
               "body": base64.b64encode(body).decode()}
        with open(CAPTURE_DIR / time.strftime("%Y-%m-%d.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError as e:
        log.error(f"  capture: {e}")


PORT = int(os.environ.get("HFH_PORT", "10104"))
HOST_FILE = Path(__file__).parent / "accounts" / "garena_host.json"

SPIKE_GENERICS = {10201, 10301, 10401}
BLOCK_GENERICS = {10501, 10601}


def lcg_next(seed):
    n = (seed * LCG_A + LCG_B) % LCG_MOD
    return n, struct.pack("<I", n)


def encrypt_data(data, sb):
    out = bytearray(len(data))
    prev = 0
    for i in range(len(data)):
        x = data[i] ^ sb[i % 4]
        out[i] = (x + prev) & 0xFF
        prev = out[i]
    return bytes(out)


def decrypt_data(data, sb):
    out = bytearray(len(data))
    prev = 0
    for i in range(len(data)):
        t = (data[i] - prev) & 0xFF
        out[i] = sb[i % 4] ^ t
        prev = data[i]
    return bytes(out)


def bcc(data):
    v = 0
    for b in data:
        v ^= b
    return v


class Conn:
    """One endpoint of the relay (client or Garena)."""

    def __init__(self, reader, writer, name):
        self.reader = reader
        self.writer = writer
        self.name = name
        self.tx_seed = 0
        self.rx_seed = 0

    async def read_exact(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = await self.reader.read(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    async def read_seed(self):
        hdr = await self.read_exact(HEADER)
        if hdr is None:
            return False
        blen = struct.unpack("<I", hdr[:4])[0]
        body = await self.read_exact(blen)
        if body is None:
            return False
        self.tx_seed = struct.unpack(">I", body[1:5])[0]  # first field: client->server
        self.rx_seed = struct.unpack(">I", body[5:9])[0]
        log.info(f"  {self.name} seed rx=0x{self.rx_seed:08X} tx=0x{self.tx_seed:08X}")
        return True

    async def send_seed(self, enc, dec):
        self.rx_seed = enc
        self.tx_seed = dec
        body = b"\x00" + struct.pack(">I", enc) + struct.pack(">I", dec)
        hdr = struct.pack("<I", len(body)) + b"\x00\x00\x00\x00"
        self.writer.write(hdr + body)
        await self.writer.drain()

    async def read_packet(self):
        hdr = await self.read_exact(HEADER)
        if hdr is None:
            return None
        blen = struct.unpack("<I", hdr[:4])[0]
        raw = await self.read_exact(blen)
        if raw is None:
            return None
        mid = (hdr[4] << 8) | hdr[5]
        flags = hdr[6]
        body = raw
        if flags & FLAG_ENCRYPT:
            self.rx_seed, sb = lcg_next(self.rx_seed)
            body = decrypt_data(body, sb)
        self.last_plain = body
        if flags & FLAG_COMPRESS:
            body = gzip.decompress(body)
        return mid, flags, body

    async def send(self, mid, body, flags=FLAG_ENCRYPT, compress=False):
        if compress:
            body = gzip.compress(body)
            flags |= FLAG_COMPRESS
        bc = bcc(body)
        if flags & FLAG_ENCRYPT:
            self.tx_seed, sb = lcg_next(self.tx_seed)
            body = encrypt_data(body, sb)
        hdr = struct.pack("<I", len(body)) + bytes([(mid >> 8) & 0xFF, mid & 0xFF, flags, bc])
        self.writer.write(hdr + body)
        await self.writer.drain()

    async def forward(self, mid, flags, body, plain=None):
        if plain is not None:
            body = plain
        elif flags & FLAG_COMPRESS:
            body = gzip.compress(body)
        bc = bcc(body)
        raw = body
        if flags & FLAG_ENCRYPT:
            self.tx_seed, sb = lcg_next(self.tx_seed)
            raw = encrypt_data(body, sb)
        hdr = struct.pack("<I", len(raw)) + bytes([(mid >> 8) & 0xFF, mid & 0xFF, flags, bc])
        self.writer.write(hdr + raw)
        await self.writer.drain()

    def close(self):
        try:
            self.writer.close()
        except Exception:
            pass


TIMER_SWITCH = "cc_timer.json"  # {"stop": true}: launcher "Timer: steht"


def timer_stopped() -> bool:
    try:
        return json.loads((HOST_FILE.parent / TIMER_SWITCH).read_text(encoding="utf-8")).get("stop") is True
    except (OSError, ValueError, AttributeError):
        return False


END_SWITCH = "cc_end.json"      # {"end": true}: launcher asks the relay to finish the current timed match now
STATUS_FILE = "cc_status.json"  # relay -> launcher: is a timed CC match live (for the "Run beenden" button / close popup)


def end_requested() -> bool:
    try:
        return json.loads((HOST_FILE.parent / END_SWITCH).read_text(encoding="utf-8")).get("end") is True
    except (OSError, ValueError, AttributeError):
        return False


def clear_end_request():
    try:
        (HOST_FILE.parent / END_SWITCH).write_text(json.dumps({"end": False}), encoding="utf-8")
    except OSError:
        pass


def write_status(active, session, actions):
    """Let the launcher see whether a timed CC match is live (for the button and the close popup)."""
    try:
        (HOST_FILE.parent / STATUS_FILE).write_text(
            json.dumps({"active": bool(active), "session": session, "actions": actions,
                        "ts": round(time.time(), 1)}), encoding="utf-8")
    except OSError:
        pass


def _hex_ip(h):
    """IPv4 from a /proc/net/tcp(6) address (little-endian hex; IPv6 entries as v4-mapped)."""
    b = bytes.fromhex(h[-8:])
    return ".".join(str(x) for x in reversed(b))


def _public(ip):
    a, b = (int(x) for x in ip.split(".")[:2])
    return not (a in (0, 10, 127) or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168))


def emulator_target():
    """The Garena server the game in this relay's instance actually wanted (RELAY_ADB + RELAY_SERIAL).

    The iptables DNAT in the emulator only changes the packets: the game's own socket in /proc/net/tcp keeps the
    original destination. Each instance gets its own Garena server, and the proxy cannot read the IP any more
    (HTTPS is passed through), so this is the per-instance source. None if adb is not set or nothing is found."""
    adb, serial = os.environ.get("RELAY_ADB"), os.environ.get("RELAY_SERIAL")
    if not adb or not serial:
        return None
    try:
        out = subprocess.run([adb, "-s", serial, "shell", "cat /proc/net/tcp6 /proc/net/tcp"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        f = line.split()
        if len(f) < 4 or f[3] not in ("01", "02") or ":" not in f[2]:  # established / connecting
            continue
        addr, port = f[2].rsplit(":", 1)
        try:
            ip = _hex_ip(addr)
            if int(port, 16) == PORT and _public(ip):
                return ip, PORT
        except ValueError:
            continue
    return None


def garena_host():
    """Target of the relay: RELAY_TARGET=ip:port (e.g. the private server 127.0.0.1:10104) or Garena."""
    target = os.environ.get("RELAY_TARGET")
    if target:
        ip, _, port = target.rpartition(":")
        return ip, int(port)
    found = emulator_target()
    if found:
        return found
    # RELAY_PROXY_PORT: proxy port of this relay's instance -> its own IP file (patch/mitm_redirect.py host_file);
    # several instances each get their own Garena server, the shared garena_host.json only has the last login
    proxy = os.environ.get("RELAY_PROXY_PORT")
    files = ([HOST_FILE.with_name(f"garena_host_{proxy}.json")] if proxy else []) + [HOST_FILE]
    for path in files:
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            return d["ip"], d.get("port", PORT)
        except Exception:
            continue
    return None, None


def _is_defense(skills):
    return any(s in BLOCK_GENERICS for _, s in skills)


class MatchTracker:
    """Tracks CC match state across the relay for one client session."""

    def __init__(self):
        self.active = False
        self.conf = {}
        self.pid = {}
        self.session = 0
        self.rally = 0
        self.order = 0
        self.subs_left = 4
        self.window_handled = set()
        self.relay_sent = set()  # (game_id, round_id, frame_index) where relay sent own 0x030A
        self.relay_ult_pending = 0  # own 0x030A confirmations not yet received from Garena
        self.relay_sub_pending = 0  # own 0x0309 confirmations not yet received
        self.order_offset = 0  # how many extra inputs the relay sent; added to client's order before forwarding
        self.order_bias = 0  # added to the order the client sees (never 0 -> countdown never starts), removed again on the client's inputs
        self._stall_logged = False  # log the order shift once per match
        self.first_start_time = None  # first start_time from 0x0303; all later ones are frozen to this
        self.deferred_forge = None  # forged 0x030A response body, sent to client on next Garena frame
        self.specialty = None
        self.plan = ccai.PLAN

    def on_create(self, body):
        try:
            resp = P.PVPCreateS2C()
            resp.ParseFromString(body[1:])
            if resp.error:
                return
            info = resp.info
            if info.room_args.pvp_type not in TIMED_TYPES:
                self.active = False
                return
            # "Timer: steht" also needs the AI's choices; on our own server CC-KI stays off then, else the server
            # plays the choices itself, shows no windows and the relay has nothing to answer
            if not (ccai.enabled() or timer_stopped()):
                self.active = False
                return
            self.active = True
            self.order_bias = 1  # client never sees order 0 -> countdown frozen at 05:00
            self._stall_logged = False
            self.session = info.session
            self.rally = 0
            self.order = 0
            self.subs_left = 4
            self.window_handled.clear()
            self.relay_sent.clear()
            self.relay_ult_pending = 0
            self.relay_sub_pending = 0
            self.conf = {}
            for i, p in enumerate(info.home.formation.players):
                if p.info.conf_id:
                    self.conf[i] = p.info.conf_id
            self.pid = {c: i for i, c in self.conf.items()}
            self.specialty = ccai.opp_specialty()
            self.plan = ccai.plan_for(self.specialty)
            log.info(f"  RELAY timed match: type={info.room_args.pvp_type} session={self.session} lineup={self.conf} "
                     f"opp={self.specialty or '?'} plan={'own' if self.plan is not ccai.PLAN else 'fixed'}")
        except Exception as e:
            log.error(f"  RELAY on_create: {e!r}")
            self.active = False

    def on_frames(self, mid, body):
        """Parse a Garena reply that carries rally frames (0x0303/0x0307/0x030A/0x030B).
        Returns (window, subs): window = (frame_index, game_id, round_id, choices) or None."""
        if not self.active:
            return None, []
        try:
            msg = FRAME_REPLIES[mid]()
            msg.ParseFromString(body[1:])
            if msg.order:
                self.order = msg.order
            subs = []
            if mid == MSG_MATCH:
                self.rally += 1
                subs = self._subs()
            return self._find_window(msg), subs
        except Exception as e:
            log.error(f"  RELAY on_frames 0x{mid:04X}: {e!r}")
            return None, []

    def _find_window(self, msg):
        for raw in msg.frames:
            try:
                f = P.FrameData()
                f.ParseFromString(raw)
                if not f.skill_data or not f.skill_data.ultimate_skills:
                    continue
                skills = [(s.player_id, s.skill_id) for s in f.skill_data.ultimate_skills]
                if not skills:
                    continue
                key = (self.rally, f.frame_index)
                if key in self.window_handled:
                    continue
                self.window_handled.add(key)
                choices = self._choose(skills)
                if choices:
                    return (f.frame_index, f.game_id, f.round_id, choices)
            except Exception:
                continue
        return None

    def _choose(self, offered):
        plan = self.plan
        if _is_defense(offered):
            return self._choose_defense(offered, plan)
        return self._choose_spike(offered, plan)

    def _choose_spike(self, offered, plan):
        pids = {p for p, _ in offered}
        best = {}
        for p, s in offered:
            best[p] = max(s, best.get(p, 0))
        targets = [
            (plan["opening"], self.rally == 1),
            (plan["scorer"], self.rally == 2),
            (plan["carry"], True),
        ]
        for conf, cond in targets:
            pid = self.pid.get(conf)
            if cond and pid in pids:
                return [(pid, best[pid])]
        if best:
            p = max(best, key=lambda p: (best[p], -p))
            return [(p, best[p])]
        return []

    def _choose_defense(self, offered, plan):
        best = {}
        for p, s in offered:
            best[p] = max(s, best.get(p, 0))
        front = {p for p, s in offered if s in BLOCK_GENERICS or (s >= ccai.ULT and s not in SPIKE_GENERICS)}
        if not front:
            front = set(best.keys())
        out = []
        ready_front = [p for p in front if best.get(p, 0) >= ccai.ULT]
        plan_order = [self.pid.get(c) for c in plan["block"]]
        lead = next((p for p in plan_order if p in ready_front), None)
        if lead is None and ready_front:
            lead = ready_front[0]
        if lead is None:
            lead = next((p for p in plan_order if p in front and p in best), None)
        if lead is None and front:
            lead = next(iter(front))
        if lead is not None and lead in best:
            out.append((lead, best[lead]))
        back_ults = [(p, s) for p, s in best.items() if p not in front and s >= ccai.ULT]
        if back_ults:
            out.append(max(back_ults, key=lambda x: x[1]))
        return out

    def _subs(self):
        out = []
        for after, off_conf, on_conf in self.plan["subs"]:
            on_ = self.pid.get(on_conf)
            off_ = self.pid.get(off_conf)
            if after == self.rally - 1 and on_ is not None and off_ is not None and self.subs_left > 0:
                out.append((on_, off_))
                self.subs_left -= 1
        return out

    def on_result(self):
        self.active = False

    # C2S messages that carry an order field, mapped to how to access it
    ORDER_MSGS = {
        MSG_SERVE: ("base", P.PVPHandleServeC2S),
        MSG_MATCH: ("order", P.PVPMatchDataC2S),
        MSG_ULTIMATE: ("base", P.PVPUltimateSkillC2S),
        MSG_MORALE: ("base", P.PVPMoraleSkillC2S),
        MSG_FORMATION: ("base", P.PVPFormationChangeC2S),
    }

    # S2C rally replies that carry a top-level order field (the counter the client echoes back)
    S2C_ORDER_MSGS = {
        MSG_MATCH: P.PVPMatchDataS2C,
        MSG_SERVE: P.PVPHandleServeS2C,
        MSG_ULTIMATE: P.PVPUltimateSkillS2C,
        MSG_MORALE: P.PVPMoraleSkillS2C,
        MSG_FORMATION: P.PVPFormationChangeS2C,
    }

    def adjust_order(self, mid, body):
        """Remove order_bias from a client input's order before forwarding to Garena, so Garena sees its own
        unshifted sequence (the client sees order+bias, Garena the real order). The first PVPMatchDataC2S
        carries order=-1 (sentinel) and is left unchanged. Returns the adjusted body, or the original."""
        if not self.order_bias or not self.active:
            return body
        spec = self.ORDER_MSGS.get(mid)
        if not spec:
            return body
        style, cls = spec
        try:
            msg = cls.FromString(body[1:])
            field = msg.base if style == "base" else msg
            if field.order <= 0:  # sentinel / not set: nothing to unshift
                return body
            field.order -= self.order_bias
            return body[:1] + msg.SerializeToString()
        except Exception:
            return body

    def bias_s2c_order(self, mid, body):
        """Add order_bias to a rally reply's order before it reaches the client, so the client never sees
        order 0 and therefore never latches roundStartTime -> the countdown stays at 05:00. Returns the
        biased body (a new object) or the original body unchanged."""
        if not self.order_bias or not self.active:
            return body
        cls = self.S2C_ORDER_MSGS.get(mid)
        if cls is None:
            return body
        try:
            msg = cls.FromString(body[1:])
            orig = msg.order
            msg.order += self.order_bias
            if not self._stall_logged:
                self._stall_logged = True
                log.info(f"  RELAY timer stall: client order {orig} -> {msg.order} (countdown frozen at 05:00)")
            return body[:1] + msg.SerializeToString()
        except Exception:
            return body

    def freeze_start_time(self, mid, body):
        """Freeze start_time in 0x0303 responses to the first value so the client's countdown stays at 05:00."""
        if not self.active or mid != MSG_MATCH:
            return body
        try:
            msg = P.PVPMatchDataS2C.FromString(body[1:])
            if msg.start_time:
                if self.first_start_time is None:
                    self.first_start_time = msg.start_time
                    log.info(f"  RELAY timer freeze: first start_time={msg.start_time}")
                elif msg.start_time != self.first_start_time:
                    orig = msg.start_time
                    msg.start_time = self.first_start_time
                    body = body[:1] + msg.SerializeToString()
                    log.info(f"  RELAY timer freeze: {orig} -> {self.first_start_time} (delta {orig - self.first_start_time}s)")
            return body
        except Exception:
            return body

    def forge_client_ult(self, mid, body):
        """When the relay already sent its own 0x030A for a window, the client's 0x030A must be dropped (Garena
        would reject it with error 1144). Instead a forged minimal response is sent back to the client so it
        doesn't hang waiting. Returns the forged response body or None to forward the client's request normally."""
        if not self.active or mid != MSG_ULTIMATE or not self.relay_sent:
            return None
        try:
            req = P.PVPUltimateSkillC2S.FromString(body[1:])
        except Exception:
            return None
        key = (req.base.game_id, req.base.round_id, req.base.frame_index)
        near = [k for k in self.relay_sent if k[:2] == key[:2] and abs(k[2] - key[2]) <= 40]
        if not near:
            return None
        best = max(near, key=lambda k: k[2])
        self.relay_sent.discard(best)
        for k in [k for k in self.relay_sent if k[:2] == key[:2] and k[2] <= key[2]]:
            self.relay_sent.discard(k)
        forge = P.PVPUltimateSkillS2C(session=self.session, order=req.base.order)
        log.info(f"  RELAY forged 0x030A response for client's f{key[2]} (relay handled at f{best[2]})")
        return b"\x00" + forge.SerializeToString()


TIMED_ROOMS = {}  # session -> time_end (s) of timed rooms (club boss); kept across client reconnects
TIME_GRACE = 75  # seconds without match input before the relay sends TIME_END on its own. 75 s because in real
# frozen runs (captures 2026-12-06) in-play pauses never exceeded ~60 s while the end-of-run silence was clearly
# longer; this nearly halves the old 120 s wait without ever firing mid-rally. The "Run beenden" button ends at once.
STALL_BUDGET = 180  # hard wall-time buffer beyond time_end: if the match runs this much longer than the nominal
# duration, the relay forces TIME_END even while the client is still active (timer-stall safety net,
# Dizzy 06.12.2026: the client's countdown stopped at 05:00 and rallies ran for 900+ s)


def load_timed_rooms():
    """Timed rooms of today's capture, so a relay restart in the middle of a match still knows it."""
    path = CAPTURE_DIR / f"{time.strftime('%Y-%m-%d')}.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        try:
            rec = json.loads(line)
            if rec.get("d") == "G" and rec.get("mid") == MSG_CREATE:
                info = P.PVPCreateS2C.FromString(base64.b64decode(rec["body"])[1:]).info
                if info.time_end and info.room_args.pvp_type in TIMED_TYPES:
                    TIMED_ROOMS[info.session] = info.time_end
        except Exception:
            continue


class TimeKeeper:
    """Ends timed matches (club boss) in the client's place.

    A club contest match ends when its countdown runs out: the client then sends 0x0304 with type TIME_END
    (captures/emder0312cc: about 300 s after the first rally) and Garena answers with the result that counts for
    the club. Over the relay the client's countdown sometimes stays at 05:00 (seen on Dizzy 06.12.2026), the client
    never sends 0x0304 and the score is lost. So the relay sends the TIME_END itself if the client is late."""

    def __init__(self):
        self.session = 0
        self.first_start = 0
        self.wall_start = 0.0
        self.ended = False
        self.serves = 0
        self.ults = 0
        self.last_client = 0.0

    def on_create(self, body):
        try:
            resp = P.PVPCreateS2C.FromString(body[1:])
            info = resp.info
            if not resp.error and info.time_end and info.room_args.pvp_type in TIMED_TYPES:
                TIMED_ROOMS[info.session] = info.time_end
                self._new(info.session)
        except Exception as e:
            log.error(f"  RELAY time on_create: {e!r}")

    def _new(self, session):
        self.session, self.first_start, self.wall_start, self.ended, self.serves, self.ults = \
            session, 0, 0.0, False, 0, 0
        self.last_client = time.time()

    def on_match(self, body):
        try:
            msg = P.PVPMatchDataS2C.FromString(body[1:])
        except Exception:
            return
        if msg.session not in TIMED_ROOMS:
            return
        if msg.session != self.session:  # reconnected into a running match
            self._new(msg.session)
        if not self.first_start and msg.start_time:
            self.first_start = msg.start_time
            self.wall_start = time.time()
            log.info(f"  RELAY timed match {msg.session}: start {msg.start_time}, "
                     f"ends after {TIMED_ROOMS[msg.session]} s")

    def on_client(self, mid):
        if mid >> 8 == 3 and mid != 0x0301:  # match input (0x0301 is the heartbeat)
            self.last_client = time.time()
        if mid == MSG_SERVE:
            self.serves += 1
        elif mid == MSG_ULTIMATE:
            self.ults += 1
        elif mid in (MSG_RESULT, MSG_CLOSE):
            self.ended = True

    def due(self, now):
        if not self.first_start or self.ended:
            return False
        time_end = TIMED_ROOMS.get(self.session, 0)
        if not time_end:
            return False
        # Client went quiet for TIME_GRACE seconds (the client's countdown is stuck and rallies ended)
        if self.last_client and now - self.last_client >= TIME_GRACE:
            log.info(f"  RELAY client silent for {now - self.last_client:.0f} s, sending TIME_END")
            return True
        # Wall-clock fallback removed (user request 06.12.2026): rely only on client silence (TIME_GRACE).
        return False

    def result_request(self):
        self.ended = True
        req = P.PVPResultC2S(session=self.session, type=P.PVP_RESULT_TIME_END,
                             temp_args=P.PVPResultTempArgs(
                                 home_serve_ball_num=self.serves, home_great_skill_num=self.ults,
                                 home_hand_great_skill_num=self.ults, quick2_d_speed_n=1.0))
        return b"\x00" + req.SerializeToString()


async def relay_session(client_r, client_w):
    peer = client_w.get_extra_info("peername")
    log.info(f"[relay] client {peer}")

    ip, port = await asyncio.to_thread(garena_host)  # may ask adb (emulator_target), keep the loop free
    if ip is None:
        log.error("[relay] no Garena host (accounts/garena_host.json missing)")
        client_w.close()
        return

    try:
        g_reader, g_writer = await asyncio.wait_for(asyncio.open_connection(ip, port), 15)
    except (OSError, asyncio.TimeoutError) as e:
        log.error(f"[relay] Garena {ip}:{port} unreachable: {e}")
        client_w.close()
        return

    garena = Conn(g_reader, g_writer, "garena")
    client = Conn(client_r, client_w, "client")

    if not await garena.read_seed():
        log.error("[relay] no seed from Garena")
        client.close()
        garena.close()
        return

    enc = int.from_bytes(os.urandom(4), "big")
    dec = int.from_bytes(os.urandom(4), "big")
    await client.send_seed(enc, dec)
    log.info(f"[relay] {peer} <-> {ip}:{port}")

    tracker = MatchTracker()
    timer = TimeKeeper()
    morale = moralecount.MoraleCounter()
    done = asyncio.Event()

    async def garena_to_client():
        try:
            while not done.is_set():
                pkt = await garena.read_packet()
                if pkt is None:
                    break
                mid, flags, body = pkt
                log.debug(f"  G->C 0x{mid:04X} f={flags:02X} {len(body)}B {body[:32].hex()}")
                capture("G", mid, flags, body)
                plain = garena.last_plain
                if body:
                    morale.feed(mid, body[1:])
                if mid == MSG_CREATE:
                    timer.on_create(body)
                if mid == MSG_MATCH:
                    timer.on_match(body)
                if mid == MSG_CREATE:
                    tracker.on_create(body)
                    if tracker.active:
                        try:
                            cr = P.PVPCreateS2C.FromString(body[1:])
                            if cr.info.time_end:
                                log.info(f"  RELAY timer override: time_end {cr.info.time_end} -> 99999")
                                cr.info.time_end = 99999
                                body = body[:1] + cr.SerializeToString()
                        except Exception:
                            pass
                elif mid == MSG_RESULT:
                    tracker.on_result()
                # Timer stall: the client sees every rally reply's order shifted by +order_bias, so it never
                # sees order 0 and never starts its countdown (it stays at 05:00). The relay sends no inputs of
                # its own; adjust_order removes the bias again on the client's inputs so Garena stays in sync.
                # The TimeKeeper sends 0x0304 TIME_END after 2 min of client silence so the result counts.
                biased = tracker.bias_s2c_order(mid, body)
                if biased is not body:
                    await client.forward(mid, flags, biased, None)
                else:
                    await client.forward(mid, flags, body, plain)
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            done.set()

    async def client_to_garena():
        try:
            while not done.is_set():
                pkt = await client.read_packet()
                if pkt is None:
                    break
                mid, flags, body = pkt
                log.debug(f"  C->G 0x{mid:04X} f={flags:02X} {len(body)}B {body[:32].hex()}")
                capture("C", mid, flags, body)
                timer.on_client(mid)
                if mid == MSG_RESULT and tracker.active:
                    log.info("  RELAY blocked client 0x0304 TIME_END (CC active, relay sends its own later)")
                    timer.ended = False
                    continue
                forged = tracker.forge_client_ult(mid, body)
                if forged is not None:
                    await client.send(MSG_ULTIMATE, forged)
                    continue
                adjusted = tracker.adjust_order(mid, body)
                plain = client.last_plain if adjusted is body else None
                await garena.forward(mid, flags, adjusted, plain)
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            done.set()

    async def watch_time():
        try:
            while not done.is_set():
                await asyncio.sleep(2)
                now = time.time()
                active = bool(timer.first_start) and not timer.ended and timer.session in TIMED_ROOMS
                write_status(active, timer.session, timer.serves + timer.ults)
                manual = end_requested()
                if manual:
                    clear_end_request()
                    log.info("  RELAY manual end requested" + ("" if active else " (no active timed match, ignored)"))
                if (manual and active) or timer.due(now):
                    elapsed = now - timer.wall_start if timer.wall_start else 0
                    body = timer.result_request()
                    capture("R", MSG_RESULT, FLAG_ENCRYPT, body)
                    await garena.send(MSG_RESULT, body)
                    write_status(False, timer.session, timer.serves + timer.ults)
                    log.info(f"  RELAY sent 0x0304 TIME_END for match {timer.session} "
                             f"({'manual' if manual else 'auto'}; wall {elapsed:.0f} s, "
                             f"serves {timer.serves}, ults {timer.ults})")
        except (ConnectionError, asyncio.CancelledError):
            pass

    try:
        await asyncio.gather(garena_to_client(), client_to_garena(), watch_time())
    finally:
        client.close()
        garena.close()
        log.info(f"[relay] {peer} done")


async def serve(listen=PORT):
    server = await asyncio.start_server(relay_session, "0.0.0.0", listen)
    load_timed_rooms()
    log.info(f"[relay] listening on 0.0.0.0:{listen} ({len(TIMED_ROOMS)} timed rooms from today's capture)")
    async with server:
        await server.serve_forever()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    listen = PORT
    if "--listen" in argv:
        i = argv.index("--listen")
        listen = int(argv[i + 1])
        del argv[i:i + 2]
    asyncio.run(serve(listen))


if __name__ == "__main__":
    main()
