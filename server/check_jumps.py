"""Offline check: does a player ever appear somewhere else than where the client last showed him?
For every run (MOVE_CURVE) and animation the client gets a start position; it is compared with the spot
the player reaches by following the earlier runs/animations (root motion) at that frame."""
import collections, math, sys
import livematch as L
import matches
import rallygen as R

P = matches.P
FPS = R.FPS

def bez(b, u):
    x0, z0, cx, cz, x1, z1 = b.p0.x, b.p0.y, b.c0.x, b.c0.y, b.p1.x, b.p1.y
    return ((1-u)**2*x0 + 2*u*(1-u)*cx + u*u*x1, (1-u)**2*z0 + 2*u*(1-u)*cz + u*u*z1)

def run_dist(mc, t):
    ks = list(mc.velocity_curve.frames)
    d = 0.0
    for a, b in zip(ks, ks[1:]):
        if t <= a.time: break
        t1 = min(t, b.time); dt = t1 - a.time
        # linear velocity between keys
        va, vb = a.value, b.value
        slope = (vb - va) / (b.time - a.time) if b.time > a.time else 0
        d += va*dt + slope*dt*dt/2
    return d

def length(b, n=40):
    pts = [bez(b, i/n) for i in range(n+1)]
    return sum(math.dist(p, q) for p, q in zip(pts, pts[1:]))

class Track:
    """what the client shows for one player: a command (stand / run / anim) and where it ends"""
    def __init__(s): s.cmd = None
    def at(s, g):
        c = s.cmd
        if c is None: return None
        kind = c[0]
        if kind == 'stand': return c[1]
        if kind == 'run':
            _, g0, g1, mc, L_ = c
            t = max(0.0, (g - g0) / FPS)
            d = run_dist(mc, t)
            u = min(d / L_, 1.0) if L_ > 1e-6 else 1.0
            return bez(mc.bezier, u)
        if kind == 'anim':
            _, g0, g1, p0, p1 = c
            u = max(0.0, min((g - g0) / max(g1 - g0, 1), 1.0))
            return (p0[0] + (p1[0]-p0[0])*u, p0[1] + (p1[1]-p0[1])*u)

def scan(frames, tracks, jumps, examples, rally, cut=0.5):
    for x in frames:
        f = P.FrameData.FromString(x) if isinstance(x, bytes) else x
        for p in f.player_data:
            pid = p.player_id
            tr = tracks.setdefault(pid, Track())
            if p.clear_curve:
                tr.cmd = None; continue
            cd = p.curve_data
            g = cd.start_frame if cd.curve_type in (P.MOVE_CURVE,) or cd.anim_curve_data.anim_name else None
            if cd.curve_type == P.MOVE_CURVE:
                b = cd.move_curve_data.bezier
                start = (b.p0.x, b.p0.y); what = 'run'
            else:
                start = (p.position.x, p.position.z)
                what = ('anim ' + cd.anim_curve_data.anim_name) if cd.anim_curve_data.anim_name else 'stand'
            gg = g if g is not None else None
            if gg is None:
                # standby: frame of this entry is unknown globally; compare with end of current command
                cur = tr.cmd and (tr.cmd[1] if tr.cmd[0]=='stand' else (bez(tr.cmd[3].bezier,1.0) if tr.cmd[0]=='run' else tr.cmd[4]))
            else:
                cur = tr.at(gg)
            if cur is not None:
                d = math.dist(cur, start)
                if d > cut:
                    key = what.split('_')[0] if what.startswith('anim') else what
                    prev = tr.cmd[0] + (' ' + 'anim' if False else '')
                    jumps[(key, tr.cmd[0])] += 1
                    if len(examples) < 40: examples.append((rally, pid, what, tr.cmd[0], round(d, 2)))
            if cd.curve_type == P.MOVE_CURVE:
                mc = cd.move_curve_data
                tr.cmd = ('run', cd.start_frame, cd.end_frame, mc, length(mc.bezier))
            elif cd.anim_curve_data.anim_name:
                name = cd.anim_curve_data.anim_name
                ex, ez = R.end_offset(name)
                face = 1 if pid < 13 else -1
                tr.cmd = ('anim', cd.start_frame, cd.end_frame, start, (start[0]+ex*face, start[1]+ez*face))
            else:
                tr.cmd = ('stand', start)

if __name__ == '__main__':
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    c = matches._captured('0x0302', P.PVPCreateS2C)
    c.info.bo_score = 60
    m = L.LiveMatch(c.info, 0.5)
    jumps = collections.Counter(); ex = []; tot = collections.Counter()
    for k in range(n):
        fr = m.next_rally()
        tracks = {}
        scan(fr, tracks, jumps, ex, k)
        if m.over: break
    print('rallies', k+1)
    for kk, v in jumps.most_common(): print(v, kk)
    for e in ex: print(e)
