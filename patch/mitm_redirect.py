"""
mitmproxy addon for Haikyuu Fly High.

The emulator's HTTP(S) traffic goes through this proxy (launcher.py sets it up).
The game's TCP connection (port 10104) is redirected to the private server by
an iptables rule inside the emulator, not by this proxy. This addon only:

- logs requests to Garena / the (shut down) CDN dl-hiq.garena.com (in "private" mode the only host
  whose TLS it opens: the client fetches bundles.list over HTTPS; everything else, and everything in
  "garena" mode, passes through encrypted),
- downloads the CDN's .ab bundles itself (with retries and resume, the CDN often breaks off big
  files; checked against the md5 in bundles.list) into patch/cdn-cache/ and answers the game from
  there; later downloads come from the cache,
- in "private" mode, rewrites the old hardcoded game server IP in Garena auth
  responses to 127.0.0.1 (reaches the PC via `adb reverse tcp:10104`),
- in "private" mode, hands the client hotfix.ab with the real-money lock (patch/nopay/<md5 of the
  original>.ab, built by patch/patch_nopay.py): bundles.list gets the patched md5 / size, the download is
  answered from that file. A paid button then shows "Currently Unavailable" instead of opening Google Play /
  the Garena payment. In "garena" mode the list stays as it is, the client sees the original md5 again and
  downloads the original.

In "garena" mode everything passes through unchanged. The mode is read from the
launcher's settings file (HFH_SETTINGS env var, default
%LOCALAPPDATA%\\HFH-Launcher\\settings.json); without that file it is "private".

Usage:
  mitmdump -s patch/mitm_redirect.py --mode regular@8082 --set ssl_insecure=true
"""
import asyncio
import hashlib
import json
import os
import re
import shutil
import urllib.request
from pathlib import Path
from urllib.parse import unquote

from mitmproxy import http, tls

PRIVATE_SERVER_IP = "127.0.0.1"
OLD_SERVER_IPS = ["43.130.174.32"]
GARENA_HOST_FILE = Path(__file__).resolve().parent.parent / "server" / "accounts" / "garena_host.json"
CC_AI_FILE = Path(__file__).resolve().parent.parent / "server" / "accounts" / "cc_ai.json"
_IP_RE = re.compile(rb"(?<!\d)(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})(?!\d)")
CDN_HOSTS = ["dl-hiq.garena.com"]
CDN_CACHE = Path(os.environ.get("HFH_CDN_CACHE") or Path(__file__).parent / "cdn-cache")
LOCKS: dict[Path, asyncio.Lock] = {}  # one download per file, parallel requests wait for it
EXPECTED: dict[str, str] = {}  # md5 per bundle from the CDN's bundles.list ("Bundle/x/y.ab" -> md5)
NOPAY_DIR = Path(__file__).parent / "nopay"  # <md5 of Garena's hotfix.ab>.ab = the same file with the payment lock
NOPAY_BUNDLE = "Bundle/hotfix.ab"
_nopay = {"file": None}  # the locked hotfix.ab the last private-mode bundles.list announced

SETTINGS = Path(os.environ.get("HFH_SETTINGS") or
                Path(os.environ.get("LOCALAPPDATA", Path.home())) / "HFH-Launcher" / "settings.json")
_cache = {"mtime": None, "mode": "private"}


def tls_clienthello(data: tls.ClientHelloData) -> None:
    # Private mode only: the CDN is opened (the client fetches bundles.list over HTTPS; without this
    # the real-money lock never reaches it). Everything else, and everything in "garena" mode,
    # passes through untouched.
    sni = data.client_hello.sni or ""
    data.ignore_connection = mode() != "private" or not any(sni.endswith(h) for h in CDN_HOSTS)


def mode() -> str:
    try:
        mtime = SETTINGS.stat().st_mtime
        if mtime != _cache["mtime"]:
            _cache["mode"] = json.loads(SETTINGS.read_text(encoding="utf-8")).get("mode", "private")
            _cache["mtime"] = mtime
    except Exception:
        pass
    return _cache["mode"]


def _cdn_file(flow: http.HTTPFlow) -> Path | None:
    """Cache path of a CDN bundle download (.ab), None for anything else (lists, other hosts)."""
    if flow.request.method != "GET" or not any(c in flow.request.pretty_host for c in CDN_HOSTS):
        return None
    path = unquote(flow.request.path.split("?")[0]).lstrip("/")
    if "/Hotfix/Patch/" not in "/" + path or not path.endswith(".ab") or ".." in path:
        return None
    patch_dir = os.environ.get("HFH_PATCH_DIR")  # JP: patch_proxy.py answers its own files
    if patch_dir and "/Bundle/" in path and (Path(patch_dir) / ("Bundle/" + path.split("/Bundle/", 1)[1])).exists():
        return None
    return CDN_CACHE.joinpath(*path.split("/"))


