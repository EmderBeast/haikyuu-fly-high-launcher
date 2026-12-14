"""
Haikyuu Fly High - Private Server Launcher

One click: starts the game server and the mitmproxy pass-through, starts
LDPlayer if needed, points the emulator at the private server (or back at
Garena) and starts the game.

Runs as a plain script (python launcher.py) or as the PyInstaller build
HFH-Launcher.exe. The same program also acts as the server / proxy child
process (--run-server / --run-mitm / --run-relay / --run-garena-relay), so the .exe needs no installed Python.

Server address (settings "server", field in the window): empty = the local server from the
package; "host[:port]" = a shared multiplayer server. Then the launcher runs a relay
(server/relay.py) on 127.0.0.1:10104 instead of the local server; the emulator side stays the
same. A package can preset it in launcher_defaults.json ({"server": "..."}, build option --server).

Data folder (the folder with server/, decoded/, gamedata/, patch/):
  --base <dir>, else the exe's / script's folder or one of its parents.
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import launcher_i18n as i18n

IN_GAME_PORT = 10104  # the port the game connects to (redirected inside the emulator)
GAME_PORT = int(os.environ.get("HFH_PORT") or IN_GAME_PORT)  # our server; tests: HFH_PORT=10105
PROXY_PORT = int(os.environ.get("HFH_PROXY_PORT") or 8082)  # per instance: its own Garena IP file (mitm_redirect)
BACKEND_PORT = GAME_PORT + 6  # private server behind the relay while "Timer: steht" (relay on GAME_PORT)
GAME_PACKAGE = "com.garena.game.haikyu"
GAME_ACTIVITY = f"{GAME_PACKAGE}/.icon_2_Activity"
IPTABLES_RULE = (f"OUTPUT -p tcp --dport {IN_GAME_PORT} "
                 f"-j DNAT --to-destination 127.0.0.1:{GAME_PORT}")

APP_DIR = Path(os.environ.get("HFH_LAUNCHER_DIR") or
               Path(os.environ.get("LOCALAPPDATA", Path.home())) / "HFH-Launcher")  # tests: own folder
SETTINGS_FILE = APP_DIR / "settings.json"
FROZEN = getattr(sys, "frozen", False)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

LDPLAYER_PAGE = "https://www.ldplayer.net/"
UPDATE_REPO = "EmderBeast/haikyuu-fly-high-launcher"  # public repo with the release "launcher-latest"
UPDATE_PAGE = f"https://github.com/{UPDATE_REPO}/releases/latest"
UPDATE_ZIP = f"https://github.com/{UPDATE_REPO}/releases/download/launcher-latest/{{name}}.zip"
BACKUP_KEEP = 20
LOG_MAX = 1_000_000  # launcher.log is rotated to launcher.log.1 above this size  # automatic + manual backups of server/accounts kept in backups/

MODES = {"private": "Private Server", "garena": "Garena (offiziell)"}
# game content of the private server (server/edition.py): the Garena tables, or the JP version's content -
# then the proxy also hands the client the patched bundles (patch_proxy.py of the client work)
EDITIONS = {"global": "Global", "jp": "JP"}


JP_PACKAGE = "HFH-FlyHigh-JP"  # the public JP add-on zip, unpacked next to the launcher folder


def jp_gamedata(base: Path) -> Path | None:
    """The server's JP tables: HFH_GAMEDATA_JP, <base>/gamedata-jp, or the JP add-on next to the package."""
    for root in ([Path(os.environ["HFH_GAMEDATA_JP"])] if os.environ.get("HFH_GAMEDATA_JP") else []) + \
            [base / "gamedata-jp", base.parent / JP_PACKAGE / "gamedata-jp"]:
        if (root / "cfg" / "playerlist.json").exists():
            return root
    return None


def jp_data_ready(base: Path) -> bool:
    return jp_gamedata(base) is not None


def jp_patch(base: Path, settings: dict) -> tuple:
    """(proxy addon, folder of the patched client files) for JP, None where missing.
    Addon: HFH_PATCH_PROXY, settings "jp_patch_proxy", else <base>/patch/patch_proxy.py.
    Files: HFH_PATCH_DIR, settings "jp_patch_dir", out/Install next to the addon (its own default),
    else Install in the JP add-on next to the package (HFH-FlyHigh-JP/Install)."""
    addon = Path(os.environ.get("HFH_PATCH_PROXY") or settings.get("jp_patch_proxy")
                 or base / "patch" / "patch_proxy.py")
    if not addon.is_file():
        return None, None
    given = os.environ.get("HFH_PATCH_DIR") or settings.get("jp_patch_dir")
    for files in [Path(given)] if given else [addon.parent / "out" / "Install", base.parent / JP_PACKAGE / "Install"]:
        if files.is_dir() and any(files.rglob("*")):
            return addon, files
    return addon, None


# ----------------------------------------------------------------------------
# child process modes
# ----------------------------------------------------------------------------

def run_server(base: Path):
    server_dir = base / "server"
    os.chdir(server_dir)
    sys.path.insert(0, str(server_dir))
    import runpy
    runpy.run_path(str(server_dir / "server.py"), run_name="__main__")


def run_mitm(args):
    from mitmproxy.tools.main import mitmdump
    sys.argv = ["mitmdump"] + args
    sys.exit(mitmdump(args))


def run_relay(base: Path, args: list):
    """args: host:port [--listen PORT] (see server/relay.py)."""
    sys.path.insert(0, str(base / "server"))
    import relay
    relay.main(args)


def run_garena_relay(base: Path, args: list | None = None):
    os.chdir(base / "server")
    sys.path.insert(0, str(base / "server"))
    import garena_relay
    garena_relay.main(args or [])


def child_cmd(*args):
    """Command line that re-runs this program in a child mode."""
    if FROZEN:
        return [sys.executable, *args]
    return [sys.executable, str(Path(__file__).resolve()), *args]


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------

def find_base(argv) -> Path:
    if "--base" in argv:
        given = Path(argv[argv.index("--base") + 1]).resolve()
        # a shortcut can keep an old --base after the folder moved (e.g. D:\2nd Brain\HFH -> D:\HFH): then
        # server and proxy script are missing, so fall back to searching instead of using the dead folder
        if (given / "server" / "server.py").exists():
            return given
    start = Path(sys.executable if FROZEN else __file__).resolve().parent
    for d in [start, *start.parents]:
        for cand in (d, d / "game-capture-setup"):
            if (cand / "server" / "server.py").exists():
                return cand
    return start


def port_in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def parse_server(text: str) -> tuple[str, int] | None:
    """'host[:port]' -> (host, port); None for an empty address (= local server)."""
    text = (text or "").strip()
    if not text:
        return None
    host, sep, port = text.rpartition(":")
    if not sep or not port.isdigit():
        host, port = text, str(GAME_PORT)
    if not host or " " in host or not 0 < int(port) < 65536:
        raise ValueError(f"Ungültige Server-Adresse: {text}")
    return host, int(port)


def reachable(host: str, port: int, timeout=5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def save_settings(data: dict):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def run(cmd, timeout=15):
    """Run a command, return (ok, output)."""
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           creationflags=NO_WINDOW)
        out = (r.stdout + r.stderr).decode("utf-8", errors="replace").strip()
        return r.returncode == 0, out
    except subprocess.TimeoutExpired:
        return False, "Timeout"
    except Exception as e:
        return False, str(e)


def ldplayer_installs():
    """Installed LDPlayer folders (newest first) that contain ldconsole.exe."""
    found = []
    try:
        import winreg
        for name in ("LDPlayer14", "LDPlayer9", "LDPlayer64", "LDPlayer4", "LDPlayer"):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\XuanZhi\{name}") as k:
                    found.append(Path(winreg.QueryValueEx(k, "InstallDir")[0]))
            except OSError:
                pass
    except ImportError:
        pass
    for drive in "CDE":
        for name in ("LDPlayer14", "LDPlayer9"):
            found.append(Path(f"{drive}:/LDPlayer/{name}"))
    seen, result = set(), []
    for p in found:
        key = str(p).lower().rstrip("\\/")
        if key not in seen and (p / "ldconsole.exe").exists():
            seen.add(key)
            result.append(p)
    return result


