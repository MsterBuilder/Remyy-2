#!/usr/bin/env python3
"""
Remyy helper for macOS.

Serves remyy.html on http://localhost:8000 by default (Remyy 2.app passes --port 8766) and gives it a small set of Mac actions.
Safety design:
  * binds to 127.0.0.1 only
  * every launch makes a random token that only the page it serves knows
  * Host and Origin headers are checked (blocks other websites from calling it)
  * only the fixed actions below exist
  * Mac control (shell commands, files, clipboard, clicking and typing) is a separate group that the page switches on only if
    you tick "Let Remyy control this Mac". Anything there that changes something needs a one-time grant that the page
    requests only after you click Allow on the exact command, and every use is written to ~/.remyy/control.log
  * calendar, notes and screen capture are fixed actions too (no shell)
  * /api/stats reports CPU, memory, disk, thermal state and battery for the HUD
  * Remyy's memory is a plain JSON file at ~/.remyy/memory.json (you can read or edit it)
Run:  python3 remyy_server.py            (optional: --port 8000 --no-browser)
"""
import urllib.error, argparse, base64, ctypes, ctypes.util, hashlib, hmac, json, os, re, secrets, shutil, signal, subprocess, sys, tempfile, threading, time, urllib.request, webbrowser
from html import escape as html_escape
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOKEN = secrets.token_urlsafe(24)
PORT = 8000

MEM_DIR = Path.home() / ".remyy"
MEM_FILE = MEM_DIR / "memory.json"
APP_RE = re.compile(r"[\w&(][\w .&+\-()']{0,59}")   # never starts with "-" (osascript would read it as an option)


# ---------------- memory file ----------------
def clean_facts(facts):
    out = []
    for f in (facts[:200] if isinstance(facts, list) else []):
        if isinstance(f, dict) and isinstance(f.get("text"), str) and f["text"].strip():
            ts = f.get("ts", 0)
            out.append({
                "id": (str(f.get("id", ""))[:40] or secrets.token_hex(4)),
                "text": f["text"].strip()[:300],
                "ts": int(ts) if isinstance(ts, (int, float)) else 0,
            })
    return out


def mem_load():
    try:
        data = json.loads(MEM_FILE.read_text(encoding="utf-8"))
        return clean_facts(data.get("facts", []) if isinstance(data, dict) else [])
    except Exception:
        return []


def mem_save(facts):
    MEM_DIR.mkdir(mode=0o700, exist_ok=True)
    tmp = MEM_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"facts": clean_facts(facts)}, indent=2, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(MEM_FILE)


# ---------------- system stats ----------------
_cache = {}
_cpu_prev = None
_cpu_lock = threading.Lock()
_libc = None


def cached(key, ttl, fn):
    """Run fn at most once per ttl seconds (for slower commands)."""
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    try:
        val = fn()
    except Exception:
        val = None
    _cache[key] = (now, val)
    return val


def _cpu_ticks():
    """user, system, idle, nice tick counters from the macOS kernel."""
    global _libc
    if _libc is None:
        lib = ctypes.CDLL(ctypes.util.find_library("c") or "/usr/lib/libSystem.B.dylib")

        class Info(ctypes.Structure):
            _fields_ = [("cpu_ticks", ctypes.c_uint32 * 4)]

        lib.mach_host_self.restype = ctypes.c_uint32
        lib.host_statistics.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.POINTER(Info), ctypes.POINTER(ctypes.c_uint32)]
        lib.host_statistics.restype = ctypes.c_int
        _libc = (lib, Info)
    lib, Info = _libc
    info, count = Info(), ctypes.c_uint32(4)
    if lib.host_statistics(lib.mach_host_self(), 3, ctypes.byref(info), ctypes.byref(count)) != 0:
        raise RuntimeError("host_statistics failed")
    return list(info.cpu_ticks)


def cpu_stats():
    global _cpu_prev
    with _cpu_lock:
        cur = _cpu_ticks()
        if _cpu_prev is None:
            time.sleep(0.25)
            prev, cur = cur, _cpu_ticks()
        else:
            prev = _cpu_prev
        _cpu_prev = cur
    d = [(c - p) % 2**32 for c, p in zip(cur, prev)]
    total = sum(d)
    return {"cpu_percent": round(100.0 * (total - d[2]) / total, 1) if total else 0.0}


def parse_vm_stat(text, memsize):
    page = int(re.search(r"page size of (\d+) bytes", text).group(1))

    def pages(name):
        m = re.search(name + r":\s+(\d+)", text)
        return int(m.group(1)) if m else 0

    used = (pages("Pages active") + pages("Pages wired down") + pages("Pages occupied by compressor")) * page
    return {
        "ram_percent": round(100.0 * used / memsize, 1),
        "ram_used_gb": round(used / 2**30, 1),
        "ram_total_gb": round(memsize / 2**30, 1),
    }


def mem_stats():
    total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5).stdout.strip())
    out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5).stdout
    return parse_vm_stat(out, total)


def disk_stats():
    u = shutil.disk_usage("/")
    return {
        "disk_percent": round(100.0 * (u.total - u.free) / u.total, 1),
        "disk_free_gb": round(u.free / 10**9),
        "disk_total_gb": round(u.total / 10**9),
    }


def thermal_stats():
    def state():
        r = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", 'ObjC.import("Foundation"); $.NSProcessInfo.processInfo.thermalState'],
            capture_output=True, text=True, timeout=5)
        return ["Nominal", "Fair", "Serious", "Critical"][int(r.stdout.strip())]

    out = {}
    s = cached("thermal", 8, state)
    if s:
        out["thermal"] = s
    # Optional: real degrees C if the third-party "smctemp" tool is installed
    if shutil.which("smctemp"):
        def deg():
            r = subprocess.run(["smctemp", "-c"], capture_output=True, text=True, timeout=4)
            return float(re.search(r"\d+(?:\.\d+)?", r.stdout).group(0))
        c = cached("cputemp", 5, deg)
        if c:
            out["cpu_temp_c"] = round(c)
    return out


ISTAT_DEFAULT = "http://localhost:4027/api/"
_istat = {"t": 0.0, "data": {}, "retry_at": 0.0}


def istat_config_url():
    """Optional override in ~/.remyy/config.json: {"istatistica_url": "http://localhost:4027/api/"}"""
    try:
        cfg = json.loads((MEM_DIR / "config.json").read_text(encoding="utf-8"))
        url = str(cfg.get("istatistica_url", "")).strip()
        if re.fullmatch(r"https?://[^\s]{1,300}", url):
            return url
    except Exception:
        pass
    return ISTAT_DEFAULT


def istat_fetch(url):
    # The iStatistica web server sometimes answers "Access Denied" (HTML), so retry a few times.
    for _ in range(4):
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                return json.loads(r.read(3_000_000))
        except ValueError:
            time.sleep(0.15)
        except Exception:
            return None
    return None


def istat_stats():
    """Real temperatures and fan speed from iStatistica Pro's web access (if it is running)."""
    now = time.time()
    if now < _istat["retry_at"]:
        return {}
    if now - _istat["t"] < 1.5:
        return _istat["data"]
    d = istat_fetch(istat_config_url())
    sensors = d.get("sensors") if isinstance(d, dict) else None
    if not isinstance(sensors, dict) or not sensors:
        _istat["retry_at"] = now + 20      # not running or not enabled: stop asking for a while
        _istat["data"] = {}
        return {}
    temps = {}
    for name, v in sensors.items():
        try:
            temps[str(name)] = float(v)    # the API reports degrees Celsius
        except (TypeError, ValueError):
            pass
    out = {}
    cpu = [v for n, v in temps.items() if "cpu" in n.lower()] or [v for n, v in temps.items() if "soc" in n.lower()]
    if cpu:
        out["cpu_temp_c"] = round(max(cpu))
    gpu = [v for n, v in temps.items() if "gpu" in n.lower()]
    if gpu:
        out["gpu_temp_c"] = round(max(gpu))
    ssd = [v for n, v in temps.items() if "ssd" in n.lower() or "nand" in n.lower()]
    if ssd:
        out["ssd_temp_c"] = round(max(ssd))
    fans = d.get("fans")
    if isinstance(fans, dict):
        rpms = []
        for v in fans.values():
            try:
                rpms.append(float(v))
            except (TypeError, ValueError):
                pass
        if rpms:
            out["fan_rpm"] = round(max(rpms))
    if out:
        out["temp_source"] = "iStatistica"
    _istat["t"], _istat["data"] = now, out
    return out


