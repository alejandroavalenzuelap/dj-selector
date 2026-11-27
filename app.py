#!/usr/bin/env python3
"""DJ Selector — app local para escanear discos, armar listas por evento y exportarlas a Serato.

Uso:  python3 app.py           (abre http://localhost:8765)
"""
import difflib
import json
import os
import re
import shutil
import sqlite3
import struct
import sys
import threading
import time
import unicodedata
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

try:
    import mutagen
except ImportError:
    mutagen = None

import bpm as bpmlib

BASE = Path(__file__).resolve().parent
DATA_DIR = Path.home() / ".djselector"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "biblioteca.db"
PORT = int(os.environ.get("DJ_PORT", 8765))

# De dónde se descargan las actualizaciones (repositorio público en GitHub)
UPDATE_REPO = os.environ.get("DJ_UPDATE_REPO", "alejandroavalenzuelap/dj-selector")
UPDATE_BRANCH = os.environ.get("DJ_UPDATE_BRANCH", "main")
UPDATE_FILES = ("app.py", "bpm.py", "version.json")
UPDATE_DIRS = ("static/",)
EXTS = {".mp3": "audio", ".m4a": "audio", ".wav": "audio", ".aiff": "audio", ".flac": "audio",
        ".mp4": "video", ".mov": "video", ".m4v": "video"}

SCAN = {"running": False, "found": 0, "current": "", "error": "", "blocked": [], "per_folder": {}}
BPMJ = {"running": False, "done": 0, "total": 0, "current": "", "errors": 0, "stop": False}
BPM_LOCK = threading.Lock()


def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as con:
        con.execute("PRAGMA journal_mode=WAL")   # permite leer/guardar mientras se escanea
        con.executescript("""
        CREATE TABLE IF NOT EXISTS tracks(
            id INTEGER PRIMARY KEY, path TEXT UNIQUE, filename TEXT, title TEXT, artist TEXT,
            genre TEXT, bpm REAL, duration REAL, kind TEXT, size INTEGER, mtime REAL, norm TEXT);
        CREATE TABLE IF NOT EXISTS events(
            id INTEGER PRIMARY KEY, name TEXT, date TEXT, type TEXT, notes TEXT);
        CREATE TABLE IF NOT EXISTS event_tracks(
            id INTEGER PRIMARY KEY, event_id INTEGER, track_id INTEGER, pos INTEGER, section TEXT);
        CREATE TABLE IF NOT EXISTS folders(path TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
        """)
        tcols = {r[1] for r in con.execute("PRAGMA table_info(tracks)")}
        for c, typ in (("bpm_src", "TEXT DEFAULT ''"), ("bitrate", "INTEGER"), ("hidden", "INTEGER DEFAULT 0")):
            if c not in tcols:
                con.execute(f"ALTER TABLE tracks ADD COLUMN {c} {typ}")
        con.execute("UPDATE tracks SET bpm_src='tag' WHERE bpm IS NOT NULL AND COALESCE(bpm_src,'')=''")
        cols = {r[1] for r in con.execute("PRAGMA table_info(events)")}
        for c in ("client", "phone", "venue", "time", "moments", "banned"):
            if c not in cols:
                con.execute(f"ALTER TABLE events ADD COLUMN {c} TEXT DEFAULT ''")


TEMPLATES = {
    "Matrimonio": ["Recepción", "Entrada novios", "Vals", "Cena", "Fiesta", "Hora loca", "Cierre"],
    "Cumpleaños": ["Bienvenida", "Cena", "Cumpleaños feliz", "Fiesta", "Hora loca", "Cierre"],
    "Corporativo": ["Recepción", "Ambiente", "Discursos", "Fiesta", "Cierre"],
    "Fiesta": ["Calentamiento", "Fiesta", "Peak", "Cierre"],
    "Otro": ["Inicio", "Fiesta", "Cierre"],
}
PENDING = "Por asignar"


def moments_of(ev):
    try:
        m = json.loads(ev["moments"] or "[]")
    except (ValueError, TypeError):
        m = []
    return m or TEMPLATES.get(ev["type"], TEMPLATES["Otro"])


def banned_of(ev):
    return [l.strip() for l in (ev["banned"] or "").splitlines() if l.strip()]


def is_banned(track, banned):
    t = track["norm"] or ""
    for b in banned:
        nb = norm(b)
        if nb and all(w in t for w in nb.split()):
            return b
    return ""