class LDPlayer:
    def __init__(self, folder: Path):
        self.folder = folder
        self.console = str(folder / "ldconsole.exe")
        self.adb_exe = str(folder / "adb.exe")

    def instances(self):
        """[(index, name, running)] from `ldconsole list2`."""
        ok, out = run([self.console, "list2"])
        result = []
        for line in out.splitlines():
            parts = line.split(",")
            if len(parts) >= 5 and parts[0].isdigit():
                result.append((int(parts[0]), parts[1], parts[4] == "1"))
        return result

    def is_running(self, index):
        ok, out = run([self.console, "isrunning", "--index", str(index)])
        return out.strip() == "running"

    def launch(self, index):
        return run([self.console, "launch", "--index", str(index)])

    def quit(self, index):
        return run([self.console, "quit", "--index", str(index)])

    def enable_root(self, index):
        return run([self.console, "modify", "--index", str(index), "--root", "1"])

    def config_file(self, index) -> Path:
        return self.folder / "vms" / "config" / f"leidian{index}.config"

    def adb_enabled(self, index) -> bool | None:
        """LDPlayer's "ADB debugging" setting (basicSettings.adbDebug: 0 = off, the default of a fresh
        LDPlayer 9/14; 1 = local connection). Off: adb never sees the instance. None = unknown."""
        try:
            cfg = json.loads(self.config_file(index).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return bool(cfg.get("basicSettings.adbDebug", 0))

    def enable_adb(self, index) -> bool:
        """ADB debugging -> local connection. Only while the instance is stopped (LDPlayer rewrites its
        config on exit). True if the setting was changed."""
        f = self.config_file(index)
        try:
            cfg = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if cfg.get("basicSettings.adbDebug", 0):
            return False
        cfg["basicSettings.adbDebug"] = 1
        try:
            f.write_text(json.dumps(cfg, indent=4, ensure_ascii=False), encoding="utf-8")
        except OSError:
            return False
        return True


# ----------------------------------------------------------------------------
# GUI
# ----------------------------------------------------------------------------

BG = "#1a1a2e"
PANEL = "#16213e"
ACCENT = "#e94560"
OK = "#00ff88"
WARN = "#ffaa00"
BAD = "#ff6b6b"
GREY = "#aaaaaa"
RUN_LIGHT_TH = 48  # run light turns green from this many actions (captures: Garena counts a run at >=48)
RUN_LIGHT_RED = "#e74c3c"
RUN_LIGHT_GREEN = "#2ecc71"
RUN_LIGHT_DIM = "#5a2730"


class Launcher:
    def __init__(self, base: Path):
        import tkinter as tk
        from tkinter import ttk, scrolledtext
        self.tk = tk
        self.base = base
        self.settings = load_settings()
        self.settings.setdefault("mode", "private")
        self.settings.setdefault("edition", "global")
        if "server" not in self.settings:  # a package for a shared server presets the address
            try:
                defaults = json.loads((base / "launcher_defaults.json").read_text(encoding="utf-8"))
                self.settings["server"] = str(defaults.get("server", ""))
            except Exception:
                self.settings["server"] = ""
        save_settings(self.settings)  # the proxy reads the mode from here

        i18n.LANG = i18n.detect(self.settings)
        self.installs = ldplayer_installs()
        self.ld = None
        self.serial = None
        self.server_proc = None
        self.backend_proc = None  # private server behind the relay ("Timer: steht")
        self.ccauto_proc = None
        self.mitm_proc = None
        self.busy = threading.Lock()
        self.closing = False

        self.root = tk.Tk()
        self.root.title("Haikyuu Fly High - Launcher")
        self.root.geometry("720x600")
        self.root.minsize(640, 520)
        self.root.configure(bg=BG)
        # game icon (made by build_launcher.py from the APK; bundled into the exe)
        assets = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parent / "build"
        self.logo = None
        try:
            if (assets / "launcher.ico").exists():
                self.root.iconbitmap(default=str(assets / "launcher.ico"))
            if (assets / "launcher.png").exists():
                self.logo = tk.PhotoImage(file=str(assets / "launcher.png"))
        except Exception:
            pass

        font = ("Segoe UI", 10)
        header = tk.Frame(self.root, bg=BG)
        header.pack(pady=(12, 0))
        if self.logo:
            tk.Label(header, image=self.logo, bg=BG).pack(side="left", padx=(0, 12))
        titles = tk.Frame(header, bg=BG)
        titles.pack(side="left")
        tk.Label(titles, text="Haikyuu Fly High", bg=BG, fg=ACCENT,
                 font=("Segoe UI", 20, "bold")).pack(anchor="w")
        tk.Label(titles, text="Launcher", bg=BG, fg="#eeeeee", font=font).pack(anchor="w")
        tk.Button(header, text="DE / EN", command=self.toggle_language, bg=PANEL, fg="#eeeeee",
                  relief="flat", cursor="hand2", font=("Segoe UI", 8)).pack(side="left", padx=(16, 0))
        # keep the launcher above other windows (optional, remembered in settings)
        self.topmost_on = bool(self.settings.get("always_on_top", False))
        try:
            self.root.attributes("-topmost", self.topmost_on)
        except tk.TclError:
            pass
        self.topmost_btn = tk.Button(header, text=i18n.tr("Immer oben"), command=self.toggle_topmost,
                                     bg="#2e7d32" if self.topmost_on else PANEL, fg="#eeeeee",
                                     relief="flat", cursor="hand2", font=("Segoe UI", 8))
        self.topmost_btn.pack(side="left", padx=(8, 0))

        # mode panel
        mode_frame = tk.Frame(self.root, bg=PANEL, highlightbackground=ACCENT,
                              highlightthickness=1)
        mode_frame.pack(padx=20, pady=10, fill="x")
        self.mode_var = tk.StringVar()
        self.mode_label = tk.Label(mode_frame, textvariable=self.mode_var, bg=PANEL,
                                   fg=OK, font=("Segoe UI", 13, "bold"))
        self.mode_label.pack(pady=(8, 4))
        row = tk.Frame(mode_frame, bg=PANEL)
        row.pack(pady=(0, 10))
        btn = dict(fg="white", font=("Segoe UI", 11, "bold"), width=18, relief="flat",
                   cursor="hand2", activeforeground="white")
        self.private_btn = tk.Button(row, text="Private Server", bg="#0f3460",
                                     activebackground="#1a5276",
                                     command=lambda: self.switch_mode("private"), **btn)
        self.private_btn.pack(side="left", padx=6)
        self.garena_btn = tk.Button(row, text="Garena (offiziell)", bg="#53354a",
                                    activebackground="#6b3a5a",
                                    command=lambda: self.switch_mode("garena"), **btn)
        self.garena_btn.pack(side="left", padx=6)
        self.restart_btn = tk.Button(row, text="Spiel neu starten", bg="#2d4a3e",
                                     activebackground="#3d6a55",
                                     command=self.restart_game_clicked, **btn)
        self.restart_btn.pack(side="left", padx=6)
        # Admin Mode: on the own (local) server every account is admin (creative mode); the button
        # appears once an account logged in (server/admin.py notes it in admin_unlocked.json)
        self.admin_available = not self.remote()
        self.admin_btn = tk.Button(mode_frame, text="Admin Mode", bg="#7d5a00",
                                   activebackground="#a07400", command=self.open_admin, **btn)
        self.admin_window = None
        self.admin_shown = False
        # CC-KI: the private server plays the club contest choices itself (server/ccai.py, read per match)
        self.ccai_btn = tk.Button(mode_frame, text="CC-KI: aus", bg="#0f3460", activebackground="#1a5276",
                                  command=self.ccai_clicked, **btn)
        self.ccai_btn.pack(pady=(0, 4))
        # CC-Auto: the relay picks the team, starts club boss matches and plays them until stopped
        self.ccauto_btn = tk.Button(mode_frame, text="CC-Auto: Start", bg="#0f3460", activebackground="#1a5276",
                                    command=self.ccauto_clicked, **btn)
        self.ccauto_btn.pack(pady=(0, 4))
        # club boss countdown: runs normally or stays at 05:00 (relay sends the AI's choices as own requests)
        self.timer_btn = tk.Button(mode_frame, text="Timer: läuft", bg="#0f3460", activebackground="#1a5276",
                                   command=self.timer_clicked, **btn)
        self.timer_btn.pack(pady=(0, 4))
        # manual "the run is over": tells the relay to send the result now instead of waiting for the silence timeout
        self.end_btn = tk.Button(mode_frame, text="Run beenden", bg="#0f3460", activebackground="#1a5276",
                                 command=self.end_run_clicked, **btn)
        self.end_btn.pack(pady=(0, 10))
        # run light (Ampel): dark = no match, red < RUN_LIGHT_TH actions, green from RUN_LIGHT_TH (safe to end)
        light_row = tk.Frame(mode_frame, bg=PANEL)
        light_row.pack(pady=(0, 10))
        self.light_canvas = tk.Canvas(light_row, width=24, height=24, bg=PANEL, highlightthickness=0)
        self.light_canvas.pack(side="left", padx=(0, 8))
        self.light_dot = self.light_canvas.create_oval(3, 3, 21, 21, fill=RUN_LIGHT_DIM,
                                                       outline="#0a0a12", width=2)
        self.light_label = tk.Label(light_row, text=i18n.tr("kein Match aktiv"), bg=PANEL, fg=GREY,
                                    font=("Segoe UI", 10, "bold"))
        self.light_label.pack(side="left")
        # morale point counter: each team's Team Morale per rally (server/moralecount.py -> morale_status.json)
        self.morale_label = tk.Label(mode_frame, text=i18n.tr("Moral: noch kein Match"), bg=PANEL, fg=GREY,
                                     font=("Segoe UI", 9, "bold"), justify="left")
        self.morale_label.pack(pady=(0, 10))

        # emulator choice
        emu_row = tk.Frame(self.root, bg=BG)
        emu_row.pack(padx=20, fill="x")
        tk.Label(emu_row, text="Emulator:", bg=BG, fg="#eeeeee", font=font).pack(side="left")
        self.emu_choice = tk.StringVar()
        self.emu_box = ttk.Combobox(emu_row, textvariable=self.emu_choice, state="readonly",
                                    width=40)
        self.emu_box.pack(side="left", padx=8)
        self.emu_box.bind("<<ComboboxSelected>>", self.emu_selected)
        tk.Button(emu_row, text="Verbinden", command=self.connect_clicked, bg="#0f3460",
                  fg="white", relief="flat", cursor="hand2", font=font,
                  activebackground="#1a5276", activeforeground="white").pack(side="left")
        tk.Button(emu_row, text="Backup", command=self.backup_clicked, bg="#2d4a3e",
                  fg="white", relief="flat", cursor="hand2", font=font,
                  activebackground="#3d6a55", activeforeground="white").pack(side="left", padx=(8, 0))
        tk.Button(emu_row, text="Wiederherstellen", command=self.restore_clicked, bg="#53354a",
                  fg="white", relief="flat", cursor="hand2", font=font,
                  activebackground="#6b3a5a", activeforeground="white").pack(side="left", padx=(6, 0))
        self.ldplayer_btn = tk.Button(emu_row, text="LDPlayer laden", bg="#c97a00", fg="white",
                                      relief="flat", cursor="hand2", font=font,
                                      command=lambda: __import__("webbrowser").open(LDPLAYER_PAGE))
        self.update_btn = tk.Button(mode_frame, text="Update verfügbar – hier laden", command=self.open_update,
                                    bg="#c97a00", fg="white", relief="flat", cursor="hand2", font=font,
                                    activebackground="#e08a00", activeforeground="white")

        # server address: empty = local server, otherwise a shared multiplayer server
        srv_row = tk.Frame(self.root, bg=BG)
        srv_row.pack(padx=20, pady=(8, 0), fill="x")
        tk.Label(srv_row, text="Server:", bg=BG, fg="#eeeeee", font=font).pack(side="left")
        self.server_var = tk.StringVar(value=self.settings.get("server", ""))
        entry = tk.Entry(srv_row, textvariable=self.server_var, width=34, font=font,
                         bg="#0f0f23", fg="white", insertbackground="white", relief="flat")
        entry.pack(side="left", padx=8, ipady=3)
        entry.bind("<Return>", lambda _e: self.server_clicked())
        tk.Button(srv_row, text="Übernehmen", command=self.server_clicked, bg="#0f3460",
                  fg="white", relief="flat", cursor="hand2", font=font,
                  activebackground="#1a5276", activeforeground="white").pack(side="left")
        tk.Label(srv_row, text="leer = lokal, sonst host[:port]", bg=BG, fg=GREY,
                 font=("Segoe UI", 9)).pack(side="left", padx=8)

        # game content: Global / JP (server tables + patched client bundles)
        ed_row = tk.Frame(self.root, bg=BG)
        ed_row.pack(padx=20, pady=(8, 0), fill="x")
        tk.Label(ed_row, text="Inhalte:", bg=BG, fg="#eeeeee", font=font).pack(side="left")
        self.edition_btns = {}
        for name, label in EDITIONS.items():
            b = tk.Button(ed_row, text=label, width=8, bg="#0f3460", fg="white", relief="flat", cursor="hand2",
                          font=font, activebackground="#1a5276", activeforeground="white",
                          command=lambda n=name: self.switch_edition(n))
            b.pack(side="left", padx=(8, 0))
            self.edition_btns[name] = b
        tk.Label(ed_row, text="JP = Karten und Inhalte der japanischen Fassung", bg=BG, fg=GREY,
                 font=("Segoe UI", 9)).pack(side="left", padx=8)
        self.show_edition()

        # status line
        status = tk.Frame(self.root, bg=BG)
        status.pack(padx=20, pady=8, fill="x")
        self.status = {}
        for key, text in (("server", "Server"), ("proxy", "Proxy"),
                          ("emu", "Emulator"), ("game", "Spiel")):
            var = tk.StringVar(value=f"{i18n.tr(text)}: --")
            lbl = tk.Label(status, textvariable=var, bg=BG, fg=GREY, font=font)
            lbl.pack(side="left", padx=(0, 18))
            self.status[key] = (var, lbl, text)

        tk.Label(self.root, text="Log:", bg=BG, fg=GREY, font=("Segoe UI", 9)).pack(
            anchor="w", padx=20)
        self.log_box = scrolledtext.ScrolledText(self.root, height=14, bg="#0f0f23",
                                                 fg=OK, font=("Consolas", 9),
                                                 wrap="word", state="disabled")
        self.log_box.pack(padx=20, pady=(2, 12), fill="both", expand=True)

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.show_mode()
        self.fill_emulators()
        self.translate_widgets()
        if i18n.LANG != "de":
            i18n.patch_messagebox()
        self.poll_admin()
        self.poll_run_light()
        self.poll_morale()

    # --- UI helpers (thread-safe) -------------------------------------------

    def translate_widgets(self, widget=None):
        """English UI: translate the text of every button/label once after building the window."""
        if i18n.LANG == "de":
            return
        widget = widget or self.root
        for child in widget.winfo_children():
            try:
                text = child.cget("text")
                if text:
                    child.configure(text=i18n.tr(text))
            except Exception:
                pass
            self.translate_widgets(child)

    def toggle_language(self):
        new = "en" if i18n.LANG == "de" else "de"
        self.settings["lang"] = new
        save_settings(self.settings)
        self.log("Sprache: Englisch – wird beim nächsten Start übernommen." if new == "en"
                 else "Sprache: Deutsch – wird beim nächsten Start übernommen.")

    def ui(self, fn, *args):
        if not self.closing:
            self.root.after(0, fn, *args)

    def log(self, msg):
        line = time.strftime("%H:%M:%S ") + i18n.tr(msg)

        def add():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", line + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        self.ui(add)
        self.log_to_file(line)

    def log_to_file(self, line: str):
        """launcher.log next to the data folder (to send along when something goes wrong)."""
        try:
            f = self.base / "launcher.log"
            if f.exists() and f.stat().st_size > LOG_MAX:
                f.replace(f.with_suffix(".log.1"))
            with open(f, "a", encoding="utf-8") as out:
                out.write(time.strftime("%Y-%m-%d ") + line + "\n")
        except OSError:
            pass

    def set_status(self, key, text, color):
        var, lbl, name = self.status[key]
        text, name = i18n.tr(text), i18n.tr(name)

        def apply():
            var.set(f"{name}: {text}")
            lbl.configure(fg=color)
        self.ui(apply)

    def show_mode(self, active=None):
        """active: mode actually set in the emulator (None = unknown)."""
        wanted = self.settings["mode"]
        text = f"Aktiver Modus: {MODES[wanted]}"
        remote = self.remote()
        if wanted == "private" and remote:
            text += f" – online: {remote[0]}"
        color = OK if wanted == "private" else "#5dade2"
        # garena + CC-KI/timer: the redirect to 127.0.0.1 is expected (the relay connects on to Garena)
        via_relay = wanted == "garena" and active == "private" and (self.ccai_on() or self.timer_stopped())
        if via_relay:
            text += "  (über Relay)"
        elif active is not None and active != wanted:
            text += f"  (Emulator noch: {MODES[active]})"
            color = WARN

        def apply():
            self.mode_var.set(i18n.tr(text))
            self.mode_label.configure(fg=color)
            self.private_btn.configure(relief="sunken" if wanted == "private" else "flat")
            self.garena_btn.configure(relief="sunken" if wanted == "garena" else "flat")
            self.show_ccai()
        self.ui(apply)

    def fill_emulators(self):
        self.emu_entries = []
        for folder in self.installs:
            ld = LDPlayer(folder)
            for index, name, running in ld.instances():
                label = f"{folder.name} – {name} (#{index})" + (" – " + i18n.tr("läuft") if running else "")
                self.emu_entries.append((label, folder, index, running))
        labels = [e[0] for e in self.emu_entries]
        self.emu_box.configure(values=labels)
        if not self.emu_entries:
            self.emu_choice.set(i18n.tr("Kein LDPlayer gefunden"))
            return
        forced = os.environ.get("HFH_INSTANCE")  # tests: always this instance, never another one
        if forced is not None and forced.strip().isdigit():
            pick = next((e for e in self.emu_entries if e[2] == int(forced)), None)
            self.emu_choice.set(pick[0] if pick else i18n.tr(f"Instanz #{forced} nicht gefunden"))
            if pick is None:
                self.emu_entries = []
            return
        # running instance first, then the one used last time
        saved = (self.settings.get("ldplayer"), self.settings.get("index"))
        pick = next((e for e in self.emu_entries if e[3]), None) or next(
            (e for e in self.emu_entries if (str(e[1]), e[2]) == saved), None) or self.emu_entries[0]
        self.emu_choice.set(pick[0])

    def selected_emulator(self):
        for label, folder, index, running in self.emu_entries:
            if label == self.emu_choice.get():
                return folder, index
        return None, None

    def emu_selected(self, _event=None):
        folder, index = self.selected_emulator()
        if folder is not None:
            self.settings.update(ldplayer=str(folder), index=index)
            save_settings(self.settings)

    # --- background jobs -------------------------------------------------------

    def job(self, fn, *args):
        def wrapper():
            if not self.busy.acquire(blocking=False):
                self.log("Bitte warten, es läuft noch ein Vorgang ...")
                return
            try:
                fn(*args)
            except Exception as e:
                import traceback
                self.log(f"FEHLER: {e}")
                self.log(traceback.format_exc())
            finally:
                self.busy.release()
        threading.Thread(target=wrapper, daemon=True).start()

    def connect_clicked(self):
        self.emu_selected()
        self.job(self.full_start)

    def poll_admin(self):
        """Show the Admin Mode button once an account unlocked it in game."""
        if self.closing:
            return
        # own flag, not winfo_ismapped(): a minimised window counts as unmapped, which re-packed the button
        # and logged "freigeschaltet" every 2 s
        if self.admin_available and admin_unlocked(self.base):  # local server only
            if not self.admin_shown:
                self.admin_btn.pack(pady=(0, 10))
                self.admin_shown = True
                self.log("Admin Mode freigeschaltet.")
        elif self.admin_shown:
            self.admin_btn.pack_forget()
            self.admin_shown = False
        if self.ccauto_proc and self.ccauto_proc.poll() is not None:  # the run ended by itself
            self.ccauto_proc = None
        self.show_ccai()
        self.root.after(2000, self.poll_admin)

    def toggle_topmost(self):
        """Keep the launcher window above others (remembered in settings)."""
        self.topmost_on = not getattr(self, "topmost_on", False)
        try:
            self.root.attributes("-topmost", self.topmost_on)
        except tk.TclError:
            pass
        self.topmost_btn.configure(bg="#2e7d32" if self.topmost_on else PANEL)
        self.settings["always_on_top"] = self.topmost_on
        save_settings(self.settings)
        self.log("Launcher bleibt jetzt immer oben." if self.topmost_on
                 else "Launcher ist nicht mehr immer oben.")

    def poll_run_light(self):
        """Live run light from the relay's cc_status: dark=no match, red<threshold, green=safe to end."""
        if self.closing:
            return
        try:
            d = self.relay_status()
            if d and d.get("active") is True:
                try:
                    acts = int(d.get("actions") or 0)
                except (TypeError, ValueError):
                    acts = 0
                if acts >= RUN_LIGHT_TH:
                    self.light_canvas.itemconfig(self.light_dot, fill=RUN_LIGHT_GREEN)
                    self.light_label.configure(fg=RUN_LIGHT_GREEN,
                                               text=i18n.tr("SICHER - Run beenden!") + f"  ({acts})")
                else:
                    self.light_canvas.itemconfig(self.light_dot, fill=RUN_LIGHT_RED)
                    self.light_label.configure(fg=RUN_LIGHT_RED,
                                               text=i18n.tr("Freeze aktiv - noch") + f" {RUN_LIGHT_TH - acts}  ({acts})")
            else:
                self.light_canvas.itemconfig(self.light_dot, fill=RUN_LIGHT_DIM)
                self.light_label.configure(fg=GREY, text=i18n.tr("kein Match aktiv"))
        except tk.TclError:
            return
        except Exception:
            pass
        self.root.after(500, self.poll_run_light)

    def morale_file(self) -> Path:
        return self.base / "server" / "accounts" / "morale_status.json"  # server/moralecount.py STATUS_FILE

    def poll_morale(self):
        """Morale point counter: Team Morale now (start of the current rally) / max, morale gained this match and
        Team Morale Awakenings, for both teams. Written by the private server and the Garena relay."""
        if self.closing:
            return
        try:
            try:
                d = json.loads(self.morale_file().read_text(encoding="utf-8"))
                teams = d["teams"]
            except (OSError, ValueError, KeyError, TypeError):
                d, teams = None, None
            if not teams or len(teams) < 2:
                text, color = i18n.tr("Moral: noch kein Match"), GREY
            else:
                mx = d.get("max", 120)
                def side(name, t):
                    return (f"{i18n.tr(name)}: {t.get('now', 0)}/{mx}   {i18n.tr('gesammelt')} {t.get('gained', 0)}"
                            f"   {i18n.tr('Erwachen')} {t.get('awaken', 0)}x")
                head = (i18n.tr("Moral – Ballwechsel") + f" {d.get('rally', 0)}" if d.get("active")
                        else i18n.tr("Moral – letztes Match"))
                text = "\n".join((head, side("Du", teams[0]), side("Gegner", teams[1])))
                color = "#f1c40f" if d.get("active") else GREY
            if self.morale_label.cget("text") != text:
                self.morale_label.configure(text=text, fg=color)
        except tk.TclError:
            return
        except Exception:
            pass
        self.root.after(1000, self.poll_morale)

    def ccai_file(self) -> Path:
        return self.base / "server" / "accounts" / "cc_ai.json"  # server/ccai.py SWITCH

    def ccai_on(self) -> bool:
        try:
            return json.loads(self.ccai_file().read_text(encoding="utf-8")).get("on") is True
        except (OSError, ValueError, AttributeError):
            return False

    def ccai_usable(self) -> bool:
        """Private server or Garena (via relay); not on other people's servers."""
        return not self.remote()

    def show_ccai(self):
        usable, on = self.ccai_usable(), self.ccai_on()
        text = "CC-KI: an" if on and usable else "CC-KI: aus" if usable else "CC-KI: nur lokal"
        self.ccai_btn.configure(text=i18n.tr(text), state="normal" if usable else "disabled",
                                bg="#2e7d32" if on and usable else "#0f3460")
        garena = usable and self.settings["mode"] == "garena"
        running = garena and self.ccauto_on()
        self.ccauto_btn.configure(text=i18n.tr("CC-Auto: Stop" if running else "CC-Auto: Start"),
                                  state="normal" if garena else "disabled",
                                  bg="#b03a2e" if running else "#0f3460")

        stopped = self.timer_stopped()
        self.timer_btn.configure(text=i18n.tr("Timer: steht" if stopped else "Timer: läuft"),
                                 state="normal" if usable else "disabled",
                                 bg="#b03a2e" if stopped else "#0f3460")
        self.end_btn.configure(text=i18n.tr("Run beenden"),
                               state="normal" if garena else "disabled", bg="#0f3460")

    def timer_file(self) -> Path:
        return self.base / "server" / "accounts" / "cc_timer.json"  # server/garena_relay.py TIMER_SWITCH

    def timer_stopped(self) -> bool:
        try:
            return json.loads(self.timer_file().read_text(encoding="utf-8")).get("stop") is True
        except (OSError, ValueError, AttributeError):
            return False

    def timer_clicked(self):
        if not self.ccai_usable():
            return
        stop = not self.timer_stopped()
        try:
            self.timer_file().parent.mkdir(parents=True, exist_ok=True)
            self.timer_file().write_text(json.dumps({"stop": stop}), encoding="utf-8")
        except OSError as e:
            self.log(f"Timer: {e}")
            return
        # the relay plays the AI's choices itself while the timer is stopped (server/garena_relay.py); CC-KI on the
        # private server would play them inside the server and show the client no windows
        self.log("Timer: steht ab dem nächsten Fenster (Club Contest, über das Relay)." if stop
                 else "Timer: läuft wieder normal ab dem nächsten Match.")
        if stop and self.ccai_on() and self.settings["mode"] != "garena":
            self.log("Hinweis: Mit CC-KI an spielt der Server die Wahlen selbst und zeigt keine Fenster – "
                     "für den stehenden Timer CC-KI ausschalten.")
        self.show_ccai()
        if self.settings["mode"] == "garena":
            relay_up = (self.server_proc is not None and self.server_proc.poll() is None) or port_in_use(GAME_PORT)
            if (self.ccai_on() or stop) and not relay_up:
                self.job(self._ccai_garena_switch)  # relay + redirect must come up first -> the game reconnects once
            elif relay_up:
                self.log("Kein Neustart nötig – das Relay liest den Timer beim nächsten Match neu.")
        elif not self.remote():
            self.job(self.switch_server_job)  # the relay goes in front of the server, or away again

    def end_file(self) -> Path:
        return self.base / "server" / "accounts" / "cc_end.json"  # server/garena_relay.py END_SWITCH

    def status_file(self) -> Path:
        return self.base / "server" / "accounts" / "cc_status.json"  # server/garena_relay.py STATUS_FILE

    def relay_running(self) -> bool:
        return (self.server_proc is not None and self.server_proc.poll() is None) or port_in_use(GAME_PORT)

    def relay_status(self):
        """The relay's live CC status dict (see garena_relay.write_status), or None if missing/stale (>15 s)."""
        try:
            d = json.loads(self.status_file().read_text(encoding="utf-8"))
            if (time.time() - float(d.get("ts", 0))) < 15:
                return d
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        return None

    def relay_match_active(self) -> bool:
        """True if the relay reports a live timed CC match (fresh status, see garena_relay.write_status)."""
        d = self.relay_status()
        return bool(d and d.get("active") is True)

    def end_run_clicked(self):
        """Tell the relay to send the club-contest result now instead of waiting for the silence timeout."""
        if self.settings.get("mode") != "garena" or not self.ccai_usable():
            return
        if not self.relay_running():
            self.log("Run beenden: Das Relay läuft gerade nicht.")
            return
        # A relay-forced result only counts once the run was played far enough; Garena rejects a too-early end
        # with "Matchdaten-Fehler 5" (error 1147). Capture 2026-12-06: rejected at <=31 serves+ults, counted at
        # >=48. Warn (not block) below this so no run is wasted on a 1147. Heuristic threshold, easy to retune.
        MIN_ACTIONS = 45
        st = self.relay_status()
        if st and st.get("active") is True:
            try:
                acts = int(st.get("actions") or 0)
            except (TypeError, ValueError):
                acts = 0
            if acts < MIN_ACTIONS:
                from tkinter import messagebox
                if not messagebox.askyesno(
                        "Haikyuu Fly High",
                        f"Dieser Run hat erst {acts} Aktionen (Serves + Ultis). Erfahrungsgemäß zählt ein per "
                        f"Knopf beendeter Run erst ab ~{MIN_ACTIONS} – darunter lehnt Garena oft mit "
                        f"„Matchdaten-Fehler 5“ ab. Trotzdem jetzt beenden?",
                        parent=self.root):
                    self.log(f"Run beenden abgebrochen – nur {acts} Aktionen (zu kurz, zählt evtl. nicht).")
                    return
        try:
            self.end_file().parent.mkdir(parents=True, exist_ok=True)
            self.end_file().write_text(json.dumps({"end": True}), encoding="utf-8")
        except OSError as e:
            self.log(f"Run beenden: {e}")
            return
        if st and st.get("active") is True:
            self.log("Run beenden: Ergebnis wird sofort gesendet (kein Warten auf die Stille-Erkennung).")
        else:
            self.log("Run beenden gesendet – falls gerade kein Match läuft, passiert nichts.")

    def graceful_end_run(self):
        """End the current timed match via the relay and wait until it reports done (used by on_close)."""
        try:
            self.end_file().parent.mkdir(parents=True, exist_ok=True)
            self.end_file().write_text(json.dumps({"end": True}), encoding="utf-8")
        except OSError as e:
            self.log(f"Run beenden: {e}")
            return
        self.log("Beende laufenden Run und sende das Ergebnis ...")
        deadline = time.time() + 12
        while time.time() < deadline:
            try:
                self.root.update()
            except tk.TclError:
                return
            time.sleep(0.3)
            if not self.relay_match_active():
                self.log("Run beendet – Ergebnis gesendet.")
                time.sleep(1.0)
                return
        self.log("Zeitüberschreitung beim Beenden – schließe trotzdem.")

    def ccauto_file(self) -> Path:
        return self.base / "server" / "accounts" / "cc_auto.json"  # server/ccai.py AUTO_SWITCH

    def ccauto_on(self) -> bool:
        try:
            return json.loads(self.ccauto_file().read_text(encoding="utf-8")).get("on") is True
        except (OSError, ValueError, AttributeError):
            return False

    def ccauto_clicked(self):
        if not self.ccai_usable() or self.settings["mode"] != "garena":
            return
        on = not self.ccauto_on()
        try:
            self.ccauto_file().parent.mkdir(parents=True, exist_ok=True)
            self.ccauto_file().write_text(json.dumps({"on": on}), encoding="utf-8")
        except OSError as e:
            self.log(f"CC-Auto: {e}")
            return
        if on and not self.ccai_on():
            self.ccai_clicked()  # the relay has to run
        if on:
            self.start_ccauto()
        else:
            self.job(self.stop_ccauto)
        self.log("CC-Auto gestartet: Team aufstellen, Club-Contest-Runden spielen und neu starten." if on
                 else "CC-Auto gestoppt: KI hört sofort auf, das laufende Match spielst du selbst weiter.")
        self.show_ccai()

    def bot_dir(self) -> Path:
        """The HFH-Bot (screen reading and tapping, own Python environment with the text recognition)."""
        return Path(self.settings.get("hfh_bot") or Path.home() / "Downloads" / "HFH-Bot" / "HFH-Bot")

    def start_ccauto(self):
        """server/ccauto.py in the HFH-Bot's Python: navigates the menus, the relay plays the matches."""
        if self.ccauto_proc and self.ccauto_proc.poll() is None:
            return
        py = self.bot_dir() / ".venv" / "Scripts" / "python.exe"
        if not py.exists() or not self.serial:
            self.log(f"CC-Auto: HFH-Bot nicht gefunden ({py})" if not py.exists()
                     else "CC-Auto: kein Emulator verbunden.")
            try:
                self.ccauto_file().write_text(json.dumps({"on": False}), encoding="utf-8")
            except OSError:
                pass
            return
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        self.ccauto_proc = subprocess.Popen(
            [str(py), str(self.base / "server" / "ccauto.py"), "--serial", self.serial, "--bot", str(self.bot_dir())],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=str(self.bot_dir()),
            creationflags=NO_WINDOW)
        threading.Thread(target=self.stream, args=(self.ccauto_proc, "CC-Auto"), daemon=True).start()

    def stop_ccauto(self):
        """The run stops by itself once cc_auto.json is off; after 20 s it is ended."""
        proc = self.ccauto_proc
        for _ in range(40):
            if not proc or proc.poll() is not None:
                break
            time.sleep(0.5)
        self.stop_proc(proc)
        self.ccauto_proc = None
        self.ui(self.show_ccai)

    def ccai_clicked(self):
        if not self.ccai_usable():
            return
        on = not self.ccai_on()
        try:
            self.ccai_file().parent.mkdir(parents=True, exist_ok=True)
            self.ccai_file().write_text(json.dumps({"on": on}), encoding="utf-8")
        except OSError as e:
            self.log(f"CC-KI: {e}")
            return
        if self.settings["mode"] == "garena":
            self.log("CC-KI an: Garena-Relay wird gestartet." if on
                     else "CC-KI aus: Relay wird gestoppt, Spiel verbindet direkt mit Garena.")
            self.show_ccai()
            self.job(self._ccai_garena_switch)
            return
        self.log("CC-KI an: gilt ab dem nächsten Club-Contest-Match, auf allen verbundenen Emulatoren." if on
                 else "CC-KI aus: gilt ab dem nächsten Club-Contest-Match.")
        self.show_ccai()

    def _ccai_garena_switch(self):
        """Stop/start the relay and update the iptables redirect when CC-KI or the timer switch changes in garena
        mode. The relay and the redirect are needed as soon as CC-KI or the stopped timer is on; start_processes and
        set_redirect read both switches, so passing the actual mode is enough."""
        self.stop_server()
        self.server_proc = None
        for _ in range(20):
            if not port_in_use(GAME_PORT):
                break
            time.sleep(0.25)
        self.start_processes()
        if self.ld is not None and self.serial is not None:
            if not self.setup_network():
                return
            self.set_redirect(self.settings["mode"])
            if self.game_running():
                self.start_game(restart=True)

    def open_admin(self):
        if self.admin_window and self.admin_window.win.winfo_exists():
            self.admin_window.win.lift()
            return
        from admin_mode import AdminWindow
        self.admin_window = AdminWindow(self)

    def remote(self):
        """(host, port) of the shared server, None = local server."""
        try:
            return parse_server(self.settings.get("server", ""))
        except ValueError:
            return None

    def server_clicked(self):
        text = self.server_var.get().strip()
        try:
            parse_server(text)
        except ValueError as e:
            self.log(str(e))
            return
        if text == self.settings.get("server", ""):
            return
        self.settings["server"] = text
        save_settings(self.settings)
        self.log(f"Server: {text} (Multiplayer)" if text else "Server: lokal")
        self.show_mode()
        # Admin Mode is for the local server only (a multiplayer server disables it anyway)
        self.admin_available = not text
        self.job(self.switch_server_job)

    def switch_server_job(self):
        """Replace our server/relay process and restart the game so it connects anew."""
        self.stop_server()
        self.server_proc = None
        for _ in range(20):  # wait until our process released the port
            if not port_in_use(GAME_PORT):
                break
            time.sleep(0.25)
        self.start_processes()
        if self.ld is not None and self.serial is not None and self.game_running():
            self.start_game(restart=True)

    def start_timer_relay(self, env: dict):
        """Private server with "Timer: steht": the server on BACKEND_PORT, the Garena relay in front of it on the
        game port (server/garena_relay.py RELAY_TARGET); the relay sends the AI's choices as own requests."""
        if port_in_use(BACKEND_PORT):
            self.log(f"Timer: Port {BACKEND_PORT} ist schon belegt – nutze den laufenden Server dahinter.")
        else:
            self.backend_proc = subprocess.Popen(
                child_cmd("--run-server", "--base", str(self.base)),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=dict(env, HFH_PORT=str(BACKEND_PORT)),
                creationflags=NO_WINDOW)
            threading.Thread(target=self.stream, args=(self.backend_proc, "Server"), daemon=True).start()
            if not self.wait_port(BACKEND_PORT, self.backend_proc, 60):
                self.set_status("server", "Fehler", BAD)
                self.log("Game-Server ist nicht gestartet (siehe Log).")
                return
        self.server_proc = subprocess.Popen(
            child_cmd("--run-garena-relay", "--listen", str(GAME_PORT), "--base", str(self.base)),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=dict(env, RELAY_TARGET=f"127.0.0.1:{BACKEND_PORT}"), creationflags=NO_WINDOW)
        threading.Thread(target=self.stream, args=(self.server_proc, "Timer-Relay"), daemon=True).start()
        if self.wait_port(GAME_PORT, self.server_proc, 15):
            self.set_status("server", f"läuft (Timer steht, Port {BACKEND_PORT})", OK)
            self.log(f"Game-Server mit Timer-Relay gestartet (Mitschnitt: captures/private_relay).")
        else:
            self.set_status("server", "Relay-Fehler", BAD)
            self.log("Timer-Relay ist nicht gestartet (siehe Log).")

    def stop_server(self):
        """Our server/relay process, and behind the relay the private server of "Timer: steht"."""
        self.stop_proc(self.server_proc)
        self.stop_proc(self.backend_proc)
        self.backend_proc = None

    @staticmethod
    def stop_proc(proc):
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()

    def show_edition(self):
        current = self.settings.get("edition", "global")

        def apply():
            for name, b in self.edition_btns.items():
                b.configure(relief="sunken" if name == current else "flat",
                            bg="#c97a00" if name == current else "#0f3460")
        self.ui(apply)

    def switch_edition(self, name):
        """Global / JP: store it (launcher settings and server/edition.json), restart server and proxy,
        restart the game so it fetches the matching client files."""
        if name == self.settings.get("edition", "global"):
            return
        if name == "jp":
            addon, files = jp_patch(self.base, self.settings)
            missing = []
            if not self.remote() and not jp_data_ready(self.base):
                missing.append(f"JP-Inhalte ({JP_PACKAGE}.zip neben dem Launcher-Ordner entpacken)")
            if addon is None:
                missing.append("Proxy-Zusatz patch_proxy.py (patch/ oder Einstellung jp_patch_proxy)")
            elif files is None:
                missing.append(f"gepatchte Client-Dateien ({JP_PACKAGE}.zip neben dem Launcher-Ordner entpacken)")
            if missing:
                self.log("JP geht noch nicht, es fehlt: " + "; ".join(missing))
                return
        self.settings["edition"] = name
        save_settings(self.settings)
        try:
            (self.base / "server" / "edition.json").write_text(json.dumps({"edition": name}), encoding="utf-8")
        except OSError as e:
            self.log(f"server/edition.json nicht geschrieben: {e}")
        self.show_edition()
        note = " – Online-Server: JP läuft dort auf Port +1" if self.remote() else ""
        self.log(f"Inhalte: {EDITIONS[name]}{note}")
        self.job(self.switch_edition_job)

    def switch_edition_job(self):
        """Replace our server (local only) and proxy, then restart the game."""
        self.stop_proc(self.mitm_proc)
        self.mitm_proc = None
        self.stop_server()  # own server, or the relay (online: JP is another port)
        self.server_proc = None
        for _ in range(20):
            if not port_in_use(PROXY_PORT) and not port_in_use(GAME_PORT):
                break
            time.sleep(0.25)
        self.start_processes()
        if self.ld is not None and self.serial is not None and self.game_running():
            self.start_game(restart=True)

    def restart_game_clicked(self):
        self.job(self.restart_game_job)

    def switch_mode(self, mode):
        self.settings["mode"] = mode
        save_settings(self.settings)
        self.show_mode()
        self.log(f"Modus gewechselt: {MODES[mode]}")
        self.job(self.apply_mode_job)

    # --- processes ---------------------------------------------------------------

    def start_processes(self):
        """Start server and proxy unless already running (ours or someone else's)."""
        if self.server_proc and self.server_proc.poll() is None and \
                self.mitm_proc and self.mitm_proc.poll() is None:
            return
        env = dict(os.environ, HFH_SETTINGS=str(SETTINGS_FILE), PYTHONUNBUFFERED="1",
                   PYTHONIOENCODING="utf-8", HFH_EDITION=self.settings.get("edition", "global"))
        jp_root = jp_gamedata(self.base)
        if jp_root is not None:  # e.g. the JP add-on next to the package: tell the server (server/edition.py)
            env["HFH_GAMEDATA_JP"] = str(jp_root)
        remote = self.remote()
        if self.server_proc and self.server_proc.poll() is None:
            pass  # ours (server or relay) is still running
        elif port_in_use(GAME_PORT):
            self.log(f"Port {GAME_PORT} ist schon belegt – nutze den laufenden Server."
                     + (" Für den Online-Server zuerst den anderen Server beenden." if remote else ""))
            self.set_status("server", "läuft (extern)", WARN if remote else OK)
        elif self.settings["mode"] == "garena" and (self.ccai_on() or self.timer_stopped()):
            self.server_proc = subprocess.Popen(
                child_cmd("--run-garena-relay", "--base", str(self.base)),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=dict(env, RELAY_PROXY_PORT=str(PROXY_PORT),
                         **({"RELAY_ADB": str(self.ld.adb_exe), "RELAY_SERIAL": self.serial}
                            if self.ld is not None and self.serial else {})),
                creationflags=NO_WINDOW)
            threading.Thread(target=self.stream, args=(self.server_proc, "Garena-Relay"),
                             daemon=True).start()
            if self.wait_port(GAME_PORT, self.server_proc, 15):
                self.set_status("server", "Garena-Relay", OK)
                self.log("Garena-Relay gestartet.")
            else:
                self.set_status("server", "Relay-Fehler", BAD)
                self.log("Garena-Relay ist nicht gestartet (siehe Log).")
        elif not remote and self.settings["mode"] != "garena" and self.timer_stopped():
            self.start_timer_relay(env)
        elif remote:
            host, port = remote
            if self.settings.get("edition") == "jp":  # online: the JP server runs on the next port
                port += 1
            if reachable(host, port):
                self.log(f"Online-Server {host}:{port} erreichbar.")
            else:
                self.log(f"Online-Server {host}:{port} ist nicht erreichbar (läuft er? Port offen?).")
            self.server_proc = subprocess.Popen(
                child_cmd("--run-relay", f"{host}:{port}", "--base", str(self.base)),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                creationflags=NO_WINDOW)
            threading.Thread(target=self.stream, args=(self.server_proc, "Relay"),
                             daemon=True).start()
            if self.wait_port(GAME_PORT, self.server_proc, 15):
                self.set_status("server", f"online: {host}", OK)
            else:
                self.set_status("server", "Relay-Fehler", BAD)
                self.log("Relay ist nicht gestartet (siehe Log).")
        elif not (self.base / "server" / "server.py").exists():
            self.log(f"server/server.py nicht gefunden in {self.base}")
            self.set_status("server", "fehlt", BAD)
        else:
            self.server_proc = subprocess.Popen(
                child_cmd("--run-server", "--base", str(self.base)),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                creationflags=NO_WINDOW)
            threading.Thread(target=self.stream, args=(self.server_proc, "Server"),
                             daemon=True).start()
            if self.wait_port(GAME_PORT, self.server_proc, 60):
                self.set_status("server", f"läuft (Port {GAME_PORT})", OK)
                self.log("Game-Server gestartet.")
            else:
                self.set_status("server", "Fehler", BAD)
                self.log("Game-Server ist nicht gestartet (siehe Log).")

        if port_in_use(PROXY_PORT):
            self.log(f"Port {PROXY_PORT} ist schon belegt – nutze den laufenden Proxy.")
            self.set_status("proxy", "läuft (extern)", OK)
        else:
            script = self.base / "patch" / "mitm_redirect.py"
            extra = []
            if self.settings.get("edition") == "jp":
                addon, files = jp_patch(self.base, self.settings)
                if addon and files:
                    extra = ["-s", str(addon)]
                    env["HFH_PATCH_DIR"] = str(files)
                    self.log(f"Proxy mit JP-Client-Dateien aus {files}.")
                else:
                    self.log("JP: Proxy-Zusatz oder Client-Dateien fehlen – Proxy ohne JP-Dateien.")
            self.mitm_proc = subprocess.Popen(
                child_cmd("--run-mitm", "-s", str(script), *extra, "--mode", f"regular@{PROXY_PORT}",
                          "--set", "ssl_insecure=true", "--set", "termlog_verbosity=warn"),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                creationflags=NO_WINDOW)
            threading.Thread(target=self.stream, args=(self.mitm_proc, "Proxy"),
                             daemon=True).start()
            if self.wait_port(PROXY_PORT, self.mitm_proc, 60):
                self.set_status("proxy", f"läuft (Port {PROXY_PORT})", OK)
                self.log("Proxy gestartet.")
            else:
                self.set_status("proxy", "Fehler", BAD)
                self.log("Proxy ist nicht gestartet (siehe Log).")

    @staticmethod
    def wait_port(port, proc, timeout):
        end = time.time() + timeout
        while time.time() < end:
            if port_in_use(port):
                return True
            if proc.poll() is not None:
                return False
            time.sleep(0.3)
        return False

    def stream(self, proc, name):
        try:
            for line in iter(proc.stdout.readline, b""):
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    self.log(f"[{name}] {text}")
        except Exception:
            pass

    # --- emulator ----------------------------------------------------------------

    def adb(self, *args, timeout=15):
        return run([self.ld.adb_exe, "-s", self.serial, *args], timeout=timeout)

    def su(self, script, timeout=20):
        return self.adb("shell", f"su -c '{script}'", timeout=timeout)

    def ensure_emulator(self):
        folder, index = self.selected_emulator()
        if folder is None:
            self.log("Kein LDPlayer gefunden. Bitte LDPlayer 9 oder 14 installieren "
                     "(Knopf „LDPlayer laden“), Haikyuu Fly High darin installieren, dann „Verbinden“.")
            self.set_status("emu", "nicht gefunden", BAD)
            self.ui(lambda: self.ldplayer_btn.pack(side="left", padx=(6, 0)))
            return False
        self.ld = LDPlayer(folder)
        self.serial = f"emulator-{5554 + 2 * index}"
        self.settings.update(ldplayer=str(folder), index=index)
        save_settings(self.settings)

        if self.ld.is_running(index) and self.ld.adb_enabled(index) is False and not self.adb_answers():
            # fresh LDPlayer: "ADB debugging" is off, adb would never see the instance (endless "connecting")
            if not self.ask_main("In LDPlayer ist „ADB-Debugging“ aus. Ohne das kann sich der Launcher nicht mit "
                                 "dem Emulator verbinden.\n\nSoll der Launcher LDPlayer kurz beenden, ADB-Debugging "
                                 "einschalten und neu starten?"):
                self.log("ADB-Debugging ist aus. In LDPlayer: Einstellungen → Sonstiges → ADB-Debugging: "
                         "Lokale Verbindung öffnen, dann LDPlayer neu starten und „Verbinden“.")
                self.set_status("emu", "ADB aus", BAD)
                return False
            self.log("Schalte ADB-Debugging ein und starte LDPlayer neu ...")
            self.ld.quit(index)
            for _ in range(30):
                if not self.ld.is_running(index):
                    break
                time.sleep(1)
            time.sleep(2)  # LDPlayer writes its config while closing
        if not self.ld.is_running(index):
            self.log(f"Starte LDPlayer ({folder.name}, Instanz #{index}) ...")
            self.set_status("emu", "startet ...", WARN)
            self.ld.enable_root(index)  # only possible while stopped; needed for iptables
            if self.ld.enable_adb(index):
                self.log("ADB-Debugging in LDPlayer eingeschaltet.")
            self.ld.launch(index)
        else:
            self.set_status("emu", "verbinde ...", WARN)

        if not self.wait_boot(index):
            return False
        self.log(f"Emulator verbunden ({self.serial}).")

        ok, out = self.su("id")
        if "uid=0" not in out:
            if self.ask_main("LDPlayer hat keine Root-Berechtigung, die der Launcher für die Umleitung "
                             "braucht.\n\nSoll der Launcher LDPlayer kurz beenden, Root einschalten und "
                             "neu starten?"):
                self.log("Schalte Root ein und starte LDPlayer neu ...")
                self.set_status("emu", "Neustart (Root) ...", WARN)
                self.ld.quit(index)
                for _ in range(30):
                    if not self.ld.is_running(index):
                        break
                    time.sleep(1)
                self.ld.enable_root(index)
                self.ld.launch(index)
                if not self.wait_boot(index):
                    return False
                ok, out = self.su("id")
            if "uid=0" not in out:
                self.log("Kein Root im Emulator. In LDPlayer: Einstellungen → Sonstiges → "
                         "Root-Berechtigung: An, dann LDPlayer neu starten.")
                self.set_status("emu", "kein Root", BAD)
                return False
            self.log("Root ist jetzt an.")

        ok, out = self.adb("shell", "pm", "path", GAME_PACKAGE)
        if "package:" not in out:
            self.log("Haikyuu Fly High ist in diesem Emulator nicht installiert.")
            self.set_status("game", "nicht installiert", BAD)
            path = self.ask_file_main(
                "Haikyuu Fly High ist in diesem LDPlayer nicht installiert.\n\n"
                "Hast du die Spieldatei (.apk, .xapk, .apks oder .apkm)? Dann wähle sie im nächsten "
                "Fenster aus, der Launcher installiert sie.")
            if not path or not self.install_game(Path(path)):
                return False
        return True

    def ask_file_main(self, question: str) -> str | None:
        """Yes/no, then a file dialog - on the Tk thread, from a worker thread."""
        from tkinter import filedialog, messagebox
        result, done = [None], threading.Event()

        def ask():
            try:
                if messagebox.askyesno("Haikyuu Fly High", question, parent=self.root):
                    result[0] = filedialog.askopenfilename(
                        parent=self.root, title="Haikyuu Fly High",
                        filetypes=[("APK / XAPK", "*.apk *.xapk *.apks *.apkm"), ("*", "*.*")]) or None
            finally:
                done.set()
        self.ui(ask)
        done.wait()
        return result[0]

    def install_game(self, path: Path) -> bool:
        """Install a single .apk or a split package (.xapk/.apks/.apkm: zip of apks, maybe obb)."""
        import tempfile
        import zipfile
        self.set_status("game", "installiere ...", WARN)
        work = None
        try:
            if path.suffix.lower() == ".apk":
                apks, obb = [path], None
            else:
                work = Path(tempfile.mkdtemp(prefix="hfh-apk-"))
                self.log(f"Entpacke {path.name} ...")
                with zipfile.ZipFile(path) as z:
                    z.extractall(work)
                apks = sorted(work.rglob("*.apk"), key=lambda a: (a.name != "base.apk", a.name))
                obb = next((d for d in work.rglob("obb") if d.is_dir()), None)
            if not apks:
                self.log(f"{path.name} enthält keine APK.")
                return False
            self.log(f"Installiere Haikyuu Fly High ({len(apks)} Teil(e)) – das dauert ein paar Minuten ...")
            cmd = ["install"] if len(apks) == 1 else ["install-multiple"]
            ok, out = self.adb(*cmd, "-r", *map(str, apks), timeout=1800)
            if not ok or "Success" not in out:
                self.log(f"Installation fehlgeschlagen: {out[-300:]}")
                self.set_status("game", "Fehler", BAD)
                return False
            if obb is not None:
                for pkg_dir in obb.iterdir():
                    self.adb("push", str(pkg_dir), "/sdcard/Android/obb/", timeout=1800)
            self.log("Haikyuu Fly High installiert.")
            self.set_status("game", "installiert", OK)
            return True
        except Exception as e:
            self.log(f"Installation fehlgeschlagen: {e}")
            self.set_status("game", "Fehler", BAD)
            return False
        finally:
            if work is not None:
                import shutil
                shutil.rmtree(work, ignore_errors=True)

    def adb_answers(self) -> bool:
        """Quick check: does the running instance answer over adb right now?"""
        run([self.ld.adb_exe, "start-server"], timeout=30)
        ok, out = self.adb("shell", "echo", "ok", timeout=8)
        return ok and "ok" in out

    def wait_boot(self, index) -> bool:
        run([self.ld.adb_exe, "start-server"], timeout=30)
        start = time.time()
        end = start + 240
        hinted = False
        while time.time() < end:
            if not hinted and time.time() - start > 60:
                hinted = True
                self.log("Warte noch auf den Emulator ... Falls das so bleibt: in LDPlayer Einstellungen → Sonstiges → "
                         "ADB-Debugging: Lokale Verbindung öffnen, LDPlayer neu starten, dann „Verbinden“.")
            ok, out = self.adb("shell", "getprop", "sys.boot_completed", timeout=10)
            if ok and out.strip() == "1":
                return True
            if not ok and "not found" in out:
                # after a restart adb may list the instance only by its TCP address
                addr = f"127.0.0.1:{5555 + 2 * index}"
                ok2, out2 = run([self.ld.adb_exe, "connect", addr], timeout=10)
                if "connected" in out2:
                    self.serial = addr
            time.sleep(3)
        self.log("Emulator antwortet nicht über adb.")
        self.set_status("emu", "keine Verbindung", BAD)
        return False

    def ask_main(self, question: str) -> bool:
        """Yes/no dialog from a worker thread (runs on the Tk thread, waits for the answer)."""
        from tkinter import messagebox
        answer, done = [False], threading.Event()

        def ask():
            try:
                answer[0] = messagebox.askyesno("Haikyuu Fly High", question, parent=self.root)
            finally:
                done.set()
        self.ui(ask)
        done.wait()
        return answer[0]

    def setup_network(self):
        """adb reverse, CA certificate and HTTP proxy (needed in both modes)."""
        if not port_in_use(PROXY_PORT):
            # no proxy on the PC: an emulator proxy pointing at it would cut the game off the internet
            # ("Login failed" on the official Garena server), so make sure none is set
            self.adb("shell", "settings", "put", "global", "http_proxy", ":0", timeout=5)
            self.log(f"Proxy (Port {PROXY_PORT}) läuft nicht – Emulator-Proxy entfernt, damit der Login geht.")
            if self.settings.get("mode") == "garena" and not (self.ccai_on() or self.timer_stopped()):
                self.set_status("emu", "verbunden (ohne Proxy)", WARN)
                return True  # official Garena needs neither proxy nor redirect
            self.set_status("emu", "Proxy fehlt", BAD)
            return False
        for port in (GAME_PORT, PROXY_PORT):
            ok, out = self.adb("reverse", f"tcp:{port}", f"tcp:{port}")
            if not ok:
                self.log(f"adb reverse tcp:{port} fehlgeschlagen: {out}")
                return False
        if not self.install_ca_cert():
            self.set_status("emu", "Zertifikat-Fehler", BAD)
            return False
        ok, out = self.adb("shell", "settings", "put", "global", "http_proxy",
                           f"127.0.0.1:{PROXY_PORT}")
        if not ok:
            self.log(f"Proxy im Emulator setzen fehlgeschlagen: {out}")
            return False
        self.set_status("emu", "verbunden", OK)
        return True

    def install_ca_cert(self):
        """Mount the mitmproxy CA into the emulator's system cert stores (lost on reboot)."""
        pem = Path.home() / ".mitmproxy" / "mitmproxy-ca-cert.pem"
        for _ in range(60):  # mitmproxy creates it on first start
            if pem.exists():
                break
            time.sleep(0.5)
        else:
            self.log("mitmproxy-Zertifikat fehlt (Proxy läuft nicht?).")
            return False
        import hashlib
        from cryptography import x509
        cert = x509.load_pem_x509_certificate(pem.read_bytes())
        digest = hashlib.md5(cert.subject.public_bytes()).digest()
        name = f"{int.from_bytes(digest[:4], 'little'):08x}.0"

        sys_dir = "/system/etc/security/cacerts"
        ok, out = self.adb("shell", f"ls {sys_dir}/{name}")
        if ok and name in out:
            return True
        ok, out = self.adb("push", str(pem), "/data/local/tmp/hfh-ca.pem")
        if not ok:
            self.log(f"Zertifikat-Upload fehlgeschlagen: {out}")
            return False
        tmp_dir = "/data/local/tmp/cacerts"
        script = (
            f"mkdir -p {tmp_dir} && cp {sys_dir}/* {tmp_dir}/ && "
            f"cp /data/local/tmp/hfh-ca.pem {tmp_dir}/{name} && chmod 644 {tmp_dir}/* && "
            f"mount -o bind {tmp_dir} {sys_dir} && "
            f"(mount -o bind {tmp_dir} /apex/com.android.conscrypt/cacerts 2>/dev/null; true)"
        )
        ok, out = self.su(script)
        if ok:
            self.log(f"Proxy-Zertifikat im Emulator aktiv ({name}).")
        else:
            self.log(f"Zertifikat-Mount fehlgeschlagen: {out}")
        return ok

    def emulator_mode(self):
        """'private' if the iptables redirect is set, else 'garena' (None = unknown)."""
        ok, out = self.su("iptables -t nat -S OUTPUT")
        if not ok:
            return None
        for line in out.splitlines():
            if f"--dport {IN_GAME_PORT}" in line and f"127.0.0.1:{GAME_PORT}" in line:
                return "private"
        return "garena"

    def set_redirect(self, mode):
        """Add (private/garena+CC-KI) or remove (garena) the iptables redirect. Returns True if changed."""
        before = self.emulator_mode()
        need_dnat = mode == "private" or (mode == "garena" and (self.ccai_on() or self.timer_stopped()))
        if need_dnat:
            if before != "private":
                self.remove_redirects()
                ok, out = self.su(f"iptables -t nat -A {IPTABLES_RULE}")
                if not ok:
                    self.log(f"iptables fehlgeschlagen: {out}")
        else:
            self.remove_redirects()
        after = self.emulator_mode()
        self.show_mode(after)
        expected = "private" if need_dnat else "garena"
        if after == expected:
            self.log("Umleitung auf den Private Server aktiv." if mode == "private"
                     else "Relay aktiv – Umleitung bleibt." if need_dnat
                     else "Umleitung entfernt – das Spiel verbindet sich mit Garena.")
        return before != after

    def remove_redirects(self):
        """Delete every DNAT rule for the game port."""
        ok, out = self.su("iptables -t nat -S OUTPUT")
        for line in out.splitlines():
            if f"--dport {IN_GAME_PORT}" in line and "DNAT" in line and line.startswith("-A "):
                self.su("iptables -t nat -D " + line[3:])

    def game_running(self):
        ok, out = self.adb("shell", "pidof", GAME_PACKAGE)
        return ok and out.strip() != ""

    def start_game(self, restart):
        if restart:
            self.adb("shell", "am", "force-stop", GAME_PACKAGE)
            time.sleep(1)
        ok, out = self.adb("shell", "am", "start", "-n", GAME_ACTIVITY)
        if ok and "Error" not in out:
            self.log("Spiel neu gestartet." if restart else "Spiel gestartet.")
            self.set_status("game", "läuft", OK)
        else:
            self.log(f"Spiel starten fehlgeschlagen: {out}")
            self.set_status("game", "Fehler", BAD)

    # --- jobs ----------------------------------------------------------------------

    def full_start(self):
        self.start_processes()
        if not self.ensure_emulator() or not self.setup_network():
            return
        changed = self.set_redirect(self.settings["mode"])
        running = self.game_running()
        self.start_game(restart=running and changed)
        if running and not changed:
            self.log("Spiel lief schon im richtigen Modus.")
        self.log(f"Fertig – viel Spaß! ({MODES[self.settings['mode']]})")

    def apply_mode_job(self):
        if self.ld is None or self.serial is None:
            return self.full_start()
        if self.ccai_on() or self.timer_stopped():
            self.stop_server()
            self.server_proc = None
            for _ in range(20):
                if not port_in_use(GAME_PORT):
                    break
                time.sleep(0.25)
            self.start_processes()
        if not self.setup_network():
            return
        self.set_redirect(self.settings["mode"])
        self.start_game(restart=True)

    def restart_game_job(self):
        if self.ld is None or self.serial is None:
            return self.full_start()
        self.start_game(restart=True)

    # --- shutdown --------------------------------------------------------------------

    def on_close(self):
        if getattr(self, "_closing", False):
            return
        self._closing = True
        # a frozen CC run may still be live -> offer to finish it cleanly (send the result) before closing;
        # otherwise closing kills the relay while the redirect stays and the running match is lost
        if self.settings.get("mode") == "garena" and self.relay_running() and self.relay_match_active():
            from tkinter import messagebox
            if messagebox.askyesno(
                    "Haikyuu Fly High",
                    "Ein Club-Contest-Run läuft noch (Timer steht). Soll ich ihn erst sauber beenden und das "
                    "Ergebnis absenden, bevor der Launcher schließt?",
                    parent=self.root):
                self.graceful_end_run()
        self.closing = True
        if self.ccauto_proc:
            try:
                self.ccauto_file().write_text(json.dumps({"on": False}), encoding="utf-8")
            except OSError:
                pass
        for proc in (self.mitm_proc, self.server_proc, self.backend_proc, self.ccauto_proc):
            self.stop_proc(proc)
        # kill anything still on our ports (a relay/proxy/backend reused from an earlier instance that
        # stop_proc above does not own, e.g. "Proxy: laeuft (extern)"), so nothing keeps running
        for port in (GAME_PORT, PROXY_PORT, BACKEND_PORT):
            self._kill_port(port)
        if self.ld is not None and self.serial:
            try:
                self.remove_redirects()  # no dead relay the emulator keeps redirecting to
            except Exception:
                pass
            # without our proxy a leftover proxy setting cuts the emulator off the internet
            self.adb("shell", "settings", "put", "global", "http_proxy", ":0", timeout=5)
        try:
            self.root.destroy()
        except Exception:
            pass
        os._exit(0)  # guarantee no stray thread or child keeps the process alive

    def _kill_port(self, port):
        """Terminate whatever still LISTENs on this TCP port (orphaned relay/proxy/backend), not ourselves."""
        try:
            out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                                 timeout=5, creationflags=NO_WINDOW).stdout
        except Exception:
            return
        mypid = str(os.getpid())
        pids = set()
        for line in out.splitlines():
            parts = line.split()
            # a listening socket has no remote peer (0.0.0.0:0 / [::]:0); match on that, not the
            # "LISTENING" state word, which is localized ("ABHOEREN" on German Windows) and would
            # never match there -> an orphaned relay/proxy/backend would keep running after close.
            if len(parts) >= 5 and parts[0] == "TCP" \
                    and parts[1].rsplit(":", 1)[-1] == str(port) \
                    and parts[2] in ("0.0.0.0:0", "[::]:0") and parts[-1].isdigit():
                if parts[-1] not in (mypid, "0"):
                    pids.add(parts[-1])
        for pid in pids:
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", pid],
                               capture_output=True, timeout=5, creationflags=NO_WINDOW)
            except Exception:
                pass

    # --- backups of the save games (server/accounts) -----------------------------------------

    def backup_dir(self) -> Path:
        return self.base / "backups"

    def make_backup(self, reason: str) -> Path | None:
        """Zip server/accounts to backups/accounts-<time>.zip; keeps the newest BACKUP_KEEP."""
        src = self.base / "server" / "accounts"
        if not src.exists() or not any(src.iterdir()):
            return None
        import zipfile
        out_dir = self.backup_dir()
        out_dir.mkdir(exist_ok=True)
        out = out_dir / f"accounts-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(src.rglob("*")):
                if f.is_file() and not f.name.endswith(".tmp"):
                    z.write(f, f.relative_to(src.parent))
        for old in sorted(out_dir.glob("accounts-*.zip"))[:-BACKUP_KEEP]:
            try:
                old.unlink()
            except OSError:
                pass
        self.log(f"Backup der Spielstände ({reason}): {out.name}")
        return out

    def backup_clicked(self):
        try:
            out = self.make_backup("von Hand")
        except Exception as e:
            self.log(f"Backup fehlgeschlagen: {e}")
            return
        if out is None:
            self.log("Keine Spielstände zum Sichern gefunden.")
            return
        try:
            os.startfile(str(self.backup_dir()))  # show the folder
        except Exception:
            pass

    # --- update check (zip packages only) ---------------------------------------------------

    def check_update(self):
        """Compare the package's version.json with the public repo; show a button if newer exists."""
        try:
            local = json.loads((Path(sys.executable).parent / "version.json").read_text(encoding="utf-8"))
        except Exception:
            return  # running from source or the own repo build: no update check
        if "--base" in sys.argv[1:]:
            return
        try:
            import urllib.request
            req = urllib.request.Request(f"https://api.github.com/repos/{UPDATE_REPO}/commits/main",
                                         headers={"User-Agent": "HFH-Launcher",
                                                  "Accept": "application/vnd.github+json"})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=8) as r:
                remote = json.loads(r.read().decode("utf-8"))
        except Exception:
            return  # offline or rate-limited: try again next start
        if remote.get("sha") and remote["sha"] != local.get("commit"):
            when = remote.get("commit", {}).get("committer", {}).get("date", "")[:10]
            self.log(f"Neue Version verfügbar ({when}) – Knopf „Update verfügbar“.")
            self.ui(lambda: self.update_btn.pack(pady=(0, 10)))

    def offer_shortcut(self):
        """First start of a zip package: offer a desktop shortcut (asked once)."""
        pkg = self.package_dir()
        if pkg is None or self.settings.get("shortcut_asked") or "--update-now" in sys.argv[1:] \
                or "--no-emulator" in sys.argv[1:]:
            return
        self.settings["shortcut_asked"] = True
        save_settings(self.settings)
        from tkinter import messagebox
        if not messagebox.askyesno("Haikyuu Fly High", "Verknüpfung „Haikyuu Fly High“ auf dem Desktop anlegen?",
                                   parent=self.root):
            return
        exe = pkg / "HFH-Launcher.exe"
        ps = ("$d=[Environment]::GetFolderPath('Desktop');"
              "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(\"$d\\Haikyuu Fly High.lnk\");"
              f"$s.TargetPath='{exe}';$s.WorkingDirectory='{pkg}';$s.IconLocation='{exe},0';"
              "$s.Description='Haikyuu Fly High - Launcher';$s.Save()")
        ok, out = run(["powershell", "-NoProfile", "-Command", ps], timeout=30)
        self.log("Desktop-Verknüpfung angelegt." if ok else f"Verknüpfung fehlgeschlagen: {out}")

    def open_update(self):
        from tkinter import messagebox
        if not self.package_dir():
            import webbrowser
            webbrowser.open(UPDATE_PAGE)
            return
        if messagebox.askyesno("Update", "Neue Version jetzt automatisch installieren?\n\n"
                               "Der Launcher lädt sie herunter (ca. 50 MB), beendet sich, ersetzt die "
                               "Programmdateien und startet neu. Deine Spielstände und Backups bleiben.",
                               parent=self.root):
            self.job(self.self_update)

    def package_dir(self) -> Path | None:
        """Folder of a zip package (frozen exe next to server/), None for source/own repo builds."""
        if not FROZEN or "--base" in sys.argv[1:]:
            return None
        d = Path(sys.executable).resolve().parent
        return d if (d / "server" / "server.py").exists() else None

    def self_update(self):
        """Download the matching release zip, then let a helper script swap the files after we exit."""
        import tempfile
        import urllib.request
        import zipfile
        pkg = self.package_dir()
        if pkg is None:
            return
        name = "HFH-FlyHigh-Admin" if (pkg / "server" / "admin.json").exists() else "HFH-FlyHigh"
        work = Path(tempfile.mkdtemp(prefix="hfh-update-"))
        zpath = work / f"{name}.zip"
        self.log(f"Lade {name}.zip ...")
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(UPDATE_ZIP.format(name=name), headers={"User-Agent": "HFH-Launcher"})
            with opener.open(req, timeout=60) as r, open(zpath, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                done, last = 0, 0
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if total and done * 10 // total > last:
                        last = done * 10 // total
                        self.log(f"  {done * 100 // total} %")
            with zipfile.ZipFile(zpath) as z:
                z.extractall(work)
        except Exception as e:
            self.log(f"Update fehlgeschlagen: {e}")
            return
        new = work / name
        if not (new / "HFH-Launcher.exe").exists():
            self.log("Update fehlgeschlagen: die Zip enthält keinen Launcher.")
            return
        try:
            self.make_backup("vor dem Update")
        except Exception:
            pass
        bat = work / "update.bat"
        bat.write_text("\r\n".join([
            "@echo off",
            "chcp 65001 >nul",
            ":wait",
            f'tasklist /fi "PID eq {os.getpid()}" | find "{os.getpid()}" >nul && (timeout /t 1 /nobreak >nul & goto wait)',
            "timeout /t 1 /nobreak >nul",
            # copy everything except the save games, backups and own settings
            f'robocopy "{new}" "{pkg}" /E /NFL /NDL /NJH /NJS /XD "{new / "server" / "accounts"}" "{new / "backups"}" >nul',
            f'start "" "{pkg / "HFH-Launcher.exe"}" ' + " ".join(
                f'"{a}"' for a in sys.argv[1:] if a != "--update-now"),
            f'rmdir /s /q "{work}"',
        ]) + "\r\n", encoding="utf-8")
        self.log("Update geladen – der Launcher startet gleich neu.")
        subprocess.Popen(["cmd", "/c", str(bat)], creationflags=NO_WINDOW, close_fds=True)
        self.ui(self.on_close)

    def restore_clicked(self):
        """Pick a backup zip and put it back as server/accounts (current state is saved first)."""
        from tkinter import filedialog, messagebox
        self.backup_dir().mkdir(exist_ok=True)
        path = filedialog.askopenfilename(parent=self.root, title="Backup wiederherstellen",
                                          initialdir=str(self.backup_dir()),
                                          filetypes=[("Backups", "accounts-*.zip"), ("Zip", "*.zip")])
        if not path:
            return
        if self.server_proc is None and port_in_use(GAME_PORT):
            messagebox.showwarning("Wiederherstellen", "Der Server läuft gerade außerhalb des Launchers "
                                   "(Port 10104). Bitte diesen Server zuerst beenden, sonst überschreibt er "
                                   "die wiederhergestellten Spielstände.", parent=self.root)
            return
        if not messagebox.askyesno("Wiederherstellen", f"Spielstände aus {Path(path).name} wiederherstellen?\n\n"
                                   "Der aktuelle Stand wird vorher als Backup gesichert. Der Server wird "
                                   "dafür kurz neu gestartet.", parent=self.root):
            return
        self.job(self.restore_job, Path(path))

    def restore_job(self, path: Path):
        import zipfile
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.startswith("accounts/") and ".." not in n]
            if not names:
                self.log(f"{path.name} enthält keine Spielstände.")
                return
            self.make_backup("vor dem Wiederherstellen")
            self.stop_server()  # the server must not save over the restored files
            self.server_proc = None
            for _ in range(20):
                if not port_in_use(GAME_PORT):
                    break
                time.sleep(0.25)
            target = self.base / "server" / "accounts"
            import shutil
            if target.exists():
                shutil.rmtree(target)
            z.extractall(self.base / "server", members=names)
        self.log(f"Spielstände aus {path.name} wiederhergestellt.")
        self.start_processes()
        if self.ld is not None and self.serial is not None and self.game_running():
            self.start_game(restart=True)

    def run(self):
        try:
            self.make_backup("beim Start")
        except Exception as e:
            self.log(f"Backup beim Start fehlgeschlagen: {e}")
        if FROZEN:
            threading.Thread(target=self.check_update, daemon=True).start()
            self.root.after(2500, self.offer_shortcut)
        if "--update-now" in sys.argv[1:]:  # for tests: update without the dialog
            self.root.after(1500, lambda: self.job(self.self_update))
        if "--no-emulator" not in sys.argv[1:]:  # tests: launcher window only, no server/emulator
            self.root.after(300, lambda: self.job(self.full_start))
        self.root.mainloop()