def battery_stats():
    def batt():
        text = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"(\d+)%;\s*([\w ]+)", text)
        return {"battery_percent": int(m.group(1)), "battery_state": m.group(2).strip()} if m else {}
    return cached("battery", 10, batt) or {}


def collect_stats():
    s = {"ok": True}
    for fn in (cpu_stats, mem_stats, disk_stats, thermal_stats, istat_stats, battery_stats):
        try:
            s.update(fn())
        except Exception:
            pass
    return s


def osa(*lines, args=(), lang=None, timeout=10):
    cmd = ["osascript"] + (["-l", lang] if lang else [])
    for line in lines:
        cmd += ["-e", line]
    cmd += [safe_arg(a) for a in args]        # an argument starting with "-" would be read as an option, such as -e (more script)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    out = (r.stdout or "").strip()
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "AppleScript failed").strip()[:300])
    return out


def app_name(a):
    n = str(a.get("name", "")).strip()
    if not APP_RE.fullmatch(n):
        raise ValueError("Invalid application name")
    return n


# ---------------- actions ----------------
def open_app(a):
    n = app_name(a)
    try:
        was = osa("on run argv", "return (application (item 1 of argv) is running) as text", "end run", args=[n], timeout=5) == "true"
    except Exception:
        was = None
    r = subprocess.run(["open", "-a", n], capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        return {"ok": False, "error": f"Could not find or open {n}"}
    out = {"ok": True, "opened": n}
    if was is not None:
        out["was_already_running"] = was
        if not was:
            out["note"] = ("It was just launched, so it may already show a new empty document or a file chooser. "
                           "Do not press cmd+n for a new document; type into it, and only open a new one if typing says there is no window.")
    return out


def quit_app(a):
    n = app_name(a)
    osa("on run argv", "tell application (item 1 of argv) to quit", "end run", args=[n])
    return {"ok": True, "quit": n}


def set_volume(a):
    level = max(0, min(100, int(float(a.get("level", 50)))))
    osa(f"set volume output volume {level}")
    return {"ok": True, "volume": level}


def set_mute(a):
    muted = bool(a.get("muted", True))
    osa(f"set volume output muted {'true' if muted else 'false'}")
    return {"ok": True, "muted": muted}


def media_control(a):
    app = a.get("app")
    cmd = a.get("command")
    if app not in ("Music", "Spotify"):
        raise ValueError("app must be Music or Spotify")
    if app == "Spotify" and not any(os.path.isdir(d + "/Spotify.app") for d in ("/Applications", str(Path.home() / "Applications"))):
        raise ValueError("Spotify is not installed")
    verbs = {"play_pause": "playpause", "next": "next track", "previous": "previous track"}
    if cmd in verbs:
        osa(f'tell application "{app}" to {verbs[cmd]}')
        return {"ok": True, "done": cmd}
    if cmd == "now_playing":
        out = osa(
            f'tell application "{app}"',
            "if player state is playing then",
            'return (name of current track) & " by " & (artist of current track)',
            "else",
            'return "Nothing is playing"',
            "end if",
            "end tell",
        )
        return {"ok": True, "now_playing": out}
    raise ValueError("Unknown media command")


def app_running(app):
    """True if the app is open. Asks System Events only, so it never names the app in a script (that can pop up a
    "Where is <app>?" dialog on Macs where it is not installed) and never launches it."""
    try:
        return osa('tell application "System Events" to return ((name of every process) contains "%s") as text' % app, timeout=5) == "true"
    except Exception:
        return False


def now_playing(a):
    """Read-only: report what Spotify or Music is playing, without launching either app.
    Each player is checked on its own, so a missing or failing one never stops the other from being read."""
    found = None
    for app in ("Spotify", "Music"):
        if not app_running(app):
            continue                      # running implies installed, so the script below is safe to compile
        try:
            out = osa(
                'tell application "%s"' % app,
                'if player state is stopped then return ""',
                'set st to "paused"',
                'if player state is playing then set st to "playing"',
                'return (name of current track) & (ASCII character 31) & (artist of current track) & (ASCII character 31) & st',
                "end tell",
            )
        except Exception:
            continue
        if out:
            parts = out.split("\x1f")
            if len(parts) >= 3:
                cur = {"ok": True, "player": app, "title": parts[0][:120], "artist": parts[1][:120], "state": parts[2]}
                if cur["state"] == "playing":
                    return cur
                found = found or cur
    return found or {"ok": True, "player": "", "title": "", "artist": "", "state": "none"}


def open_url(a):
    url = str(a.get("url", "")).strip()
    if not re.fullmatch(r"https?://[^\s]{1,2000}", url):
        raise ValueError("Only http(s) URLs are allowed")
    subprocess.run(["open", url], timeout=10)
    return {"ok": True, "opened": url}


def get_mac_status(_a):
    info = {"ok": True, "time": datetime.now().strftime("%A %H:%M, %d %B %Y")}
    try:
        batt = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"(\d+)%;\s*([\w ]+)", batt)
        if m:
            info["battery_percent"] = int(m.group(1))
            info["battery_state"] = m.group(2).strip()
    except Exception:
        pass
    info.update({k: v for k, v in collect_stats().items() if k != "ok"})
    for key, script in (
        ("volume", "output volume of (get volume settings)"),
        ("muted", "output muted of (get volume settings)"),
        ("frontmost_app", 'tell application "System Events" to get name of first application process whose frontmost is true'),
    ):
        try:
            info[key] = osa(script)
        except Exception:
            pass
    return info


def sleep_display(_a):
    subprocess.run(["pmset", "displaysleepnow"], timeout=5)
    return {"ok": True}


def show_notification(a):
    msg = str(a.get("message", ""))[:200]
    osa("on run argv", 'display notification (item 1 of argv) with title "Remyy"', "end run", args=[msg])
    return {"ok": True}


# ---------------- screen, calendar, notes and system controls ----------------
RS = "\x1e"   # record separator used in AppleScript output
US = "\x1f"   # field separator


def as_lines(script):
    return [ln for ln in script.strip("\n").split("\n") if ln.strip()]


def safe_arg(s):
    """osascript would read an argument starting with '-' as an option."""
    s = str(s)
    return " " + s if s.startswith("-") else s      # safe to apply twice: " -x" no longer starts with "-"


AS_HELPERS = """
on fmt(d)
  set y to year of d
  set m to (month of d) as integer
  set dy to day of d
  set h to hours of d
  set mi to minutes of d
  return (y as text) & "-" & my pad(m) & "-" & my pad(dy) & " " & my pad(h) & ":" & my pad(mi)
end fmt
on pad(n)
  if n < 10 then return "0" & (n as text)
  return n as text
end pad
"""

CAL_LIST = """
on run argv
  set y to (item 1 of argv) as integer
  set mo to (item 2 of argv) as integer
  set dd to (item 3 of argv) as integer
  set n to (item 4 of argv) as integer
  set d1 to current date
  set day of d1 to 1
  set year of d1 to y
  set month of d1 to mo
  set day of d1 to dd
  set time of d1 to 0
  set d2 to d1 + (n * days)
  set rs to (ASCII character 30)
  set us to (ASCII character 31)
  set out to ""
  tell application "Calendar"
    repeat with c in calendars
      try
        set cname to name of c
        set evs to (every event of c whose start date < d2 and end date > d1)
        repeat with e in evs
          try
            set loc to ""
            try
              set loc to location of e
              if loc is missing value then set loc to ""
            end try
            set out to out & (summary of e) & us & my fmt(start date of e) & us & my fmt(end date of e) & us & ((allday event of e) as text) & us & cname & us & loc & rs
          end try
        end repeat
      end try
    end repeat
  end tell
  return out
end run
"""