def dup_key(t):
    return norm(f"{t['artist']} {t['title']}")


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\.(mp3|mp4|m4a|wav|aiff|flac|mov|m4v)$", "", s)
    s = re.sub(r"\((official|video|audio|lyric|hd|hq|remaster)[^)]*\)|\[[^\]]*\]", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def first(tags, *keys):
    for k in keys:
        if k in tags:
            v = tags[k]
            v = v[0] if isinstance(v, list) and v else v
            if hasattr(v, "text"):
                v = v.text[0] if v.text else ""
            v = str(v).strip()
            if v:
                return v
    return ""


def read_meta(p: Path):
    title = artist = genre = ""
    bpm = duration = bitrate = None
    if mutagen:
        t = None
        try:
            f = mutagen.File(p)
            if f is not None:
                duration = getattr(f.info, "length", None)
                bitrate = getattr(f.info, "bitrate", None)
                t = f.tags
        except Exception:
            pass
        if t is None and p.suffix.lower() == ".mp3":
            try:
                from mutagen.id3 import ID3
                t = ID3(p)
            except Exception:
                t = None
        try:
            if t:
                title = first(t, "TIT2", "\xa9nam", "title")
                artist = first(t, "TPE1", "\xa9ART", "artist")
                genre = first(t, "TCON", "\xa9gen", "genre")
                b = first(t, "TBPM", "tmpo", "bpm")
                try:
                    bpm = round(float(b), 1) if b else None
                except ValueError:
                    pass
        except Exception:
            pass
    if not title:  # "Artista - Título.mp3"
        stem = p.stem
        if " - " in stem:
            a, _, tt = stem.partition(" - ")
            artist = artist or a.strip()
            title = tt.strip()
        else:
            title = stem
    return title, artist, genre, bpm, duration, bitrate


# ---------- Filtros del escaneo (sonidos del sistema, archivos cortos) ----------
HOME_DIR = str(Path.home())
SYSTEM_PREFIXES = ("/System/", "/Library/", "/Applications/", "/private/", "/usr/", "/bin/", "/sbin/",
                   "/opt/", "/cores/", "/dev/",
                   HOME_DIR + "/Library/", HOME_DIR + "/.Trash/", HOME_DIR + "/Applications/")
PACKAGE_EXTS = (".app", ".bundle", ".framework", ".plugin", ".kext", ".appex", ".prefpane", ".saver",
                ".photoslibrary", ".photolibrary", ".aplibrary", ".imovielibrary", ".fcpbundle",
                ".tvlibrary", ".xcarchive", ".component", ".vst", ".vst3", ".logicx", ".band", ".xpc")
SKIP_NAMES = {"node_modules", "__MACOSX", "_Serato_", "_Serato_Backup"}
PURGE = {"n": 0, "ts": 0}


def get_setting(con, k, default=None):
    r = con.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
    return r[0] if r else default


def min_duration(con):
    try:
        return float(get_setting(con, "min_dur", "60"))
    except ValueError:
        return 60.0


def is_system_path(path):
    path = str(path)
    if (path + "/").startswith(SYSTEM_PREFIXES) or path.startswith(SYSTEM_PREFIXES):
        return True
    for part in path.split("/"):
        low = part.lower()
        if low.endswith(PACKAGE_EXTS) or part in SKIP_NAMES:
            return True
    return False


def skip_dir(dp, name):
    if name.startswith(".") or name in SKIP_NAMES or name.lower().endswith(PACKAGE_EXTS):
        return True
    full = os.path.join(dp, name)
    if dp == "/" and name == "Volumes":      # los discos externos se agregan aparte
        return True
    return is_system_path(full)


def is_junk(path, duration, size, min_dur):
    if is_system_path(path):
        return True
    if duration:
        return duration < min_dur
    return (size or 0) < 400_000          # sin duración conocida: archivos muy pequeños


def root_aliases():
    """En macOS /Volumes/Macintosh HD apunta a "/": devolver esos prefijos."""
    out = []
    vol = Path("/Volumes")
    if vol.exists():
        for v in vol.iterdir():
            try:
                if os.path.realpath(v) == "/":
                    out.append(str(v) + "/")
            except OSError:
                pass
    return out


def normalize_paths():
    """Convierte rutas /Volumes/Macintosh HD/... en /... (evita duplicados y arregla Serato)."""
    aliases = root_aliases()
    if not aliases:
        return
    con = db()
    for (f,) in con.execute("SELECT path FROM folders").fetchall():
        rp = os.path.realpath(f)
        if rp != f:
            con.execute("DELETE FROM folders WHERE path=?", (f,))
            con.execute("INSERT OR IGNORE INTO folders VALUES(?)", (rp,))
    for a in aliases:
        rows = con.execute("SELECT id, path FROM tracks WHERE path LIKE ?", (a.replace("%", "") + "%",)).fetchall()
        for r in rows:
            newp = "/" + r["path"][len(a):]
            other = con.execute("SELECT id FROM tracks WHERE path=?", (newp,)).fetchone()
            if other:
                con.execute("UPDATE event_tracks SET track_id=? WHERE track_id=?", (other["id"], r["id"]))
                con.execute("DELETE FROM tracks WHERE id=?", (r["id"],))
            else:
                con.execute("UPDATE tracks SET path=? WHERE id=?", (newp, r["id"]))
    con.commit()
    con.close()


def purge_junk():
    """Quita de la biblioteca (no del disco) los sonidos del sistema y archivos demasiado cortos."""
    import time
    con = db()
    md = min_duration(con)
    used = {r[0] for r in con.execute("SELECT DISTINCT track_id FROM event_tracks")}
    n = 0
    for r in con.execute("SELECT id, path, duration, size FROM tracks WHERE COALESCE(hidden,0)=0").fetchall():
        if is_junk(r["path"], r["duration"], r["size"], md):
            if r["id"] in used:
                con.execute("UPDATE tracks SET hidden=1 WHERE id=?", (r["id"],))
            else:
                con.execute("DELETE FROM tracks WHERE id=?", (r["id"],))
            n += 1
    con.commit()
    con.close()
    if n:
        PURGE.update(n=n, ts=time.time())
    return n


def startup_cleanup():
    try:
        normalize_paths()
        purge_junk()
    except Exception:
        import traceback
        traceback.print_exc()


def python_app_path():
    """El programa al que macOS debe dar permiso (Python que usa DJ Selector)."""
    cand = Path(sys.base_prefix) / "Resources" / "Python.app"
    return str(cand) if cand.exists() else os.path.realpath(sys.executable)


def scan(folders):
    SCAN.update(running=True, found=0, error="", blocked=[], per_folder={})
    try:
        con = db()
        known = {r["path"]: r["mtime"] for r in con.execute("SELECT path, mtime FROM tracks")}
        md = min_duration(con)
        folders = [os.path.realpath(f) for f in folders]
        blocked = []
        last_commit = time.monotonic()

        def walk_error(err):
            if isinstance(err, PermissionError):
                blocked.append(getattr(err, "filename", "") or str(err))

        for root in folders:
            before = SCAN["found"]
            if not os.path.exists(root):
                SCAN["per_folder"][root] = "desconectado"
                continue
            for dp, dns, fns in os.walk(root, onerror=walk_error):
                if con.in_transaction:          # no dejar la base reservada mientras se recorren carpetas
                    con.commit()
                    last_commit = time.monotonic()
                dns[:] = [d for d in dns if not skip_dir(dp, d)]
                SCAN["current"] = dp
                for fn in fns:
                    ext = os.path.splitext(fn)[1].lower()
                    if fn.startswith(".") or ext not in EXTS:
                        continue
                    p = Path(dp) / fn
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    SCAN["found"] += 1
                    if known.get(str(p)) == st.st_mtime:
                        continue
                    title, artist, genre, bpm, dur, br = read_meta(p)
                    if is_junk(str(p), dur, st.st_size, md):
                        continue
                    con.execute("""INSERT INTO tracks(path,filename,title,artist,genre,bpm,duration,kind,size,mtime,norm,bpm_src,bitrate)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET
                        title=excluded.title, artist=excluded.artist, genre=excluded.genre,
                        bpm=CASE WHEN excluded.bpm IS NOT NULL OR tracks.bpm_src NOT IN ('auto','manual') THEN excluded.bpm ELSE tracks.bpm END,
                        bpm_src=CASE WHEN excluded.bpm IS NOT NULL THEN 'tag' WHEN tracks.bpm_src IN ('auto','manual') THEN tracks.bpm_src ELSE '' END,
                        duration=excluded.duration, size=excluded.size, mtime=excluded.mtime, norm=excluded.norm, bitrate=excluded.bitrate""",
                        (str(p), fn, title, artist, genre, bpm, dur, EXTS[ext], st.st_size, st.st_mtime,
                         norm(f"{artist} {title} {p.stem}"), "tag" if bpm else "", br))
                    if time.monotonic() - last_commit > 0.5:
                        con.commit()
                        last_commit = time.monotonic()
            if root not in SCAN["per_folder"]:
                SCAN["per_folder"][root] = SCAN["found"] - before
        SCAN["blocked"] = sorted(set(b for b in blocked if any(b == f or b.startswith(f + "/") for f in folders)))[:20]
        # quitar archivos que ya no existen (solo dentro de las carpetas escaneadas)
        for r in con.execute("SELECT id, path FROM tracks").fetchall():
            if any(r["path"].startswith(f) for f in folders if not any(b == f for b in SCAN["blocked"])) \
                    and not os.path.exists(r["path"]):
                con.execute("DELETE FROM tracks WHERE id=?", (r["id"],))
        con.commit()
        con.close()
        purge_junk()
    except Exception as e:
        SCAN["error"] = str(e)
    finally:
        SCAN.update(running=False, current="")
    start_bpm()   # calcular BPM de lo que no lo trae


# ---------- BPM automático ----------
def start_bpm(ids=None, force=False):
    if not bpmlib.available():
        return False
    with BPM_LOCK:
        if BPMJ["running"]:
            return True
        BPMJ.update(running=True, done=0, total=0, current="", errors=0, stop=False)
    threading.Thread(target=bpm_worker, args=(ids, force), daemon=True).start()
    return True


def bpm_worker(ids, force):
    try:
        con = db()
        if ids:
            q = f"SELECT id, path, title FROM tracks WHERE id IN ({','.join('?' * len(ids))})"
            if not force:
                q += " AND bpm IS NULL"
            rows = con.execute(q, ids).fetchall()
        else:
            rows = con.execute("""SELECT id, path, title FROM tracks WHERE bpm IS NULL AND COALESCE(hidden,0)=0
                AND COALESCE(bpm_src,'') NOT IN ('error','manual') ORDER BY kind, id""").fetchall()
        BPMJ["total"] = len(rows)
        for r in rows:
            if BPMJ["stop"]:
                break
            BPMJ["current"] = r["title"]
            try:
                value, _conf = bpmlib.detect(r["path"])
                con.execute("UPDATE tracks SET bpm=?, bpm_src='auto' WHERE id=?", (value, r["id"]))
            except Exception:
                BPMJ["errors"] += 1
                con.execute("UPDATE tracks SET bpm_src='error' WHERE id=? AND bpm IS NULL", (r["id"],))
            con.commit()
            BPMJ["done"] += 1
        con.close()
    finally:
        BPMJ.update(running=False, current="")


# ---------- Actualizaciones ----------
def local_version():
    try:
        return json.loads((BASE / "version.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": "0", "notes": []}


def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v))) or (0,)