def _fetch(url: str, dest: Path, agent: str, md5: str | None = None) -> bool:
    """Download url to dest, resuming after the CDN breaks off; checked against the list's md5
    (a wrong file is downloaded again from the start, 3 times at most)."""
    for full in range(3):
        if _fetch_once(url, dest, agent):
            if not md5 or hashlib.md5(dest.read_bytes()).hexdigest() == md5:
                return True
            print(f"[HFH-CDN] {dest.name}: falsche Prüfsumme, lade neu ({full + 1}/3)")
            dest.replace(dest.with_name(dest.name + ".bad"))
    return False


def _fetch_once(url: str, dest: Path, agent: str) -> bool:
    """Download url to dest, resuming after the CDN breaks off (up to 10 tries)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    if part.exists():
        part.replace(part.with_name(part.name + ".old"))
    for attempt in range(1, 11):
        have = part.stat().st_size if part.exists() else 0
        headers = {"User-Agent": agent or "UnityPlayer"}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
                if have and r.status != 206:  # no resume support: start over
                    have = 0
                length = r.headers.get("Content-Length")
                total = have + int(length) if length else None
                with open(part, "ab" if have else "wb") as f:
                    shutil.copyfileobj(r, f, 1 << 20)
            if total is None or part.stat().st_size >= total:
                part.replace(dest)
                return True
            print(f"[HFH-CDN] {dest.name}: abgebrochen bei {part.stat().st_size} von {total} Bytes, Versuch {attempt}")
        except Exception as e:
            print(f"[HFH-CDN] {dest.name}: {e}, Versuch {attempt}")
    return False


def _bundle_name(flow: http.HTTPFlow) -> str | None:
    """'Bundle/x.ab' of a CDN bundle download (the path is url-encoded in the last segment), else None."""
    if flow.request.method != "GET" or not any(c in flow.request.pretty_host for c in CDN_HOSTS):
        return None
    path = unquote(flow.request.path.split("?")[0])
    if "/Hotfix/Patch/" not in "/" + path.lstrip("/") or "/Bundle/" not in path:
        return None
    return "Bundle/" + path.split("/Bundle/", 1)[1]


def _nopay_list(flow: http.HTTPFlow) -> None:
    """Private mode: announce the locked hotfix.ab in bundles.list (md5 / size), if one is built for the
    client's hotfix.ab; the client then downloads it (answered by _serve_nopay)."""
    _nopay["file"] = None
    if mode() != "private":
        return
    text = flow.response.content.decode("utf-8", errors="replace")
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(nl)
    for i, line in enumerate(lines):
        cols = line.split("\t")
        if len(cols) < 3 or cols[0] != NOPAY_BUNDLE:
            continue
        locked = NOPAY_DIR / f"{cols[1]}.ab"
        if not locked.is_file():
            print(f"[HFH-NOPAY] WARNUNG: keine Echtgeld-Sperre für hotfix.ab {cols[1]} (neue Spielversion?) -"
                  f" patch/patch_nopay.py neu laufen lassen. Bis dahin können Bezahl-Knöpfe echtes Geld abbuchen!")
            return
        data = locked.read_bytes()
        cols[1], cols[2] = hashlib.md5(data).hexdigest(), str(len(data))
        lines[i] = "\t".join(cols)
        _nopay["file"] = locked
        flow.response.content = nl.join(lines).encode("utf-8")
        print(f"[HFH-NOPAY] bundles.list: hotfix.ab mit Echtgeld-Sperre ({cols[1]})")
        return


def _serve_nopay(flow: http.HTTPFlow) -> bool:
    """Private mode: answer the download of hotfix.ab with the locked file announced in bundles.list."""
    locked = _nopay["file"]
    if locked is None or mode() != "private" or _bundle_name(flow) != NOPAY_BUNDLE:
        return False
    data = locked.read_bytes()
    flow.response = http.Response.make(200, data, {"Content-Type": "application/octet-stream"})
    print(f"[HFH-NOPAY] hotfix.ab mit Echtgeld-Sperre ausgeliefert ({len(data)} Bytes)")
    return True


def _fix_list(flow: http.HTTPFlow) -> None:
    """bundles.list: note the md5 of every bundle, downloads from the CDN are checked against it."""
    text = flow.response.content.decode("utf-8", errors="replace")
    for line in text.splitlines():
        cols = line.split("\t")
        if len(cols) >= 3 and cols[0].endswith(".ab"):
            EXPECTED[cols[0]] = cols[1]


async def request(flow: http.HTTPFlow) -> None:
    if any(cdn in flow.request.pretty_host for cdn in CDN_HOSTS):
        print(f"[HFH-CDN] {flow.request.method} {flow.request.pretty_url}")
    if _serve_nopay(flow):
        return
    dest = _cdn_file(flow)
    if dest is None:
        return
    md5 = EXPECTED.get("Bundle/" + dest.as_posix().split("/Bundle/", 1)[-1])
    async with LOCKS.setdefault(dest, asyncio.Lock()):
        try:
            if dest.exists() and md5 and hashlib.md5(dest.read_bytes()).hexdigest() != md5:
                dest.replace(dest.with_name(dest.name + ".bad"))  # an older, broken download
            if not dest.exists():
                await asyncio.to_thread(_fetch, flow.request.pretty_url, dest,
                                        flow.request.headers.get("User-Agent", ""), md5)
        except OSError as e:
            print(f"[HFH-CDN] {dest.name}: {e}")
    if dest.exists():
        data = dest.read_bytes()
        flow.response = http.Response.make(200, data, {"Content-Type": "application/octet-stream"})
        print(f"[HFH-CDN] {dest.name} aus dem Cache ({len(data)} Bytes)")