CAL_ADD = """
on run argv
  set t to item 1 of argv
  set y to (item 2 of argv) as integer
  set mo to (item 3 of argv) as integer
  set dd to (item 4 of argv) as integer
  set hh to (item 5 of argv) as integer
  set mi to (item 6 of argv) as integer
  set dur to (item 7 of argv) as integer
  set calName to item 8 of argv
  set allDay to ((item 9 of argv) is "true")
  set sd to current date
  set day of sd to 1
  set year of sd to y
  set month of sd to mo
  set day of sd to dd
  set time of sd to (hh * 3600 + mi * 60)
  if allDay then
    set time of sd to 0
    set ed to sd + (1 * days)
  else
    set ed to sd + (dur * minutes)
  end if
  tell application "Calendar"
    set tcal to missing value
    if calName is not "" then
      try
        set tcal to first calendar whose name is calName
      end try
    end if
    if tcal is missing value then
      repeat with c in calendars
        try
          if writable of c then
            set tcal to c
            exit repeat
          end if
        end try
      end repeat
    end if
    if tcal is missing value then error "No writable calendar found"
    make new event at end of events of tcal with properties {summary:t, start date:sd, end date:ed, allday event:allDay}
    return name of tcal
  end tell
end run
"""

NOTE_ADD = """
on run argv
  tell application "Notes"
    make new note with properties {body:(item 1 of argv)}
  end tell
  return "ok"
end run
"""

NOTE_FIND = """
on run argv
  set q to item 1 of argv
  set rs to (ASCII character 30)
  set us to (ASCII character 31)
  set out to ""
  set cnt to 0
  tell application "Notes"
    set hits to (every note whose name contains q or plaintext contains q)
    repeat with nt in hits
      set cnt to cnt + 1
      if cnt > 5 then exit repeat
      try
        set p to plaintext of nt
        if (length of p) > 600 then set p to text 1 thru 600 of p
        set fld to ""
        try
          set fld to name of container of nt
        end try
        set out to out & (name of nt) & us & fld & us & my fmt(modification date of nt) & us & p & rs
      end try
    end repeat
  end tell
  return out
end run
"""

WINDOW_JS = """function run(argv) {
  ObjC.import('CoreGraphics');
  var want = (argv[0] || '').toLowerCase();
  var arr = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(17, 0)));
  for (var i = 0; i < arr.length; i++) {
    var w = arr[i];
    if (w.kCGWindowLayer !== 0) continue;
    if ((w.kCGWindowOwnerName || '').toLowerCase().indexOf(want) < 0) continue;
    if ((w.kCGWindowName || '') === 'Remyy') continue;
    var b = w.kCGWindowBounds;
    if (!b || b.Width < 100 || b.Height < 100) continue;
    return String(w.kCGWindowNumber);
  }
  return '';
}"""


_APP_LOCKS = {"Calendar": threading.Lock(), "Reminders": threading.Lock(), "Notes": threading.Lock()}


def run_as(script, args=(), timeout=40):
    """Run an AppleScript. Calendar, Reminders and Notes get launched by scripting them, so if one was not
    already open it is quit again afterwards (a failed or slow script still closes it). Calls for the same app
    run one at a time, so one call can never quit the app while another is still using it."""
    m = re.search(r'tell application "(Calendar|Reminders|Notes)"', script)
    app = m.group(1) if m else None
    if not app:
        return osa(*as_lines(script + AS_HELPERS), args=[safe_arg(a) for a in args], timeout=timeout)
    with _APP_LOCKS[app]:
        try:
            was_running = osa('return (application "%s" is running) as text' % app, timeout=5) == "true"
        except Exception:
            was_running = True            # unsure: leave the app alone
        if not was_running:
            # start the app the normal way (in the background) and wait until it really is up; scripting an app that is
            # not running yet can answer "Application isn't running (-600)" on newer macOS
            try:
                subprocess.run(["/usr/bin/open", "-g", "-j", "-a", app], timeout=10, capture_output=True)
            except Exception:
                pass
            for _ in range(25):
                try:
                    if osa('return (application "%s" is running) as text' % app, timeout=5) == "true":
                        break
                except Exception:
                    pass
                time.sleep(0.4)
            time.sleep(1)
        try:
            try:
                return osa(*as_lines(script + AS_HELPERS), args=[safe_arg(a) for a in args], timeout=timeout)
            except Exception as e:
                if "-600" not in str(e):
                    raise
                # macOS says the app is not running (it was still starting up): launch it and try once more
                try:
                    osa('tell application "%s" to launch' % app, timeout=10)
                    time.sleep(2)
                except Exception:
                    pass
                return osa(*as_lines(script + AS_HELPERS), args=[safe_arg(a) for a in args], timeout=timeout)
        finally:
            if not was_running:
                try:
                    osa('tell application "%s" to quit' % app, timeout=8)
                except Exception:
                    pass


def parse_records(out, nfields):
    rows = []
    for rec in out.split(RS):
        if not rec.strip():
            continue
        f = rec.split(US)
        f += [""] * (nfields - len(f))
        rows.append([x.strip("\n") for x in f[:nfields]])
    return rows


def parse_dt(s):
    s = str(s).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:16] if fmt.endswith("%M") else s[:10], fmt)
        except ValueError:
            continue
    raise ValueError("Use the format YYYY-MM-DD HH:MM")


# ----- displays -----
# Display numbers: 1 is the main display (the one with the menu bar), the others follow left to right.
# Coordinates are global points with the origin at the top-left of the main display, like clicks and window positions.
DISPLAYS_JS = """function run() {
  ObjC.import('AppKit');
  var ss = $.NSScreen.screens, n = Number(ss.count), out = [];
  if (!n) return '[]';
  var mh = ss.objectAtIndex(0).frame.size.height;
  for (var i = 0; i < n; i++) {
    var s = ss.objectAtIndex(i), f = s.frame, nm = '';
    try { nm = ObjC.unwrap(s.localizedName); } catch (e) {}
    out.push({name: String(nm || ''), main: i === 0,
      x: f.origin.x, y: mh - (f.origin.y + f.size.height), w: f.size.width, h: f.size.height});
  }
  return JSON.stringify(out);
}"""


def _displays():
    raw = json.loads(osa(DISPLAYS_JS, lang="JavaScript", timeout=10) or "[]")
    main = [d for d in raw if d.get("main")]
    rest = sorted((d for d in raw if not d.get("main")), key=lambda d: (d["x"], d["y"]))
    out = main + rest
    for i, d in enumerate(out, 1):
        d["number"] = i
    return out


def _where(d, m):
    if d["number"] == 1:
        return "main display (menu bar)"
    dx = (d["x"] + d["w"] / 2) - (m["x"] + m["w"] / 2)
    dy = (d["y"] + d["h"] / 2) - (m["y"] + m["h"] / 2)
    if abs(dx) >= abs(dy):
        return "to the right of display 1" if dx > 0 else "to the left of display 1"
    return "below display 1" if dy > 0 else "above display 1"


def _pick_display(a):
    """The display the action names (1 = main), or None when it names none."""
    n = a.get("display")
    if n in (None, ""):
        return None
    try:
        i = int(float(n))
    except (TypeError, ValueError):
        raise ValueError("display must be a number such as 1 or 2")
    ds = _displays()
    if not 1 <= i <= len(ds):
        raise ValueError(f"There is no display {i}; this Mac has {len(ds)}")
    return ds[i - 1]


def list_displays(_a):
    ds = _displays()
    if not ds:
        return {"ok": False, "error": "Could not read the displays"}
    return {"ok": True, "count": len(ds), "displays": [
        {"number": d["number"], "name": d["name"], "position": _where(d, ds[0]),
         "width": int(d["w"]), "height": int(d["h"]), "x": int(d["x"]), "y": int(d["y"])} for d in ds]}