def http_get(url, timeout=60):
    """Descarga con curl del sistema (fiable en macOS) o con urllib."""
    curl = shutil.which("curl")
    if curl:
        import subprocess
        r = subprocess.run([curl, "-fsSL", "--max-time", str(timeout), url],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout + 5)
        if r.returncode != 0:
            raise OSError("No se pudo conectar con GitHub. ¿Hay internet y el repositorio es público?")
        return r.stdout
    import urllib.request
    with urllib.request.urlopen(url, timeout=timeout) as f:
        return f.read()


def remote_version():
    url = f"https://raw.githubusercontent.com/{UPDATE_REPO}/refs/heads/{UPDATE_BRANCH}/version.json"
    return json.loads(http_get(url, 20).decode("utf-8"))


def apply_update():
    import io
    import zipfile
    data = http_get(f"https://github.com/{UPDATE_REPO}/archive/refs/heads/{UPDATE_BRANCH}.zip", 180)
    z = zipfile.ZipFile(io.BytesIO(data))
    staged = {}
    for name in z.namelist():
        parts = name.split("/", 1)          # "<repo>-<rama>/..." (la app está en la raíz)
        if len(parts) < 2 or name.endswith("/"):
            continue
        rel = parts[1]
        if ".." in rel.split("/"):
            continue
        if rel in UPDATE_FILES or rel.startswith(UPDATE_DIRS):
            staged[rel] = z.read(name)
    if "app.py" not in staged or "version.json" not in staged:
        raise ValueError("La descarga no contiene la app")
    compile(staged["app.py"], "app.py", "exec")      # no instalar algo que no arranca
    for rel, content in staged.items():
        dest = BASE / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".nuevo")
        tmp.write_bytes(content)
        os.replace(tmp, dest)
    ensure_packages()
    return json.loads(staged["version.json"].decode("utf-8"))