def admin_unlocked(base: Path) -> dict:
    """Accounts with admin rights: password-unlocked (own server) and owner/granted (shared server)."""
    acc_dir = base / "server" / "accounts"
    out = {}
    try:
        out.update(json.loads((acc_dir / "admin_unlocked.json").read_text(encoding="utf-8")))
    except Exception:
        pass
    try:
        st = json.loads((acc_dir / "admins.json").read_text(encoding="utf-8"))
        if st.get("owner"):
            out[str(st["owner"])] = "owner"
        out.update({g: "admin" for g in st.get("admins", {})})
    except Exception:
        pass
    return out


def main():
    argv = sys.argv[1:]
    if argv[:1] in (["--run-mitm"], ["--run-server"], ["--run-relay"], ["--run-garena-relay"]):
        # windowed .exe children have no console streams unless the parent piped them
        for name in ("stdout", "stderr"):
            if getattr(sys, name) is None:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
    if argv[:1] == ["--run-mitm"]:
        return run_mitm(argv[1:])
    base = find_base(argv)
    if argv[:1] == ["--run-server"]:
        return run_server(base)
    if argv[:1] == ["--run-relay"]:
        rest = argv[1:]
        if "--base" in rest:
            i = rest.index("--base")
            del rest[i:i + 2]
        return run_relay(base, rest)
    if argv[:1] == ["--run-garena-relay"]:
        rest = argv[1:]
        if "--base" in rest:
            i = rest.index("--base")
            del rest[i:i + 2]
        return run_garena_relay(base, rest)
    Launcher(base).run()


if __name__ == "__main__":
    main()