# ----- screen -----
def capture_screen(a):
    app = str(a.get("app", "")).strip()
    full = bool(a.get("full"))          # whole main display instead of one window (used to find a spot to click)
    if app and a.get("front"):
        _front({"app": app})
    tmp = tempfile.mkdtemp(prefix="remyy-shot-")
    try:
        if app and not full:
            if not APP_RE.fullmatch(app):
                raise ValueError("Invalid application name")
            wid = osa(WINDOW_JS, args=[safe_arg(app)], lang="JavaScript")
            if not wid.isdigit():
                return {"ok": False, "error": f"I can't find a visible window for {app}."}
            p = os.path.join(tmp, "window.jpg")
            subprocess.run(["screencapture", "-x", "-o", "-t", "jpg", "-l", wid, p], timeout=15, check=True)
            paths = [p]
            labels = []
        else:
            paths, labels = [], []
            try:
                ds = _displays()
            except Exception:
                ds = []                           # could not read the displays: fall back to a plain capture
            if a.get("display") not in (None, "") and not ds:
                return {"ok": False, "error": "Could not read the displays"}
            one = _pick_display(a) if ds else None
            chosen = [one] if one else (ds[:1] if full else ds[:3])
            if chosen:
                for d in chosen:
                    p = os.path.join(tmp, f"display{d['number']}.jpg")
                    rect = f"{int(d['x'])},{int(d['y'])},{int(d['w'])},{int(d['h'])}"
                    subprocess.run(["screencapture", "-x", "-t", "jpg", "-R", rect, p], timeout=15, check=True)
                    if os.path.exists(p):
                        paths.append(p)
                        labels.append(f"Display {d['number']}" + (f" ({d['name']})" if d["name"] else ""))
            else:
                targets = [os.path.join(tmp, f"display{i + 1}.jpg") for i in range(1 if full else 3)]
                subprocess.run(["screencapture", "-x", "-t", "jpg"] + targets, timeout=15, check=True)
                paths = [p for p in targets if os.path.exists(p)]
        images = []
        for p in paths:
            subprocess.run(["sips", "-Z", "1568", p], capture_output=True, timeout=15)
            with open(p, "rb") as fh:
                data = fh.read()
            if 0 < len(data) < 4_000_000:
                images.append(base64.b64encode(data).decode())
        if not images:
            return {"ok": False, "error": "Screen capture failed. Allow Screen Recording for Remyy in System Settings, Privacy and Security."}
        res = {"ok": True, "images": images, "count": len(images)}
        if labels and len(labels) == len(images):
            res["labels"] = labels
        return res
    except subprocess.CalledProcessError:
        return {"ok": False, "error": "Screen capture failed. Allow Screen Recording for Remyy in System Settings, Privacy and Security."}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ----- calendar -----
def list_calendar_events(a):
    day = str(a.get("date") or datetime.now().strftime("%Y-%m-%d"))
    d = parse_dt(day)
    n = max(1, min(14, int(float(a.get("days") or 1))))
    out = run_as(CAL_LIST, [d.year, d.month, d.day, n], timeout=45)
    events = [
        {"title": r[0], "start": r[1], "end": r[2], "all_day": r[3] == "true", "calendar": r[4], "location": r[5]}
        for r in parse_records(out, 6)
    ]
    events.sort(key=lambda e: e["start"])
    return {"ok": True, "count": len(events), "events": events[:40]}


def add_calendar_event(a):
    title = str(a.get("title", "")).strip()[:200]
    if not title:
        raise ValueError("An event needs a title")
    start = parse_dt(a.get("start", ""))
    minutes = max(5, min(1440, int(float(a.get("minutes") or 60))))
    all_day = bool(a.get("all_day", False))
    cal = str(a.get("calendar", "")).strip()[:60]
    used = run_as(CAL_ADD, [title, start.year, start.month, start.day, start.hour, start.minute,
                            minutes, cal, "true" if all_day else "false"], timeout=30)
    return {"ok": True, "added": title, "calendar": used, "start": start.strftime("%Y-%m-%d %H:%M"),
            "minutes": minutes, "all_day": all_day}


# ----- notes -----
def add_note(a):
    title = str(a.get("title", "")).strip()[:200]
    body = str(a.get("body", "")).strip()[:5000]
    if not title:
        raise ValueError("A note needs a title")
    html = "<div><h1>" + html_escape(title) + "</h1></div>"
    if body:
        html += "<div>" + html_escape(body).replace("\n", "<br>") + "</div>"
    run_as(NOTE_ADD, [html], timeout=30)
    return {"ok": True, "added": title}


def find_notes(a):
    q = str(a.get("query", "")).strip()[:80]
    if len(q) < 2:
        raise ValueError("Give a word or two to search for")
    out = run_as(NOTE_FIND, [q], timeout=45)
    notes = [{"title": r[0], "folder": r[1], "modified": r[2], "text": r[3]} for r in parse_records(out, 4)]
    return {"ok": True, "count": len(notes), "notes": notes}


# ----- reminders -----
REM_ADD = """
on run argv
  set t to item 1 of argv
  set hasDue to ((item 2 of argv) is "true")
  set y to (item 3 of argv) as integer
  set mo to (item 4 of argv) as integer
  set dd to (item 5 of argv) as integer
  set hh to (item 6 of argv) as integer
  set mi to (item 7 of argv) as integer
  set listName to item 8 of argv
  set theNotes to item 9 of argv
  tell application "Reminders"
    set tl to missing value
    if listName is not "" then
      try
        set tl to first list whose name is listName
      end try
    end if
    if tl is missing value then set tl to default list
    set props to {name:t}
    if theNotes is not "" then set props to props & {body:theNotes}
    if hasDue then
      set sd to current date
      set day of sd to 1
      set year of sd to y
      set month of sd to mo
      set day of sd to dd
      set time of sd to (hh * 3600 + mi * 60)
      set props to props & {due date:sd}
    end if
    tell tl to make new reminder with properties props
    return name of tl
  end tell
end run
"""

REM_LIST = """
on run argv
  set rsep to (ASCII character 30)
  set us to (ASCII character 31)
  set out to ""
  tell application "Reminders"
    repeat with l in lists
      set lname to name of l
      try
        set items_ to (reminders of l whose completed is false)
        repeat with r in items_
          set d to ""
          try
            set dd to due date of r
            if dd is not missing value then set d to my fmt(dd)
          end try
          set out to out & (name of r) & us & d & us & lname & rsep
        end repeat
      end try
    end repeat
  end tell
  return out
end run
"""

REM_DONE = """
on run argv
  set t to item 1 of argv
  set found to {}
  tell application "Reminders"
    repeat with l in lists
      try
        set hits to (reminders of l whose completed is false and name contains t)
        repeat with r in hits
          set end of found to r
        end repeat
      end try
    end repeat
    if (count of found) is 0 then return "none"
    if (count of found) > 1 then return "many:" & (count of found)
    set r to item 1 of found
    set nm to name of r
    set completed of r to true
    return "ok:" & nm
  end tell
end run
"""


def add_reminder(a):
    title = str(a.get("title", "")).strip()[:200]
    if not title:
        raise ValueError("A reminder needs a title")
    due = str(a.get("due", "")).strip()
    when = parse_dt(due) if due else None
    lst = str(a.get("list", "")).strip()[:60]
    notes = str(a.get("notes", "")).strip()[:1000]
    w = when or datetime.now()
    used = run_as(REM_ADD, [title, "true" if when else "false", w.year, w.month, w.day, w.hour, w.minute, lst, notes], timeout=30)
    return {"ok": True, "added": title, "list": used, "due": when.strftime("%Y-%m-%d %H:%M") if when else None}


def list_reminders(a):
    out = run_as(REM_LIST, [], timeout=45)
    items = [{"title": r[0], "due": r[1] or None, "list": r[2]} for r in parse_records(out, 3)]
    items.sort(key=lambda x: (x["due"] is None, x["due"] or ""))
    n = max(1, min(50, int(float((a or {}).get("limit") or 15))))
    return {"ok": True, "total_open": len(items), "reminders": items[:n]}