def ensure_packages():
    import subprocess
    for pkg in ("mutagen", "numpy"):
        r = subprocess.run([sys.executable, "-c", f"import {pkg}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode != 0:
            subprocess.run([sys.executable, "-m", "pip", "install", "--user", "--quiet", pkg],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)


def under_launchd():
    return os.environ.get("XPC_SERVICE_NAME") == "local.djselector"


def restart_fresh():
    """Reinicio como proceso NUEVO (necesario para que macOS aplique permisos recién dados)."""
    if sys.platform == "darwin" and under_launchd():
        import subprocess
        def go():
            import time
            time.sleep(0.8)
            subprocess.Popen(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/local.djselector"],
                             start_new_session=True)
        threading.Thread(target=go, daemon=True).start()
    else:
        restart_soon()


def restart_soon():
    def go():
        import time
        time.sleep(1.0)
        os.execv(sys.executable, [sys.executable] + sys.argv)
    threading.Thread(target=go, daemon=True).start()


# ---------- Ventana propia (macOS) ----------
APP_BUNDLE = Path.home() / "Applications" / "DJ Selector.app"
WIN = {"status": "", "error": ""}

LAUNCHER = r"""#!/bin/bash
PORT=8765
DIR="$(cd "$(dirname "$0")" && pwd)"
PLIST="$HOME/Library/LaunchAgents/local.djselector.plist"
up() { /usr/bin/curl -s -o /dev/null "http://localhost:$PORT/api/status"; }
if [ -x "$DIR/DJSelectorWin" ] && [ ! -f "$HOME/.djselector/usar-navegador" ]; then
  export DJ_DIR="$HOME/Library/Application Support/DJ Selector"
  export DJ_PY="$(/usr/libexec/PlistBuddy -c 'Print :ProgramArguments:0' "$PLIST" 2>/dev/null || echo /usr/bin/python3)"
  exec "$DIR/DJSelectorWin"
fi
if ! up; then
  launchctl load -w "$HOME/Library/LaunchAgents/local.djselector.plist" 2>/dev/null
  launchctl kickstart -k "gui/$(id -u)/local.djselector" 2>/dev/null
  for i in $(seq 1 40); do up && break; sleep 0.25; done
fi
if up; then
  open "http://localhost:$PORT"
else
  ERR=$(tail -n 6 "$HOME/.djselector/log.txt" 2>/dev/null | tr '"' "'")
  osascript -e "display dialog \"DJ Selector no pudo iniciar.\n\n$ERR\" buttons {\"OK\"} with icon caution"
fi
"""


def build_window_app(force=False):
    """Compila la ventana nativa dentro de DJ Selector.app (solo macOS, si hay swiftc)."""
    import hashlib
    import subprocess
    if sys.platform != "darwin" or not APP_BUNDLE.exists():
        return False
    src = BASE / "static" / "mac" / "DJSelector.swift"
    if not src.exists():
        return False
    macos = APP_BUNDLE / "Contents" / "MacOS"
    stamp = APP_BUNDLE / "Contents" / "Resources" / "ventana.txt"
    digest = hashlib.sha1(src.read_bytes() + LAUNCHER.encode()).hexdigest()
    if not force and stamp.exists() and stamp.read_text().strip() == digest and (macos / "DJSelectorWin").exists():
        WIN["status"] = "ok"
        return True
    WIN.update(status="compilando", error="")
    cmd = ["xcrun", "swiftc"] if shutil.which("xcrun") else ["swiftc"]
    try:
        translated = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"], stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True).stdout.strip() == "1"
    except OSError:
        translated = False
    if translated:            # Python corre como Intel (Rosetta): compilar para Apple Silicon
        cmd = ["/usr/bin/arch", "-arm64"] + cmd
    tmp = macos / "DJSelectorWin.nuevo"
    try:
        r = subprocess.run(cmd + ["-O", "-o", str(tmp), str(src), "-framework", "Cocoa", "-framework", "WebKit"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        WIN.update(status="error", error=str(e))
        print("Ventana propia: no se pudo compilar:", e, file=sys.stderr, flush=True)
        return False
    if r.returncode != 0 or not tmp.exists():
        WIN.update(status="error", error=r.stdout[-2000:])
        print("Ventana propia: error de compilación\n" + r.stdout[-4000:], file=sys.stderr, flush=True)
        return False
    os.replace(tmp, macos / "DJSelectorWin")
    launcher = macos / "DJSelector"
    launcher.write_text(LAUNCHER)
    launcher.chmod(0o755)
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(digest)
    os.utime(APP_BUNDLE, None)
    WIN["status"] = "ok"
    print("Ventana propia lista", flush=True)
    return True


# ---------- Duplicados ----------
def trash(path):
    """Mueve un archivo a la Papelera (recuperable). En macOS usa el Finder ("Poner atrás" funciona)."""
    if sys.platform == "darwin":
        import subprocess
        esc = path.replace("\\", "\\\\").replace('"', '\\"')
        r = subprocess.run(["osascript", "-e", f'tell application "Finder" to delete (POSIX file "{esc}")'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=60)
        if r.returncode != 0:
            raise OSError(r.stderr.strip() or "no se pudo mover a la Papelera")
        return
    dest = DATA_DIR / "papelera"
    dest.mkdir(exist_ok=True)
    target = dest / os.path.basename(path)
    i = 1
    while target.exists():
        target = dest / f"{i}-{os.path.basename(path)}"
        i += 1
    shutil.move(path, target)


def duplicate_groups(con):
    used = {r[0] for r in con.execute("SELECT DISTINCT track_id FROM event_tracks")}
    groups = {}
    for r in con.execute("SELECT * FROM tracks WHERE COALESCE(hidden,0)=0"):
        k = dup_key(r)
        if k:
            groups.setdefault((k, r["kind"]), []).append(dict(r, used=r["id"] in used))
    out = []
    for g in groups.values():
        if len(g) < 2:
            continue
        # sugerir conservar: mejor calidad (bitrate), luego la usada en eventos, luego la más grande
        g.sort(key=lambda t: (-(t["bitrate"] or 0), not t["used"], -(t["size"] or 0), len(t["path"])))
        for i, t in enumerate(g):
            t["keep"] = i == 0
        out.append(g)
    out.sort(key=lambda g: (g[0]["artist"] or "").lower())
    return out


def delete_duplicates(pairs):
    """pairs: [{"delete": id, "keep": id}] -> mueve a la Papelera y reapunta los eventos."""
    con = db()
    done, errors = 0, []
    for p in pairs:
        d = con.execute("SELECT * FROM tracks WHERE id=?", (p["delete"],)).fetchone()
        k = con.execute("SELECT * FROM tracks WHERE id=?", (p["keep"],)).fetchone()
        if not d or not k or d["id"] == k["id"] or not os.path.exists(k["path"]):
            continue
        try:
            if os.path.exists(d["path"]):
                trash(d["path"])
            con.execute("UPDATE event_tracks SET track_id=? WHERE track_id=?", (k["id"], d["id"]))
            con.execute("DELETE FROM tracks WHERE id=?", (d["id"],))
            con.commit()
            done += 1
        except Exception as e:
            errors.append(f"{d['filename']}: {e}")
    con.close()
    return done, errors


def find_matches(line, limit=5):
    q = norm(line)
    if not q:
        return []
    words = q.split()
    con = db()
    rows = con.execute("SELECT * FROM tracks WHERE COALESCE(hidden,0)=0 AND " + " AND ".join(["norm LIKE ?"] * len(words)),
                       [f"%{w}%" for w in words]).fetchall()
    if not rows:  # búsqueda difusa más amplia
        loose = [w for w in words if len(w) > 2] or words
        rows = con.execute("SELECT * FROM tracks WHERE COALESCE(hidden,0)=0 AND (" + " OR ".join(["norm LIKE ?"] * len(loose)) + ")",
                           [f"%{w}%" for w in loose]).fetchall()[:3000]
    con.close()
    def score(r):
        cands = [norm(f"{r['artist']} {r['title']}"), norm(r["title"]), norm(r["filename"])]
        ratio = max(difflib.SequenceMatcher(None, q, c).ratio() for c in cands)
        hit = sum(1 for w in words if w in r["norm"]) / len(words)
        return round(0.5 * ratio + 0.5 * hit, 2)
    scored = sorted(((score(r), dict(r)) for r in rows),
                    key=lambda x: (-x[0], x[1]["kind"] != "audio"))
    return [dict(r, score=s) for s, r in scored[:limit]]


# ---------- Exportación ----------
def safe(s):
    return re.sub(r'[\\/:*?"<>|]+', "_", s).strip() or "lista"


def event_rows(eid):
    con = db()
    ev = con.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
    rows = con.execute("""SELECT et.id AS etid, et.pos, et.section, t.* FROM event_tracks et
        JOIN tracks t ON t.id=et.track_id WHERE et.event_id=? ORDER BY et.pos""", (eid,)).fetchall()
    con.close()
    rows = [dict(r) for r in rows]
    if ev:
        banned = banned_of(ev)
        seen = {}
        for r in rows:
            r["banned"] = is_banned(r, banned)
            k = dup_key(r)
            seen[k] = seen.get(k, 0) + 1
        for r in rows:
            r["dup"] = seen[dup_key(r)] > 1
    return ev, rows


def serato_crate(paths):
    def tag(name, payload):
        return name.encode() + struct.pack(">I", len(payload)) + payload
    out = tag("vrsn", "1.0/Serato ScratchLive Crate".encode("utf-16-be"))
    for p in paths:
        out += tag("otrk", tag("ptrk", p.encode("utf-16-be")))
    return out


def export(eid, mode, dest):
    ev, rows = event_rows(eid)
    name = safe(ev["name"])
    out_dir = Path(dest).expanduser() if dest else Path.home() / "Music" / "DJ Selector"
    out_dir.mkdir(parents=True, exist_ok=True)
    done = []
    if mode == "m3u":
        f = out_dir / f"{name}.m3u8"
        lines = ["#EXTM3U"]
        for r in rows:
            lines.append(f"#EXTINF:{int(r['duration'] or -1)},{r['artist']} - {r['title']}")
            lines.append(r["path"])
        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
        done.append(str(f))
    elif mode == "copy":
        folder = out_dir / name
        folder.mkdir(exist_ok=True)
        for i, r in enumerate(rows, 1):
            target = folder / f"{i:03d} - {r['filename']}"
            if not target.exists():
                shutil.copy2(r["path"], target)
        done.append(str(folder))
    elif mode == "serato":
        # Serato guarda las rutas relativas al disco: en el disco del Mac, sin la "/" inicial;
        # en un disco externo (/Volumes/X/...), relativas a ese disco y el crate va en /Volumes/X/_Serato_.
        groups = {}
        for r in rows:
            m = re.match(r"^/Volumes/([^/]+)/(.*)$", r["path"])
            root = f"/Volumes/{m.group(1)}" if m else str(Path.home() / "Music")
            rel = m.group(2) if m else r["path"].lstrip("/")
            groups.setdefault(root, []).append(rel)
        for root, paths in groups.items():
            sub = Path(root) / "_Serato_" / "Subcrates"
            sub.mkdir(parents=True, exist_ok=True)
            parent = sub / "DJ Selector.crate"          # carpeta principal en Serato
            if not parent.exists():
                parent.write_bytes(serato_crate([]))
            f = sub / f"DJ Selector%%{name.replace('%', '')}.crate"
            f.write_bytes(serato_crate(paths))
            done.append(str(f))
    return done


def print_page(eid):
    from html import escape as e
    ev, rows = event_rows(eid)
    if not ev:
        return "<p>Evento no encontrado</p>"
    moms = moments_of(ev)
    groups = {}
    for r in rows:
        groups.setdefault(r["section"] or PENDING, []).append(r)
    order = [m for m in moms if m in groups] + [m for m in groups if m not in moms]
    fecha = ev["date"] or ""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})$", fecha)
    if m:
        meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
                 "septiembre", "octubre", "noviembre", "diciembre"]
        fecha = f"{int(m.group(3))} de {meses[int(m.group(2)) - 1]} de {m.group(1)}"
    info = [("Cliente", ev["client"]), ("Fecha", fecha), ("Horario", ev["time"]),
            ("Lugar", ev["venue"]), ("Teléfono", ev["phone"])]
    body = "<div class=info>" + "".join(f"<div><span>{k}</span>{e(v)}</div>" for k, v in info if v) + "</div>"
    n = 0
    for m in order:
        body += f"<h2>{e(m)}</h2><table><col style='width:30px'><col><col style='width:130px'><col style='width:50px'>"
        for r in groups[m]:
            n += 1
            body += (f"<tr><td class=n>{n}</td><td><b>{e(r['title'])}</b><br><small>{e(r['artist'])}</small></td>"
                     f"<td>{e(r['genre'] or '')}</td><td class=r>{int(r['bpm']) if r['bpm'] else ''}</td></tr>")
        body += "</table>"
    banned = banned_of(ev)
    if banned:
        body += "<h2>No tocar</h2><ul>" + "".join(f"<li>{e(b)}</li>" for b in banned) + "</ul>"
    if ev["notes"]:
        body += f"<h2>Notas</h2><p>{e(ev['notes'])}</p>"
    return f"""<!doctype html><html lang=es><meta charset=utf-8><title>{e(ev['name'])}</title>
<style>body{{font:13px/1.45 -apple-system,Helvetica,sans-serif;color:#1a1a22;max-width:760px;margin:40px auto;padding:0 24px}}
header{{border-bottom:3px solid #7c4dff;padding-bottom:14px;margin-bottom:18px}}
header p{{margin:0;color:#7c4dff;font-weight:700;letter-spacing:2px;font-size:11px;text-transform:uppercase}}
h1{{margin:4px 0 0;font-size:28px}}.info{{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:10px}}
.info span{{display:block;font-size:10px;color:#888;text-transform:uppercase;letter-spacing:1px}}
h2{{font-size:13px;text-transform:uppercase;letter-spacing:1.5px;color:#7c4dff;margin:22px 0 6px}}
table{{width:100%;border-collapse:collapse;table-layout:fixed}}tr{{page-break-inside:avoid}}td{{padding:6px 4px;border-bottom:1px solid #eee;vertical-align:top}}
td.n{{width:28px;color:#aaa}}td.r{{text-align:right;color:#888}}small{{color:#777}}
.btn{{position:fixed;top:16px;right:16px;background:#7c4dff;color:#fff;border:0;border-radius:8px;padding:10px 16px;font-weight:600;cursor:pointer}}
@media print{{.btn{{display:none}}body{{margin:0}}}}</style>
<button class=btn onclick=print()>Guardar PDF / Imprimir</button>
<header><p>{e(ev['type'] or 'Evento')} · Selección musical</p><h1>{e(ev['name'])}</h1></header>
{body}"""


# ---------- Servidor ----------
class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, obj, code=200, ctype="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        con = db()
        try:
            if u.path == "/":
                return self.send((BASE / "static" / "index.html").read_bytes(), ctype="text/html; charset=utf-8")
            if u.path == "/api/status":
                n = con.execute("SELECT COUNT(*) FROM tracks WHERE COALESCE(hidden,0)=0").fetchone()[0]
                nh = con.execute("SELECT COUNT(*) FROM tracks WHERE hidden=1").fetchone()[0]
                folders = [r[0] for r in con.execute("SELECT path FROM folders")]
                aliases = root_aliases()
                vols = sorted(str(p) for p in Path("/Volumes").glob("*")
                              if str(p) + "/" not in aliases) if Path("/Volumes").exists() else []
                suggest = [{"label": lbl, "path": str(Path.home() / d)} for lbl, d in
                           (("Música", "Music"), ("Descargas", "Downloads"), ("Escritorio", "Desktop"),
                            ("Documentos", "Documents"), ("Películas", "Movies"))
                           if (Path.home() / d).is_dir()]
                kinds = dict(con.execute("SELECT kind, COUNT(*) FROM tracks WHERE COALESCE(hidden,0)=0 GROUP BY kind").fetchall())
                ng = con.execute("SELECT COUNT(DISTINCT genre) FROM tracks WHERE COALESCE(genre,'')<>'' AND COALESCE(hidden,0)=0").fetchone()[0]
                ne = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                bs = dict(con.execute("""SELECT CASE WHEN bpm IS NULL THEN 'missing' ELSE COALESCE(NULLIF(bpm_src,''),'tag') END,
                    COUNT(*) FROM tracks WHERE COALESCE(hidden,0)=0 GROUP BY 1""").fetchall())
                return self.send({"scan": SCAN, "tracks": n, "hidden": nh, "folders": folders, "volumes": vols,
                                  "suggest": suggest, "min_dur": min_duration(con), "purge": PURGE,
                                  "launchd": under_launchd(),
                                  "mutagen": bool(mutagen), "audio": kinds.get("audio", 0),
                                  "video": kinds.get("video", 0), "genres": ng, "events": ne,
                                  "templates": TEMPLATES, "bpm": BPMJ, "bpm_ok": bpmlib.available(),
                                  "bpm_counts": bs, "window": WIN})
            if u.path == "/api/duplicates":
                return self.send(duplicate_groups(con))
            if u.path == "/api/whoami":
                return self.send({"launchd": under_launchd(), "pid": os.getpid()})
            if u.path == "/api/version":
                return self.send(local_version())
            if u.path == "/api/update/check":
                cur = local_version()
                try:
                    rem = remote_version()
                except Exception as e:
                    return self.send({"current": cur, "error": str(e)})
                return self.send({"current": cur, "latest": rem,
                                  "available": vtuple(rem.get("version")) > vtuple(cur.get("version"))})
            if u.path == "/api/genres":
                return self.send([dict(r) for r in con.execute(
                    "SELECT COALESCE(NULLIF(genre,''),'(sin género)') AS genre, COUNT(*) AS n FROM tracks WHERE COALESCE(hidden,0)=0 GROUP BY 1 ORDER BY n DESC")])
            if u.path == "/api/tracks":
                hid = 1 if q.get("hidden") == "1" else 0
                sql, args = "SELECT * FROM tracks WHERE COALESCE(hidden,0)=?", [hid]
                for w in norm(q.get("q", "")).split():
                    sql += " AND norm LIKE ?"; args.append(f"%{w}%")
                if q.get("genre"):
                    if q["genre"] == "(sin género)":
                        sql += " AND COALESCE(genre,'')=''"
                    else:
                        sql += " AND genre=?"; args.append(q["genre"])
                if q.get("kind"):
                    sql += " AND kind=?"; args.append(q["kind"])
                sql += " ORDER BY genre, bpm, artist, title LIMIT 300"
                return self.send([dict(r) for r in con.execute(sql, args)])
            if u.path == "/api/events":
                return self.send([dict(r) for r in con.execute(
                    "SELECT e.*, (SELECT COUNT(*) FROM event_tracks WHERE event_id=e.id) AS n FROM events e ORDER BY date DESC, id DESC")])
            m = re.match(r"^/api/events/(\d+)$", u.path)
            if m:
                ev, rows = event_rows(int(m.group(1)))
                if not ev:
                    return self.send({"error": "no existe"}, 404)
                return self.send({"event": dict(ev, moments=moments_of(ev), banned=banned_of(ev)), "tracks": rows})
            m = re.match(r"^/print/(\d+)$", u.path)
            if m:
                return self.send(print_page(int(m.group(1))).encode(), ctype="text/html; charset=utf-8")
            if u.path == "/media":
                r = con.execute("SELECT path, kind FROM tracks WHERE id=?", (q.get("id"),)).fetchone()
                if not r:
                    return self.send({"error": "no existe"}, 404)
                return self.stream(r["path"])
            self.send({"error": "no encontrado"}, 404)
        finally:
            con.close()

    def stream(self, path):
        size = os.path.getsize(path)
        ext = os.path.splitext(path)[1].lower()
        ctype = {".mp3": "audio/mpeg", ".mp4": "video/mp4", ".m4a": "audio/mp4", ".wav": "audio/wav",
                 ".mov": "video/quicktime", ".m4v": "video/mp4"}.get(ext, "application/octet-stream")
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m.group(1):
                start = int(m.group(1))
            if m.group(2):
                end = int(m.group(2))
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = f.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_POST(self):
        u = urlparse(self.path)
        b = self.body()
        con = db()
        try:
            if u.path == "/api/folders":
                p = os.path.expanduser(b.get("path", "").strip())
                if not os.path.isdir(p):
                    return self.send({"error": f"No existe la carpeta: {p}"}, 400)
                p = os.path.realpath(p)
                con.execute("INSERT OR IGNORE INTO folders VALUES(?)", (p,)); con.commit()
                return self.send({"ok": True})
            if u.path == "/api/settings":
                if "min_dur" in b:
                    v = max(0.0, min(600.0, float(b["min_dur"] or 0)))
                    con.execute("INSERT OR REPLACE INTO settings VALUES('min_dur', ?)", (str(v),))
                    con.commit()
                n = purge_junk()
                return self.send({"ok": True, "purged": n})
            if u.path == "/api/folders/delete":
                con.execute("DELETE FROM folders WHERE path=?", (b["path"],)); con.commit()
                return self.send({"ok": True})
            if u.path == "/api/permissions/open":
                if sys.platform == "darwin":
                    import subprocess
                    subprocess.run(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"])
                    target = python_app_path() if under_launchd() or not APP_BUNDLE.exists() else str(APP_BUNDLE)
                    subprocess.run(["open", "-R", target])
                return self.send({"ok": True})
            if u.path == "/api/handover":
                # La ventana de DJ Selector toma el control: apagar el servicio en segundo plano
                if under_launchd():
                    def bye():
                        import subprocess
                        time.sleep(0.5)
                        plist = str(Path.home() / "Library" / "LaunchAgents" / "local.djselector.plist")
                        subprocess.Popen(["launchctl", "unload", "-w", plist], start_new_session=True)
                        time.sleep(3)
                        os._exit(0)
                    threading.Thread(target=bye, daemon=True).start()
                return self.send({"ok": True})
            if u.path == "/api/restart":
                restart_fresh()
                return self.send({"ok": True})
            if u.path == "/api/scan":
                if not SCAN["running"]:
                    folders = [r[0] for r in con.execute("SELECT path FROM folders")]
                    threading.Thread(target=scan, args=(folders,), daemon=True).start()
                return self.send({"ok": True})
            if u.path == "/api/update/apply":
                try:
                    v = apply_update()
                except Exception as e:
                    return self.send({"error": f"No se pudo actualizar: {e}"}, 500)
                restart_soon()
                return self.send({"ok": True, "version": v})
            if u.path == "/api/bpm/start":
                ok = start_bpm(b.get("ids"), bool(b.get("force")))
                return self.send({"ok": ok} if ok else {"error": "El cálculo de BPM no está disponible (falta numpy o afconvert)."},
                                 200 if ok else 400)
            if u.path == "/api/bpm/stop":
                BPMJ["stop"] = True
                return self.send({"ok": True})
            if u.path == "/api/duplicates/delete":
                done, errors = delete_duplicates(b.get("pairs", []))
                return self.send({"deleted": done, "errors": errors})
            if u.path == "/api/match":
                lines = [l.strip() for l in b.get("text", "").splitlines() if l.strip()]
                return self.send([{"line": l, "matches": find_matches(l)} for l in lines])
            if u.path == "/api/events":
                typ = b.get("type") or "Otro"
                cur = con.execute("INSERT INTO events(name,date,type,notes,client,phone,venue,time,moments,banned) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                  (b.get("name") or "Evento", b.get("date", ""), typ, b.get("notes", ""), b.get("client", ""),
                                   b.get("phone", ""), b.get("venue", ""), b.get("time", ""),
                                   json.dumps(TEMPLATES.get(typ, TEMPLATES["Otro"]), ensure_ascii=False), ""))
                con.commit()
                return self.send({"id": cur.lastrowid})
            m = re.match(r"^/api/events/(\d+)/(\w+)$", u.path)
            if m:
                eid, action = int(m.group(1)), m.group(2)
                if action == "add":
                    pos = con.execute("SELECT COALESCE(MAX(pos),0) FROM event_tracks WHERE event_id=?", (eid,)).fetchone()[0]
                    for tid in b["track_ids"]:
                        pos += 1
                        g = con.execute("SELECT genre FROM tracks WHERE id=?", (tid,)).fetchone()
                        con.execute("INSERT INTO event_tracks(event_id,track_id,pos,section) VALUES(?,?,?,?)",
                                    (eid, tid, pos, b.get("section") or PENDING))
                elif action == "order":  # lista de etid en el nuevo orden, con su sección
                    for i, item in enumerate(b["items"], 1):
                        con.execute("UPDATE event_tracks SET pos=?, section=? WHERE id=? AND event_id=?",
                                    (i, item.get("section", ""), item["etid"], eid))
                elif action == "remove":
                    con.execute("DELETE FROM event_tracks WHERE id=? AND event_id=?", (b["etid"], eid))
                elif action == "sortgenre":
                    ev, rows = event_rows(eid)
                    moms = moments_of(ev)
                    order = [g.lower() for g in (b.get("genres") or [])]
                    def key(r):
                        sec = r["section"] or PENDING
                        g = (r["genre"] or "").lower()
                        return (moms.index(sec) if sec in moms else len(moms),
                                order.index(g) if g in order else len(order), g, r["bpm"] or 0)
                    for i, r in enumerate(sorted(rows, key=key), 1):
                        con.execute("UPDATE event_tracks SET pos=? WHERE id=?", (i, r["etid"]))
                elif action == "update":
                    fields = ["name", "date", "type", "notes", "client", "phone", "venue", "time", "banned"]
                    sets = {k: b[k] for k in fields if k in b}
                    if "moments" in b:
                        sets["moments"] = json.dumps([x for x in b["moments"] if x.strip()], ensure_ascii=False)
                    if sets:
                        con.execute("UPDATE events SET " + ", ".join(f"{k}=?" for k in sets) + " WHERE id=?",
                                    (*sets.values(), eid))
                elif action == "delete":
                    con.execute("DELETE FROM event_tracks WHERE event_id=?", (eid,))
                    con.execute("DELETE FROM events WHERE id=?", (eid,))
                elif action == "export":
                    con.commit()
                    return self.send({"files": export(eid, b["mode"], b.get("dest"))})
                con.commit()
                return self.send({"ok": True})
            if u.path == "/api/tracks/hide":
                ids = [int(i) for i in b.get("ids", [])]
                flag = 1 if b.get("hidden", True) else 0
                if ids:
                    con.execute(f"UPDATE tracks SET hidden=? WHERE id IN ({','.join('?' * len(ids))})", [flag, *ids])
                    con.commit()
                return self.send({"ok": True, "n": len(ids)})
            m = re.match(r"^/api/tracks/(\d+)$", u.path)
            if m:  # editar género/BPM manualmente (solo en la base de la app, no modifica el archivo)
                tid = int(m.group(1))
                if "genre" in b:
                    con.execute("UPDATE tracks SET genre=? WHERE id=?", (b["genre"], tid))
                if "bpm" in b:
                    v = float(b["bpm"]) if b["bpm"] not in (None, "") else None
                    con.execute("UPDATE tracks SET bpm=?, bpm_src=? WHERE id=?", (v, "manual" if v else "", tid))
                con.commit()
                return self.send({"ok": True})
            self.send({"error": "no encontrado"}, 404)
        except Exception as e:
            import traceback
            traceback.print_exc()
            sys.stderr.flush()
            self.send({"error": str(e)}, 500)
        finally:
            con.close()


def main():
    if "--build-window" in sys.argv:
        ok = build_window_app(force=True)
        print("✔ Ventana propia creada" if ok else "⚠ No se pudo crear la ventana propia: se usará el navegador")
        return
    init_db()
    threading.Thread(target=startup_cleanup, daemon=True).start()
    if os.environ.get("DJ_CHILD"):
        def first_scan():
            time.sleep(3)
            c = db()
            empty = c.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 0
            folders = [r[0] for r in c.execute("SELECT path FROM folders")]
            c.close()
            if empty and folders and not SCAN["running"]:
                scan(folders)      # al leer el disco, macOS pregunta el permiso para "DJ Selector"
        threading.Thread(target=first_scan, daemon=True).start()
    threading.Thread(target=build_window_app, daemon=True).start()
    if not mutagen:
        print("Aviso: instala 'mutagen' para leer género/BPM de las etiquetas:  pip3 install mutagen")
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    url = f"http://localhost:{PORT}"
    print(f"DJ Selector corriendo en {url}  (Ctrl+C para salir)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