def response(flow: http.HTTPFlow) -> None:
    if flow.response is None or flow.response.content is None:
        return

    host = flow.request.pretty_host
    url = flow.request.pretty_url
    if "garena" in host or "hiq" in host:
        print(f"[HFH] {flow.response.status_code} {url} ({len(flow.response.content)} bytes)")
    if url.split("?")[0].endswith("/bundles.list") and flow.response.status_code == 200:  # for checking md5s
        try:
            CDN_CACHE.mkdir(parents=True, exist_ok=True)
            (CDN_CACHE / "last-bundles.list").write_bytes(flow.response.content)
        except OSError:
            pass
        _fix_list(flow)
        _nopay_list(flow)

    content_type = flow.response.headers.get("content-type", "")
    if ("garena" in host or "hiq" in host) and ("json" in content_type or "protobuf" in content_type):
        _save_garena_ip(flow.response.content, url, _proxy_port(flow))

    if "json" not in content_type and "protobuf" not in content_type:
        return

    # In garena mode with CC-KI active: rewrite the Garena server IP to 127.0.0.1 so the game
    # connects to the relay (via adb reverse tcp:10104) instead of directly to Garena.
    if mode() != "private" and _cc_ai_on():
        garena_ip = _last_saved_ip(_proxy_port(flow))
        if garena_ip:
            raw = garena_ip.encode()
            if raw in flow.response.content:
                if "json" in content_type:
                    flow.response.content = flow.response.content.replace(raw, PRIVATE_SERVER_IP.encode())
                else:
                    flow.response.content = flow.response.content.replace(
                        raw, PRIVATE_SERVER_IP.encode().ljust(len(raw), b"\x00"))
                print(f"[HFH] CC-KI relay: Server-IP {garena_ip} -> {PRIVATE_SERVER_IP} in {url}")
        return

    if mode() != "private":
        return

    for old in OLD_SERVER_IPS:
        raw = old.encode()
        if raw not in flow.response.content:
            continue
        if "json" in content_type:
            flow.response.content = flow.response.content.replace(raw, PRIVATE_SERVER_IP.encode())
        else:  # keep binary lengths intact
            flow.response.content = flow.response.content.replace(
                raw, PRIVATE_SERVER_IP.encode().ljust(len(raw), b"\x00"))
        print(f"[HFH] Server-IP in {url} -> {PRIVATE_SERVER_IP}")


def _cc_ai_on() -> bool:
    try:
        return json.loads(CC_AI_FILE.read_text(encoding="utf-8")).get("on") is True
    except (OSError, ValueError, AttributeError):
        return False


def _last_saved_ip(proxy_port: int | None) -> str | None:
    for path in ([host_file(proxy_port)] if proxy_port else []) + [GARENA_HOST_FILE]:
        try:
            return json.loads(path.read_text(encoding="utf-8")).get("ip")
        except (OSError, ValueError, AttributeError):
            continue
    return None


def _proxy_port(flow: http.HTTPFlow) -> int | None:
    """Port of the proxy the request came in on. Each LDPlayer instance gets its own proxy port (adb reverse), so the
    port tells the instances apart; via adb reverse all of them come from 127.0.0.1."""
    try:
        return int(flow.client_conn.sockname[1])
    except (AttributeError, TypeError, IndexError, ValueError):
        return None


def host_file(proxy_port: int | None) -> Path:
    """garena_host_<proxy port>.json: the Garena IP of the instance behind this proxy port (relay: RELAY_PROXY_PORT)."""
    return GARENA_HOST_FILE.with_name(f"garena_host_{proxy_port}.json") if proxy_port else GARENA_HOST_FILE


def _save_garena_ip(body: bytes, url: str, proxy_port: int | None = None) -> None:
    """Find and save the Garena game server IP from auth responses (any mode): per instance in
    garena_host_<proxy port>.json and, as before, in garena_host.json (last login of any instance)."""
    for m in _IP_RE.finditer(body):
        ip = m.group(1).decode()
        parts = ip.split(".")
        if not all(0 <= int(p) <= 255 for p in parts):
            continue
        first = int(parts[0])
        if first in (0, 10, 127) or ip.startswith("192.168.") or ip.startswith("172.16."):
            continue
        files = [GARENA_HOST_FILE] + ([host_file(proxy_port)] if proxy_port else [])
        for path in files:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                if old.get("ip") == ip:
                    continue
                path.write_text(json.dumps({"ip": ip, "port": 10104}, indent=2), encoding="utf-8")
                print(f"[HFH] Garena-Server-IP gespeichert: {ip} in {path.name} (aus {url})")
            except (OSError, ValueError) as e:
                print(f"[HFH] {path.name}: {e}")
        return