def complete_reminder(a):
    title = str(a.get("title", "")).strip()[:200]
    if len(title) < 2:
        raise ValueError("Say which reminder to complete")
    out = run_as(REM_DONE, [title], timeout=45).strip()
    if out.startswith("ok:"):
        return {"ok": True, "completed": out[3:]}
    if out == "none":
        return {"ok": False, "error": "No open reminder matches that"}
    return {"ok": False, "error": "More than one open reminder matches (" + out.split(":")[-1] + "). Ask which one."}


# ----- sports (ESPN's public scoreboard feed: unofficial, may change without notice) -----
SPORT_LEAGUES = {
    "nba": ("basketball", "nba"), "wnba": ("basketball", "wnba"),
    "ncaam": ("basketball", "mens-college-basketball"), "ncaaw": ("basketball", "womens-college-basketball"),
    "nfl": ("football", "nfl"), "ncaaf": ("football", "college-football"),
    "mlb": ("baseball", "mlb"), "nhl": ("hockey", "nhl"),
    "mls": ("soccer", "usa.1"), "epl": ("soccer", "eng.1"), "laliga": ("soccer", "esp.1"),
    "bundesliga": ("soccer", "ger.1"), "seriea": ("soccer", "ita.1"), "ligue1": ("soccer", "fra.1"),
    "ucl": ("soccer", "uefa.champions"), "worldcup": ("soccer", "fifa.world"),
    "ufc": ("mma", "ufc"), "f1": ("racing", "f1"), "pga": ("golf", "pga"),
    "atp": ("tennis", "atp"), "wta": ("tennis", "wta"),
}
SPORT_DEFAULT = ["nba", "nfl", "ncaaf", "mlb", "nhl", "mls", "epl", "ucl", "ncaam"]


def _espn_events(code, date):
    sport, league = SPORT_LEAGUES[code]
    url = "https://site.api.espn.com/apis/site/v2/sports/" + sport + "/" + league + "/scoreboard?limit=100"
    if date:
        url += "&dates=" + date
    try:
        j = json.loads(http_get(url).decode("utf-8", "replace"))
    except Exception:
        return code, None
    out = []
    for ev in (j.get("events") or []):
        try:
            comp = (ev.get("competitions") or [{}])[0]
            st = (ev.get("status") or {}).get("type") or {}
            cs = comp.get("competitors") or []
            def nm(c):
                t = c.get("team") or c.get("athlete") or {}
                return str(t.get("displayName") or t.get("fullName") or "")[:60]
            row = {"league": code, "name": str(ev.get("name", ""))[:100], "state": st.get("state", ""),
                   "status": str(st.get("detail") or st.get("description") or "")[:60], "start": str(ev.get("date", ""))[:20]}
            if len(cs) == 2 and all(c.get("team") for c in cs):
                home = next((c for c in cs if c.get("homeAway") == "home"), cs[0])
                away = next((c for c in cs if c is not home), cs[1])
                row.update({"home": nm(home), "away": nm(away), "home_score": home.get("score"), "away_score": away.get("score"),
                            "_keys": " ".join(str((c.get("team") or {}).get(k, "")) for c in cs for k in ("displayName", "shortDisplayName", "abbreviation", "name")).lower()})
            else:
                row["_keys"] = row["name"].lower()
            out.append(row)
        except Exception:
            continue
    return code, out


def sports_scores(a):
    from concurrent.futures import ThreadPoolExecutor
    a = a or {}
    league = re.sub(r"[^a-z0-9]", "", str(a.get("league", "")).lower())
    aliases = {"premierleague": "epl", "championsleague": "ucl", "collegefootball": "ncaaf", "collegebasketball": "ncaam",
               "mensbasketball": "ncaam", "womensbasketball": "ncaaw", "formula1": "f1", "golf": "pga", "mma": "ufc",
               "soccer": "epl", "football": "nfl", "basketball": "nba", "baseball": "mlb", "hockey": "nhl", "tennis": "atp"}
    league = aliases.get(league, league)
    team = str(a.get("team", "")).strip().lower()[:40]
    date = re.sub(r"[^0-9]", "", str(a.get("date", "")))[:8]
    if date and len(date) != 8:
        date = ""
    if league and league not in SPORT_LEAGUES:
        return {"ok": False, "error": "Unknown league. Known: " + ", ".join(sorted(SPORT_LEAGUES))}
    codes = [league] if league else (list(SPORT_LEAGUES) if team else SPORT_DEFAULT)
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(lambda c: _espn_events(c, date), codes))
    failed = [c for c, ev in results if ev is None]
    if len(failed) == len(codes):
        return {"ok": False, "error": "The sports feed could not be reached (it is unofficial and may have changed)"}
    rows = [r for c, ev in results if ev for r in ev]
    if team:
        rows = [r for r in rows if team in r["_keys"]]
    order = {"in": 0, "post": 1, "pre": 2}
    rows.sort(key=lambda r: (order.get(r["state"], 3), r["start"]))
    games = []
    for r in rows[:25]:
        r.pop("_keys", None)
        r.pop("state", None)
        games.append({k: v for k, v in r.items() if v not in (None, "")})
    return {"ok": True, "count": len(rows), "games": games,
            "note": "Live games first, then finished, then upcoming. Times are UTC." if games else "No games found for that"}


def news_search(a):
    """Headlines from Google News RSS (fixed host, no key). Used because Gemini search grounding is not free."""
    import urllib.parse, xml.etree.ElementTree as ET
    q = str((a or {}).get("query", "")).strip()[:200]
    if not q:
        return {"ok": False, "error": "empty query"}
    url = "https://news.google.com/rss/search?q=" + urllib.parse.quote(q) + "&hl=en-US&gl=US&ceid=US:en"
    try:
        root = ET.fromstring(http_get(url))
    except HttpFail as e:
        return {"ok": False, "error": "Google News error: " + (e.why or str(e.code))}
    except Exception:
        return {"ok": False, "error": "Google News returned something unexpected"}
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        src = (it.findtext("source") or "").strip()
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        if title and link.startswith("https://"):
            items.append({"title": title[:200], "source": src[:60], "link": link, "published": (it.findtext("pubDate") or "")[:31]})
        if len(items) >= 8:
            break
    return {"ok": True, "count": len(items), "items": items}


class HttpFail(Exception):
    def __init__(self, code=0, why=""):
        super().__init__(why or str(code)); self.code = code; self.why = why


def http_get(url, timeout=8):
    """GET a fixed https URL. Tries Python first; if Python cannot verify certificates (common with python.org
    installs on macOS) falls back to the system curl, which uses the macOS certificate store."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Remyy)", "Accept": "application/json, application/xml, */*"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(2_000_000)
    except urllib.error.HTTPError as e:
        raise HttpFail(e.code, "HTTP " + str(e.code))
    except Exception as e:
        why = type(e).__name__ + ": " + str(getattr(e, "reason", e))[:80]
        if "CERTIFICATE" not in why.upper() and "SSL" not in why.upper():
            raise HttpFail(0, why)
    # certificate problem in Python: retry with curl (the URL goes in on stdin, so a key is not visible in the process list)
    try:
        cfg = 'url = "' + url.replace("\\", "").replace('"', "") + '"\nuser-agent = "Mozilla/5.0 (Remyy)"\n'
        p = subprocess.run(["/usr/bin/curl", "-sS", "-L", "-m", str(timeout), "-K", "-", "-w", "\n%{http_code}"],
                           input=cfg.encode(), capture_output=True, timeout=timeout + 3)
        body, _, code = p.stdout.rpartition(b"\n")
        code = int(code or 0)
        if p.returncode != 0 or code == 0:
            raise HttpFail(0, "curl: " + p.stderr.decode("utf-8", "replace").strip()[:80])
        if code >= 400:
            raise HttpFail(code, "HTTP " + str(code))
        return body[:2_000_000]
    except HttpFail:
        raise
    except Exception as e:
        raise HttpFail(0, "curl failed: " + type(e).__name__)


KEY_RE = re.compile(r"[A-Za-z0-9_\-]{8,100}")


def _get_json(url, label):
    try:
        return json.loads(http_get(url).decode("utf-8", "replace")), None
    except HttpFail as e:
        hint = " (check the key)" if e.code in (401, 403) else " (limit reached)" if e.code == 429 else ""
        return None, label + " error: " + (e.why or str(e.code)) + hint
    except ValueError:
        return None, label + " returned something unexpected"


def guardian_search(a):
    """The Guardian Open Platform (free developer key, fixed host)."""
    import urllib.parse
    q = str((a or {}).get("query", "")).strip()[:200]
    key = str((a or {}).get("key", "")).strip()
    if not q or not KEY_RE.fullmatch(key):
        return {"ok": False, "error": "Guardian: missing query or key"}
    url = ("https://content.guardianapis.com/search?q=" + urllib.parse.quote(q)
           + "&order-by=relevance&page-size=5&show-fields=trailText&api-key=" + key)
    j, err = _get_json(url, "Guardian")
    if err:
        return {"ok": False, "error": err}
    items = []
    for r in ((j or {}).get("response") or {}).get("results", [])[:5]:
        link = str(r.get("webUrl", ""))
        if link.startswith("https://"):
            summ = re.sub(r"<[^>]+>", "", str((r.get("fields") or {}).get("trailText", "")))
            items.append({"title": str(r.get("webTitle", ""))[:200], "source": "The Guardian", "link": link,
                          "published": str(r.get("webPublicationDate", ""))[:20], "summary": summ[:300]})
    return {"ok": True, "items": items}


def newsdata_search(a):
    """NewsData.io (free key, fixed host)."""
    import urllib.parse
    q = str((a or {}).get("query", "")).strip()[:100]
    key = str((a or {}).get("key", "")).strip()
    if not q or not KEY_RE.fullmatch(key):
        return {"ok": False, "error": "NewsData: missing query or key"}
    url = "https://newsdata.io/api/1/latest?language=en&q=" + urllib.parse.quote(q) + "&apikey=" + key
    j, err = _get_json(url, "NewsData")
    if err:
        return {"ok": False, "error": err}
    if (j or {}).get("status") != "success":
        return {"ok": False, "error": "NewsData: " + str(((j or {}).get("results") or {}).get("message", "request refused"))[:100]}
    items = []
    for r in (j.get("results") or [])[:6]:
        link = str(r.get("link", ""))
        if link.startswith("https://"):
            items.append({"title": str(r.get("title", ""))[:200], "source": str(r.get("source_name") or r.get("source_id") or "")[:60],
                          "link": link, "published": str(r.get("pubDate", ""))[:20], "summary": str(r.get("description") or "")[:300]})
    return {"ok": True, "items": items}


# ---------------- Mac control ----------------
# Reading (list_files, read_file) runs freely. Everything that changes something needs a grant: a one-time code the
# page requests via /api/approve right after the user clicks Allow on a card showing the exact action. A grant works
# once, for that exact action and arguments, for two minutes. Files are limited to the home folder.
HOME = Path.home()
CONTROL_LOG = MEM_DIR / "control.log"
GRANTS = {}
GRANT_LOCK = threading.Lock()
_LIB = HOME / "Library"
DENY_DIRS = [HOME / ".ssh", HOME / ".gnupg", HOME / ".aws", HOME / ".kube", HOME / ".docker", HOME / ".azure", HOME / ".gcloud",
             HOME / ".config" / "gcloud", HOME / ".config" / "gh", HOME / ".config" / "op", HOME / ".password-store",
             HOME / ".local" / "share" / "keyrings", HOME / ".mozilla", MEM_DIR,
             _LIB / "Keychains", _LIB / "Cookies", _LIB / "Messages", _LIB / "Mail", _LIB / "Accounts", _LIB / "IdentityServices",
             _LIB / "Group Containers", _LIB / "Containers", _LIB / "Safari",
             _LIB / "Application Support" / "Google" / "Chrome", _LIB / "Application Support" / "Firefox",
             _LIB / "Application Support" / "BraveSoftware", _LIB / "Application Support" / "Microsoft Edge",
             _LIB / "Application Support" / "Arc", _LIB / "Application Support" / "com.apple.TCC",
             _LIB / "Application Support" / "1Password", _LIB / "Application Support" / "Bitwarden"]
DENY_NAME = re.compile(r"(^\.env($|\.)|^id_(rsa|dsa|ecdsa|ed25519)|\.(pem|p12|pfx|key|keychain|keychain-db|kdbx|ovpn)$"
                       r"|^\.(netrc|git-credentials|npmrc|pypirc|pgpass|my\.cnf|vault-token|terraformrc|s3cfg|boto)$"
                       r"|^\.(zsh|bash|sh|python|node_repl|psql|mysql)_history$|^credentials(\.json)?$|^(secrets?|tokens?)\.(json|ya?ml|txt|toml)$)", re.I)
SHELL_BIN = "/bin/zsh" if os.path.exists("/bin/zsh") else "/bin/sh"
SUDO_RE = re.compile(r"(^|[;&|(`]|\$\()\s*(sudo|doas)\b")


def _digest(action, args):
    return hashlib.sha256((action + json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)).encode()).hexdigest()


def make_grant(action, args):
    nonce = secrets.token_urlsafe(18)
    with GRANT_LOCK:
        now = time.time()
        for k in [k for k, v in GRANTS.items() if v[1] < now]:
            del GRANTS[k]
        GRANTS[nonce] = (_digest(action, args), now + 120)
    return nonce


def check_grant(action, args, nonce):
    with GRANT_LOCK:
        g = GRANTS.pop(str(nonce or ""), None)
    return bool(g) and g[1] > time.time() and hmac.compare_digest(g[0], _digest(action, args))


def _inside(path, folder):
    try:
        path.relative_to(folder.resolve())
        return True
    except ValueError:
        return False


def safe_path(p, default=None):
    s = str(p if p not in (None, "") else (default or "")).strip()
    if not s:
        raise ValueError("Give a path")
    q = Path(os.path.expanduser(s))
    if not q.is_absolute():
        q = HOME / q
    r = q.resolve()
    if not _inside(r, HOME):
        raise ValueError("I can only use files inside your home folder")
    if any(_inside(r, d) for d in DENY_DIRS) or DENY_NAME.search(r.name):
        raise ValueError("That location holds credentials, so I won't touch it")
    return r


def list_files(a):
    d = safe_path(a.get("path"), "~")
    if not d.is_dir():
        return {"ok": False, "error": "That is not a folder"}
    items = []
    for e in sorted(d.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
        if len(items) >= 200:
            break
        try:
            st = e.stat()
            items.append({"name": e.name, "type": "folder" if e.is_dir() else "file", "bytes": None if e.is_dir() else st.st_size})
        except OSError:
            continue
    return {"ok": True, "path": str(d), "items": items, "truncated": len(items) >= 200}


def read_file(a):
    f = safe_path(a.get("path"))
    if not f.is_file():
        return {"ok": False, "error": "That is not a file"}
    with open(f, "rb") as fh:
        data = fh.read(40001)
    if b"\x00" in data[:4096]:
        return {"ok": False, "error": "That looks like a binary file, so I can't read it as text"}
    text = data.decode("utf-8", errors="replace")
    return {"ok": True, "path": str(f), "text": text[:20000], "truncated": len(data) > 20000 or len(text) > 20000}


def write_file(a):
    f = safe_path(a.get("path"))
    text = str(a.get("text", ""))
    if len(text) > 60000:
        return {"ok": False, "error": "That is too long to write in one go (60,000 characters at most)"}
    if not f.parent.is_dir():
        return {"ok": False, "error": "The folder does not exist yet. Make it first."}
    append = bool(a.get("append"))
    if f.exists() and not (append or a.get("overwrite")):
        return {"ok": False, "error": "That file already exists. Ask the user whether to overwrite or append."}
    with open(f, "a" if append else "w", encoding="utf-8") as fh:
        fh.write(text)
    return {"ok": True, "path": str(f), "chars": len(text), "appended": append}


def make_folder(a):
    d = safe_path(a.get("path"))
    d.mkdir(parents=True, exist_ok=True)
    return {"ok": True, "path": str(d)}


def move_file(a):
    src, dst = safe_path(a.get("from")), safe_path(a.get("to"))
    if not src.exists():
        return {"ok": False, "error": "The source does not exist"}
    if src == HOME.resolve() or dst.exists():
        return {"ok": False, "error": "That destination already exists, or the source is not allowed"}
    shutil.move(str(src), str(dst))
    return {"ok": True, "from": str(src), "to": str(dst)}


def copy_file(a):
    src, dst = safe_path(a.get("from")), safe_path(a.get("to"))
    if not src.exists() or dst.exists():
        return {"ok": False, "error": "The source is missing or the destination already exists"}
    if src.is_dir():
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)
    return {"ok": True, "from": str(src), "to": str(dst)}


def trash_file(a):
    f = safe_path(a.get("path"))
    trash = HOME / ".Trash"
    if not f.exists() or f == HOME.resolve() or _inside(f, trash) or f.parent == HOME.resolve() and f.name in ("Desktop", "Documents", "Downloads", "Library", "Pictures", "Music", "Movies"):
        return {"ok": False, "error": "I can't move that to the Trash"}
    trash.mkdir(exist_ok=True)
    dst = trash / f.name
    n = 1
    while dst.exists():
        dst = trash / f"{f.stem} {n}{f.suffix}"
        n += 1
    shutil.move(str(f), str(dst))
    return {"ok": True, "moved_to_trash": f.name}


def open_path(a):
    f = safe_path(a.get("path"))
    if not f.exists():
        return {"ok": False, "error": "That does not exist"}
    subprocess.run(["open", str(f)], capture_output=True, timeout=10)
    return {"ok": True, "opened": str(f)}


def run_command(a):
    cmd = str(a.get("command", "")).strip()
    if not cmd or len(cmd) > 2000:
        return {"ok": False, "error": "Give a command of up to 2,000 characters"}
    if SUDO_RE.search(cmd):
        return {"ok": False, "error": "sudo is not available. Remyy runs commands as you, without admin rights."}
    cwd = safe_path(a.get("folder"), "~")
    t = max(1, min(120, int(float(a.get("seconds", 30) or 30))))
    env = {k: v for k, v in os.environ.items() if not re.search(r"KEY|TOKEN|SECRET|PASSWORD", k, re.I)}
    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + env.get("PATH", "")
    p = subprocess.Popen([SHELL_BIN, "-c", cmd], cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, errors="replace", env=env, start_new_session=True)
    timed_out = False
    try:
        out, _ = p.communicate(timeout=t)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        out, _ = p.communicate()
    out = out or ""
    res = {"ok": p.returncode == 0 and not timed_out, "exit_code": p.returncode, "output": out[-6000:], "truncated": len(out) > 6000}
    if timed_out:
        res["error"] = f"Stopped after {t} seconds"
    return res


def get_clipboard(_a):
    r = subprocess.run(["pbpaste"], capture_output=True, text=True, errors="replace", timeout=5)
    return {"ok": True, "text": r.stdout[:5000], "truncated": len(r.stdout) > 5000}


def set_clipboard(a):
    t = str(a.get("text", ""))[:20000]
    subprocess.run(["pbcopy"], input=t, text=True, timeout=5, check=True)
    return {"ok": True, "chars": len(t)}


# ----- clicking and typing (needs Accessibility permission for Remyy) -----
KEYCODES = dict(a=0, s=1, d=2, f=3, h=4, g=5, z=6, x=7, c=8, v=9, b=11, q=12, w=13, e=14, r=15, y=16, t=17, o=31, u=32, i=34, p=35,
                l=37, j=38, k=40, n=45, m=46)
KEYCODES.update({"1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29,
                 "]": 30, "[": 33, "'": 39, ";": 41, "\\": 42, ",": 43, "/": 44, ".": 47, "`": 50,
                 "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
                 "left": 123, "right": 124, "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
                 "forwarddelete": 117})
MODFLAGS = {"cmd": 0x100000, "command": 0x100000, "shift": 0x20000, "option": 0x80000, "alt": 0x80000, "ctrl": 0x40000, "control": 0x40000}
_cg = None


class _Pt(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


def _quartz():
    global _cg
    if _cg is None:
        c = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
        c.CGEventCreateMouseEvent.restype = ctypes.c_void_p
        c.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, _Pt, ctypes.c_uint32]
        c.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        c.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
        c.CGEventKeyboardSetUnicodeString.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_uint16)]
        c.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        c.CGEventSetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int64]
        c.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        _cg = (c, cf)
    return _cg


def _post(ev):
    c, cf = _quartz()
    c.CGEventPost(0, ev)
    cf.CFRelease(ev)


def need_accessibility():
    try:
        ax = ctypes.CDLL(ctypes.util.find_library("ApplicationServices"))
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        if ax.AXIsProcessTrusted():
            return None
    except Exception:
        pass
    return {"ok": False, "error": "Allow Remyy 2 under System Settings > Privacy & Security > System & App Protection Override (macOS 27) or Accessibility (older macOS), then restart Remyy 2."}


def _front(a):
    app = str(a.get("app", "")).strip()
    if app:
        osa("on run argv", "tell application (item 1 of argv) to activate", "end run", args=[app_name({"name": app})])
        time.sleep(0.5)


def click_screen(a):
    bad = need_accessibility()
    if bad:
        return bad
    x, y = float(a.get("x")), float(a.get("y"))
    if not (0 <= x <= 1000 and 0 <= y <= 1000):
        return {"ok": False, "error": "x and y are 0 to 1000 across the display"}
    _front(a)
    d = _pick_display(a)
    if d:
        b = [int(d["x"]), int(d["y"]), int(d["x"] + d["w"]), int(d["y"] + d["h"])]
    else:
        b = [int(v) for v in re.findall(r"-?\d+", osa('tell application "Finder" to get bounds of window of desktop'))]
    w, h = b[2] - b[0], b[3] - b[1]
    pt = _Pt(b[0] + x / 1000 * w, b[1] + y / 1000 * h)
    right = str(a.get("button", "left")).lower() == "right"
    down, up, btn = (3, 4, 1) if right else (1, 2, 0)
    c, _ = _quartz()
    _post(c.CGEventCreateMouseEvent(None, 5, pt, 0))
    time.sleep(0.05)
    for n in range(2 if a.get("double") else 1):
        for t in (down, up):
            ev = c.CGEventCreateMouseEvent(None, t, pt, btn)
            c.CGEventSetIntegerValueField(ev, 1, n + 1)
            _post(ev)
        time.sleep(0.05)
    return {"ok": True, "clicked": [round(pt.x), round(pt.y)]}


def type_text(a):
    bad = need_accessibility()
    if bad:
        return bad
    text = str(a.get("text", ""))[:500]
    if not text:
        return {"ok": False, "error": "Nothing to type"}
    _front(a)
    c, _ = _quartz()
    for ln, line in enumerate(text.split("\n")):
        if ln:
            for d in (True, False):
                _post(c.CGEventCreateKeyboardEvent(None, 36, d))
        data = line.encode("utf-16-le")
        units = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
        for i in range(0, len(units), 16):
            chunk = units[i:i + 16]
            arr = (ctypes.c_uint16 * len(chunk))(*chunk)
            for d in (True, False):
                ev = c.CGEventCreateKeyboardEvent(None, 0, d)
                c.CGEventKeyboardSetUnicodeString(ev, len(chunk), arr)
                _post(ev)
            time.sleep(0.01)
    return {"ok": True, "typed_chars": len(text)}


def press_key(a):
    bad = need_accessibility()
    if bad:
        return bad
    key = str(a.get("key", "")).lower().strip()
    if key not in KEYCODES:
        return {"ok": False, "error": "Unknown key. Use a letter, digit, return, tab, space, delete, escape, an arrow, home, end, pageup or pagedown."}
    flags = 0
    for m in (a.get("modifiers") or []):
        if str(m).lower() not in MODFLAGS:
            return {"ok": False, "error": "Modifiers can be cmd, shift, option or ctrl"}
        flags |= MODFLAGS[str(m).lower()]
    _front(a)
    c, _ = _quartz()
    for d in (True, False):
        ev = c.CGEventCreateKeyboardEvent(None, KEYCODES[key], d)
        if flags:
            c.CGEventSetFlags(ev, flags)
        _post(ev)
    return {"ok": True, "pressed": key, "modifiers": a.get("modifiers") or []}


def control_status(_a):
    st = {"ok": True, "accessibility": False, "post_event": False, "screen_recording": False}
    try:
        ax = ctypes.CDLL(ctypes.util.find_library("ApplicationServices"))
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        st["accessibility"] = bool(ax.AXIsProcessTrusted())
    except Exception:
        pass
    try:
        cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
        cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
        st["screen_recording"] = bool(cg.CGPreflightScreenCaptureAccess())
        cg.CGPreflightPostEventAccess.restype = ctypes.c_bool
        st["post_event"] = bool(cg.CGPreflightPostEventAccess())
    except Exception:
        pass
    return st


CONTROL_READ = {"list_files": list_files, "read_file": read_file, "control_status": control_status}
CONTROL_CHANGING = {"run_command": run_command, "write_file": write_file, "make_folder": make_folder, "move_file": move_file,
                    "copy_file": copy_file, "trash_file": trash_file, "open_path": open_path, "get_clipboard": get_clipboard,
                    "set_clipboard": set_clipboard, "click_screen": click_screen, "type_text": type_text, "press_key": press_key}


def control_log(action, args, result):
    try:
        MEM_DIR.mkdir(exist_ok=True)
        args = {k: (f"<{len(str(v))} chars>" if k == "text" else v) for k, v in args.items()}   # never log typed or copied text
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {action}  {json.dumps(args, default=str)[:400]}  ->  {'ok' if result.get('ok') else 'failed: ' + str(result.get('error') or ('exit code ' + str(result.get('exit_code'))))[:120]}\n"
        with open(CONTROL_LOG, "a", encoding="utf-8") as fh:
            fh.write(line)
        os.chmod(CONTROL_LOG, 0o600)
    except OSError:
        pass


ACTIONS = {
    "add_reminder": add_reminder,
    "list_reminders": list_reminders,
    "complete_reminder": complete_reminder,
    "sports_scores": sports_scores,
    "guardian_search": guardian_search,
    "newsdata_search": newsdata_search,
    "news_search": news_search,
    "open_app": open_app,
    "list_displays": list_displays,
    "quit_app": quit_app,
    "set_volume": set_volume,
    "set_mute": set_mute,
    "media_control": media_control,
    "open_url": open_url,
    "get_mac_status": get_mac_status,
    "sleep_display": sleep_display,
    "show_notification": show_notification,
    "capture_screen": capture_screen,
    "list_calendar_events": list_calendar_events,
    "now_playing": now_playing,
    "add_calendar_event": add_calendar_event,
    "find_notes": find_notes,
    "add_note": add_note,
    **CONTROL_READ,
    **CONTROL_CHANGING,
}


# ---------------- http ----------------
class Handler(BaseHTTPRequestHandler):
    server_version = "RemyyHelper"

    def log_message(self, fmt, *args):  # keep terminal quiet; show actions only
        pass

    def _allowed_hosts(self):
        return {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host", "") not in self._allowed_hosts():
            return self._send(403, '{"ok":false,"error":"bad host"}')
        if self.path.split("?")[0] in ("/", "/remyy.html"):
            html = (HERE / "remyy.html").read_text(encoding="utf-8").replace("__REMYY_TOKEN__", TOKEN)
            return self._send(200, html, "text/html; charset=utf-8")
        self._send(404, '{"ok":false,"error":"not found"}')

    def do_POST(self):
        if self.path not in ("/api/mac", "/api/memory", "/api/stats", "/api/approve"):
            return self._send(404, '{"ok":false,"error":"not found"}')
        if self.headers.get("Host", "") not in self._allowed_hosts():
            return self._send(403, '{"ok":false,"error":"bad host"}')
        origin = self.headers.get("Origin")
        if origin and origin not in {f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"}:
            return self._send(403, '{"ok":false,"error":"bad origin"}')
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n < 0 or n > (131072 if self.path in ("/api/memory", "/api/mac", "/api/approve") else 8192):
                raise ValueError("too large")
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, '{"ok":false,"error":"bad request"}')
        if not hmac.compare_digest(str(req.get("token", "")), TOKEN):
            return self._send(403, '{"ok":false,"error":"bad token"}')

        if self.path == "/api/stats":
            return self._send(200, json.dumps(collect_stats()))

        if self.path == "/api/memory":
            try:
                if req.get("op") == "load":
                    return self._send(200, json.dumps({"ok": True, "facts": mem_load()}))
                if req.get("op") == "save":
                    mem_save(req.get("facts"))
                    return self._send(200, '{"ok":true}')
            except Exception as e:
                return self._send(500, json.dumps({"ok": False, "error": str(e)[:200]}))
            return self._send(400, '{"ok":false,"error":"unknown op"}')

        args = req.get("args") if isinstance(req.get("args"), dict) else {}
        if self.path == "/api/approve":
            if req.get("action") not in CONTROL_CHANGING:
                return self._send(400, '{"ok":false,"error":"nothing to approve"}')
            if req.get("auto") is True:       # the user switched on "don't ask first": keep a clear trace in the log
                control_log(req["action"] + " (auto-approved, no card)", args, {"ok": True})
            return self._send(200, json.dumps({"ok": True, "grant": make_grant(req["action"], args)}))

        if req.get("action") == "consume_grant":      # the native app asks this before it clicks or types itself
            act = args.get("for")
            inner = args.get("args") if isinstance(args.get("args"), dict) else {}
            ok = act in CONTROL_CHANGING and check_grant(act, inner, req.get("grant"))
            control_log(f"{act} (run by the app)", inner, {"ok": ok, "error": "refused: no approval"})
            return self._send(200, json.dumps({"ok": bool(ok)}))

        fn = ACTIONS.get(req.get("action"))
        if not fn:
            return self._send(400, '{"ok":false,"error":"unknown action"}')
        if req["action"] in CONTROL_CHANGING and not check_grant(req["action"], args, req.get("grant")):
            control_log(req["action"], args, {"ok": False, "error": "refused: no approval"})
            return self._send(403, '{"ok":false,"error":"This needs the user\'s approval first."}')
        try:
            result = fn(args)
            if req["action"] in CONTROL_READ or req["action"] in CONTROL_CHANGING:
                control_log(req["action"], args, result)
            safe = {k: ("***" if str(k).lower() in ("key", "apikey", "api_key", "token", "text") else v) for k, v in (args.items() if isinstance(args, dict) else [])}
            print(f"  {datetime.now():%H:%M:%S}  {req['action']} {json.dumps(safe)[:100]}")
        except Exception as e:
            result = {"ok": False, "error": str(e)[:300]}
            if req["action"] in CONTROL_READ or req["action"] in CONTROL_CHANGING:
                control_log(req["action"], args, result)
            print(f"  {datetime.now():%H:%M:%S}  {req['action']} FAILED: {e}")
        self._send(200, json.dumps(result))


def main():
    global PORT
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true")
    PORT = ap.parse_args().port
    no_browser = ap.parse_args().no_browser
    if not (HERE / "remyy.html").exists():
        sys.exit("remyy.html must be in the same folder as remyy_server.py")
    url = f"http://localhost:{PORT}/remyy.html"
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Remyy helper running at {url}\nPress Ctrl+C to stop.\n")
    if not no_browser:
        r = subprocess.run(["open", "-a", "Google Chrome", url], capture_output=True)
        if r.returncode != 0:
            webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
