import http.server
import json
import math
import os
import re
import shutil
import socketserver
import struct
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid
import zlib

PORT = int(os.environ.get("PORT", "8085"))
APP_DIR = os.path.dirname(os.path.abspath(__file__))
ICON_PATH = os.path.join(APP_DIR, "icon.png")
MEDIA_DIR = os.path.join(APP_DIR, "media_cache")
os.makedirs(MEDIA_DIR, exist_ok=True)

DISK_TMP = os.path.join(MEDIA_DIR, ".tmp")
DENO_CACHE = os.path.join(MEDIA_DIR, ".deno")
os.makedirs(DISK_TMP, exist_ok=True)
os.makedirs(DENO_CACHE, exist_ok=True)

ENV = os.environ.copy()
HOME = os.path.expanduser("~")
ENV["PATH"] = f"/usr/local/bin:/opt/homebrew/bin:{os.path.join(HOME, '.local/bin')}:" + ENV.get("PATH", "")
ENV["TMPDIR"] = DISK_TMP
ENV["TEMP"] = DISK_TMP
ENV["TMP"] = DISK_TMP
ENV["DENO_DIR"] = DENO_CACHE
ENV["DENO_V8_FLAGS"] = "--max-old-space-size=256" 

JOBS = {}
LOCK = threading.Lock()


def find_bin(name):
    for p in [
        os.path.join(HOME, name),
        shutil.which(name, path=ENV["PATH"]),
        f"/usr/local/bin/{name}",
        f"/opt/homebrew/bin/{name}",
    ]:
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return name


def ensure_icon():
    if os.path.isfile(ICON_PATH):
        return
    W = H = 256
    raw = bytearray()
    for y in range(H):
        raw.append(0)
        ny = y / (H - 1)
        for x in range(W):
            nx = x / (W - 1)
            dx = max(56 - x, 0, x - (W - 57))
            dy = max(56 - y, 0, y - (H - 57))
            dist = math.hypot(dx, dy)
            if dist > 56.5:
                raw.extend((0, 0, 0, 0))
                continue
            alpha = 255 if dist <= 55.5 else int(255 * (56.5 - dist))
            t = 0.55 * nx + 0.45 * ny
            r = int(251 * (1 - t) + 35 * t)
            g = int(114 * (1 - t) + 173 * t)
            b = int(153 * (1 - t) + 229 * t)
            ix, iy = x - 128, y - 140
            in_tv = abs(ix) <= 72 and abs(iy) <= 50 and math.hypot(max(abs(ix) - 54, 0), max(abs(iy) - 32, 0)) <= 18
            in_sc = abs(ix) <= 58 and abs(iy) <= 36 and math.hypot(max(abs(ix) - 46, 0), max(abs(iy) - 24, 0)) <= 12
            ant_l = abs((y - 72) - 0.85 * (x - 96)) <= 5 and 72 <= y <= 94 and 80 <= x <= 118
            ant_r = abs((y - 72) + 0.85 * (x - 160)) <= 5 and 72 <= y <= 94 and 138 <= x <= 176
            shaft = abs(ix) <= 9 and 118 <= y <= 148
            head = (142 <= y <= 165) and abs(ix) <= (165 - y) * 1.15
            if (in_tv and not in_sc) or ant_l or ant_r or shaft or head:
                r, g, b = 255, 255, 255
            raw.extend((r, g, b, alpha))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )
    with open(ICON_PATH, "wb") as f:
        f.write(png)


def safe_media_path(raw_name):
    name = os.path.basename(urllib.parse.unquote(raw_name))
    if not name or name.startswith(".") or name.startswith("_job_"):
        return None, None
    real_base = os.path.realpath(MEDIA_DIR)
    real_file = os.path.realpath(os.path.join(MEDIA_DIR, name))
    if os.path.commonpath([real_base, real_file]) != real_base:
        return None, None
    return name, real_file


def list_server_media(exts):
    if isinstance(exts, str):
        exts = (exts,)
    items = []
    for name in os.listdir(MEDIA_DIR):
        if name.startswith(".") or name.startswith("_job_"):
            continue
        if name.lower().endswith(exts):
            full = os.path.join(MEDIA_DIR, name)
            if os.path.isfile(full):
                st = os.stat(full)
                items.append({
                    "name": name,
                    "size": round(st.st_size / (1024 * 1024), 1),
                    "bytes": st.st_size,
                    "mtime": st.st_mtime,
                })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


def cleanup_disk():
    now = time.time()
    for name in os.listdir(MEDIA_DIR):
        full = os.path.join(MEDIA_DIR, name)
        if name.startswith("_job_") and os.path.isdir(full):
            try:
                if now - os.path.getmtime(full) > 1800:
                    shutil.rmtree(full, ignore_errors=True)
            except Exception:
                pass
    files = list_server_media((".mp4", ".mp3", ".m4a", ".wav"))
    total = sum(f["bytes"] for f in files)
    while total > 1200 * 1024 * 1024 and len(files) > 1:
        oldest = files.pop()
        _, p = safe_media_path(oldest["name"])
        if p and os.path.isfile(p):
            try:
                os.remove(p)
                total -= oldest["bytes"]
            except Exception:
                break


def fmt_dur(sec):
    if not sec:
        return ""
    sec = int(sec)
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def write_cookie_file(folder, cookies_txt):
    txt = (cookies_txt or os.environ.get("COOKIES_TXT") or "").strip()
    if not txt:
        return None
    cpath = os.path.join(folder, "cookies.txt")
    if "# Netscape HTTP Cookie File" not in txt:
        txt = "# Netscape HTTP Cookie File\n" + txt
    with open(cpath, "w", encoding="utf-8") as f:
        f.write(txt + "\n")
    try:
        os.chmod(cpath, 0o600)
    except Exception:
        pass
    return cpath


def search_videos(platform, query, cookies_txt=""):
    query = query.strip()
    if not query:
        return []
    ytdlp = find_bin("yt-dlp")
    spec = f"bilisearch8:{query}" if platform == "bilibili" else f"ytsearch8:{query}"
    with tempfile.TemporaryDirectory() as td:
        cpath = write_cookie_file(td, cookies_txt)
        cmd = [ytdlp, "--no-cache-dir", "--flat-playlist", "-J", "--no-warnings"]
        if cpath:
            cmd.extend(["--cookies", cpath])
        cmd.append(spec)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, env=ENV, timeout=25)
            if r.returncode != 0 and platform == "bilibili":
                cmd2 = [ytdlp, "--no-cache-dir", "--flat-playlist", "-J", "--no-warnings"]
                if cpath:
                    cmd2.extend(["--cookies", cpath])
                cmd2.append(f"ytsearch8:site:bilibili.com {query}")
                r = subprocess.run(cmd2, capture_output=True, text=True, env=ENV, timeout=25)
            if r.returncode != 0 or not r.stdout.strip():
                return []
            data = json.loads(r.stdout)
            out = []
            for e in data.get("entries") or []:
                if not e:
                    continue
                vid = e.get("id") or ""
                url = e.get("url") or e.get("webpage_url") or ""
                if url and not url.startswith("http"):
                    if platform == "bilibili" and vid.startswith("BV"):
                        url = f"https://www.bilibili.com/video/{vid}"
                    else:
                        url = f"https://www.youtube.com/watch?v={vid}"
                thumb = e.get("thumbnail") or ""
                if not thumb and e.get("thumbnails"):
                    thumb = e["thumbnails"][-1].get("url", "")
                if not thumb and vid and "youtube.com" in url:
                    thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                if thumb.startswith("//"):
                    thumb = "https:" + thumb
                out.append({
                    "id": vid,
                    "title": e.get("title") or "Video",
                    "url": url,
                    "thumb": thumb,
                    "duration": fmt_dur(e.get("duration")),
                    "channel": e.get("uploader") or e.get("channel") or platform.title(),
                })
            return out
        except Exception:
            return []


def exec_ytdlp_attempt(job_id, cmd, custom_env=None):
    last_err = ""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=custom_env or ENV)
    with LOCK:
        JOBS[job_id]["proc"] = proc
    for line in proc.stdout:
        line = line.strip()
        if "[Merger]" in line or "[ExtractAudio]" in line:
            with LOCK:
                JOBS[job_id].update(status="កំពុងរៀបចំហ្វាល...", pct=98, eta="")
        elif "[download]" in line and "%" in line:
            pm = re.search(r"([\d.]+)%", line)
            sm = re.search(r"at\s+(\S+)", line)
            em = re.search(r"ETA\s+(\S+)", line)
            with LOCK:
                if pm:
                    JOBS[job_id]["pct"] = min(97.0, float(pm.group(1)))
                if sm:
                    JOBS[job_id]["speed"] = sm.group(1)
                if em:
                    JOBS[job_id]["eta"] = em.group(1)
                JOBS[job_id]["status"] = "កំពុងទាញយក..."
        elif line.startswith("ERROR:"):
            last_err = line
    rc = proc.wait()
    return rc, last_err


def run_dl(job_id, raw, q, cookies_txt=""):
    cleanup_disk()
    m = re.search(r"https?://\S+", raw)
    if not m:
        with LOCK:
            JOBS[job_id].update(running=False, status="លីងមិនត្រឹមត្រូវ", error="រកមិនឃើញលីង https:// ទេ")
        return
    url = m.group(0).replace("/en/video/", "/video/")

    jdir = JOBS[job_id]["dir"]
    cpath = write_cookie_file(jdir, cookies_txt)
    out_tpl = os.path.join(jdir, "%(title).65B.%(ext)s")

    base_cmd = [
        find_bin("yt-dlp"),
        "--no-playlist",
        "--no-cache-dir",
        "--windows-filenames",
        "--concurrent-fragments",
        "1",
        "--buffer-size",
        "16K",
        "--newline",
        "-o",
        out_tpl,
    ]
    ff_bin = find_bin("ffmpeg")
    if os.path.isfile(ff_bin):
        base_cmd.extend(["--ffmpeg-location", ff_bin])

    if q == "mp3":
        base_cmd.extend(["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "192K"])
    else:
        res_target = q if q in ("360", "480", "720", "1080") else "480"
        base_cmd.extend([
            "-f",
            "bv*+ba/b",
            "-S",
            f"res:{res_target},vcodec:h264,acodec:m4a,ext:mp4:m4a",
            "--merge-output-format",
            "mp4",
        ])

    is_yt = ("youtube.com" in url or "youtu.be" in url)

    try:
        attempts = []
        if is_yt:
            if cpath:
                # 1) Default clients minus web_embedded with cookies + Deno
                attempts.append(("កំពុងទាញយក...", base_cmd + ["--cookies", cpath, "--extractor-args", "youtube:player_client=default,-web_embedded", url]))
                # 2) Logged-out modern clients WITH Deno (rescues expired/signed-out cookies & SABR blocks!)
                attempts.append(("កំពុងសាកផ្លូវទី២ (មិនបាច់ Cookies)...", base_cmd + ["--extractor-args", "youtube:player_client=tv_samsung,ios_producer,visionos,mweb", url]))
                # 3) Mobile web + TV with cookies (for age-restricted videos)
                attempts.append(("កំពុងសាកផ្លូវទី៣ (mweb)...", base_cmd + ["--cookies", cpath, "--extractor-args", "youtube:player_client=mweb,tv_samsung", url]))
            else:
                attempts.append(("កំពុងទាញយក...", base_cmd + ["--extractor-args", "youtube:player_client=tv_samsung,ios_producer,visionos,mweb", url]))
                attempts.append(("កំពុងសាកផ្លូវទី២...", base_cmd + [url]))
        else:
            cmd0 = base_cmd + (["--cookies", cpath] if cpath else []) + [url]
            attempts.append(("កំពុងទាញយក...", cmd0))

        rc, last_err = 1, ""
        for idx, (label, cmd_try) in enumerate(attempts):
            if idx > 0:
                with LOCK:
                    JOBS[job_id].update(status=label, error="")
            rc, last_err = exec_ytdlp_attempt(job_id, cmd_try)
            # Check if output file was created
            if rc == 0 and any(not f.startswith(".") and not f.endswith(".txt") and not f.endswith(".part") for f in os.listdir(jdir)):
                break

        if cpath and os.path.isfile(cpath):
            try:
                os.remove(cpath)
            except Exception:
                pass

        target_exts = (".mp3",) if q == "mp3" else (".mp4", ".mkv", ".webm")
        found_file = ""
        final_bytes = 0
        if os.path.isdir(jdir):
            cands = [f for f in os.listdir(jdir) if f.lower().endswith(target_exts) and not f.startswith(".")]
            if cands:
                raw_fn = cands[0]
                src_p = os.path.join(jdir, raw_fn)
                # Ensure .mp4 extension if video
                if q != "mp3" and not raw_fn.lower().endswith(".mp4"):
                    mp4_fn = os.path.splitext(raw_fn)[0] + ".mp4"
                    mp4_p = os.path.join(jdir, mp4_fn)
                    subprocess.run([find_bin("ffmpeg"), "-y", "-i", src_p, "-c", "copy", mp4_p], capture_output=True, env=ENV)
                    if os.path.isfile(mp4_p):
                        raw_fn, src_p = mp4_fn, mp4_p
                dst_p = os.path.join(MEDIA_DIR, raw_fn)
                shutil.move(src_p, dst_p)
                found_file = raw_fn
                final_bytes = os.path.getsize(dst_p)
            shutil.rmtree(jdir, ignore_errors=True)

        with LOCK:
            JOBS[job_id]["proc"] = None
            JOBS[job_id]["running"] = False
            JOBS[job_id]["ts"] = time.time()
            if rc == 0 and found_file:
                JOBS[job_id].update(
                    pct=100,
                    speed="",
                    eta="",
                    file=found_file,
                    bytes=final_bytes,
                    kind="audio" if found_file.lower().endswith(".mp3") else "video",
                    error="",
                    status="ដោនរួចរាល់!",
                )
            else:
                if "Sign in to confirm" in last_err:
                    friendly = "YouTube ទាមទារ Cookies ថ្មី។ សូមចុចប៊ូតុង «🔑 Cookies» នៅជ្រុងលើស្តាំដើម្បីដាក់ Cookies!"
                    JOBS[job_id].update(status="ត្រូវការ Cookies", error=friendly)
                elif "File is larger than max-filesize" in last_err:
                    JOBS[job_id].update(status="វីដេអូធំពេក", error="វីដេអូនេះធំជាង 450MB សូមប្តូរគុណភាពទៅ 360p ឬ MP3 សុទ្ធ!")
                else:
                    JOBS[job_id].update(status="មានបញ្ហា", error=last_err or "មិនអាចទាញយកលីងនេះបានទេ")
    except Exception as e:
        shutil.rmtree(jdir, ignore_errors=True)
        with LOCK:
            JOBS[job_id].update(running=False, proc=None, status="មានបញ្ហា", error=str(e))


MANIFEST = json.dumps({
    "name": "Media Hub",
    "short_name": "Media Hub",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#111319",
    "theme_color": "#111319",
    "icons": [{"src": "/icon.png", "sizes": "256x256", "type": "image/png"}],
})

SW_JS = """const CACHE = 'mediahub-shell-v4';
const ASSETS = ['/', '/manifest.json', '/icon.png'];
self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET') return;
  if (ASSETS.includes(u.pathname)) {
    e.respondWith(
      fetch(e.request).then(r => {
        const cp = r.clone();
        caches.open(CACHE).then(c => c.put(e.request, cp));
        return r;
      }).catch(() => caches.match(e.request))
    );
  }
});
"""

HTML = """<!doctype html>
<html lang="km">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="Media Hub">
<meta name="theme-color" content="#111319">
<link rel="apple-touch-icon" href="/icon.png">
<link rel="manifest" href="/manifest.json">
<title>Media Hub</title>
<style>
*{box-sizing:border-box;font-family:-apple-system,BlinkMacSystemFont,"SF Pro Display","Khmer Sangam MN",sans-serif;-webkit-tap-highlight-color:transparent}
body{margin:0;background:radial-gradient(circle at top right,#261c2e,#111319 60%);color:#f2f4f8;min-height:100vh;padding:max(14px,env(safe-area-inset-top)) 14px calc(86px + env(safe-area-inset-bottom))}
.wrap{max-width:520px;margin:0 auto}
.hdr{display:flex;align-items:center;justify-content:space-between;gap:8px;margin:4px 0 12px}
.hdr-l{display:flex;align-items:center;gap:10px;min-width:0}
.logo{width:38px;height:38px;border-radius:11px;object-fit:cover;box-shadow:0 6px 16px rgba(251,114,153,.35);flex-shrink:0}
h1{margin:0;font-size:17.5px}.sub{font-size:11px;color:#9aa3b5;margin-top:1px}
.hdr-r{display:flex;align-items:center;gap:6px;flex-shrink:0}
.badge{font-size:10.5px;padding:5px 9px;border-radius:99px;background:rgba(35,173,229,.14);color:#6ad2ff;border:1px solid rgba(35,173,229,.3);cursor:pointer;white-space:nowrap}
.card{background:rgba(28,31,42,.92);border:1px solid rgba(255,255,255,.09);border-radius:20px;padding:15px;box-shadow:0 20px 50px rgba(0,0,0,.45)}
.pills{display:flex;gap:6px;overflow-x:auto;padding-bottom:4px;margin-bottom:11px}
.pill{border:1px solid rgba(255,255,255,.12);background:rgba(255,255,255,.05);color:#cfd6e4;padding:6px 13px;border-radius:99px;font-size:12px;font-weight:600;cursor:pointer;white-space:nowrap}
.pill.active{background:linear-gradient(90deg,#fb7299,#23ade5);color:#fff;border-color:transparent}
.row{display:flex;gap:7px;margin-bottom:10px}
input[type=text],textarea{flex:1;min-width:0;width:100%;padding:10px 12px;border-radius:11px;border:1px solid rgba(255,255,255,.14);background:#151821;color:#fff;font-size:13.5px;outline:none}
input[type=text]:focus,textarea:focus{border-color:#23ade5}
select{flex:1;width:100%;padding:9px 10px;border-radius:11px;border:1px solid rgba(255,255,255,.14);background:#151821;color:#fff;font-size:13px}
button,.btn-a{border:none;border-radius:10px;padding:9px 12px;font-weight:600;cursor:pointer;font-size:12.5px;text-decoration:none;text-align:center}
.btn-ghost{background:rgba(255,255,255,.09);color:#e7ecf5}
.btn-main{background:linear-gradient(90deg,#fb7299,#23ade5);color:#fff;box-shadow:0 6px 18px rgba(35,173,229,.25)}
.btn-main:disabled{opacity:.5}
.feed-card{display:flex;gap:10px;background:rgba(0,0,0,.26);border:1px solid rgba(255,255,255,.07);border-radius:13px;padding:8px;margin-bottom:9px;align-items:center}
.fthumb-w{position:relative;width:118px;height:68px;flex-shrink:0;border-radius:9px;overflow:hidden;background:#0d0f15;cursor:pointer}
.fthumb{width:100%;height:100%;object-fit:cover}
.fdur{position:absolute;right:4px;bottom:4px;background:rgba(0,0,0,.78);color:#fff;font-size:10px;padding:1px 5px;border-radius:4px}
.fmeta{flex:1;min-width:0}
.ftitle{font-size:12.5px;font-weight:600;color:#eef2f7;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;line-height:1.3}
.fchan{font-size:10.5px;color:#8e98ad;margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fdl{width:36px;height:36px;border-radius:50%;background:linear-gradient(135deg,#fb7299,#23ade5);color:#fff;font-size:15px;display:flex;align-items:center;justify-content:center;flex-shrink:0;padding:0;box-shadow:0 4px 12px rgba(251,114,153,.35)}
.prog{margin-bottom:12px;background:rgba(0,0,0,.32);border-radius:12px;padding:11px;border:1px solid rgba(35,173,229,.3);display:none}
.bar-bg{height:7px;background:#0e1017;border-radius:99px;overflow:hidden;margin:7px 0}
.bar{height:100%;width:0%;background:linear-gradient(90deg,#fb7299,#23ade5);transition:width .25s}
.meta{display:flex;justify-content:space-between;font-size:11.5px;color:#aeb7c8}
.err{color:#ff8ea0;font-size:12px;margin-top:6px;line-height:1.45}
.item{display:flex;align-items:center;gap:8px;background:rgba(0,0,0,.24);border:1px solid rgba(255,255,255,.07);border-radius:10px;padding:6px 8px;margin-bottom:6px}
.iico{font-size:15px;flex-shrink:0}
.iinfo{flex:1;min-width:0;cursor:pointer}
.iname{font-size:12px;font-weight:600;color:#eef2f7;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin:0}
.isize{font-size:10px;color:#8e98ad;margin-top:1px}
.acts{display:flex;align-items:center;gap:4px;flex-shrink:0}
.acts button,.acts a{padding:5px 7px;font-size:11px;border-radius:7px;min-width:26px;line-height:1}
.b-play{background:#23ade5;color:#fff}
.b-mp3{background:#fb7299;color:#fff}
.b-save{background:rgba(255,255,255,.12);color:#fff}
.b-del{background:rgba(225,75,99,.2);color:#ff8ca0}
.player-box{margin-bottom:11px;background:#0b0d13;border-radius:13px;padding:9px;display:none}
video,audio,iframe{width:100%;border-radius:9px;border:none}
.slider-row{margin-bottom:11px}
.slider-lbl{display:flex;justify-content:space-between;font-size:12px;margin-bottom:4px;color:#dce3ee}
input[type=range]{width:100%;accent-color:#23ade5}
.presets{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0 12px}
.presets button{background:rgba(255,255,255,.09);color:#e7ecf5;font-size:11.5px;padding:6px 10px;border-radius:99px}
.export-box{margin-top:11px;background:rgba(35,173,229,.12);border:1px solid rgba(35,173,229,.35);border-radius:12px;padding:10px;display:none}
.modal-bg{position:fixed;inset:0;background:rgba(0,0,0,.7);backdrop-filter:blur(6px);z-index:60;display:none;align-items:center;justify-content:center;padding:16px}
.modal{width:100%;max-width:460px;background:#1c1f2a;border:1px solid rgba(255,255,255,.14);border-radius:18px;padding:16px}
.toast{position:fixed;top:max(14px,env(safe-area-inset-top));left:50%;transform:translateX(-50%);background:rgba(20,24,34,.96);border:1px solid rgba(35,173,229,.45);color:#fff;padding:8px 14px;border-radius:99px;font-size:12px;z-index:70;display:none;box-shadow:0 8px 24px rgba(0,0,0,.5);white-space:nowrap}
.page{display:none}.page.active{display:block}
.nav{position:fixed;bottom:0;left:0;right:0;background:rgba(20,23,32,.96);backdrop-filter:blur(14px);border-top:1px solid rgba(255,255,255,.1);display:flex;justify-content:space-around;padding:7px 6px max(10px,env(safe-area-inset-bottom));z-index:20}
.nav button{background:none;color:#8e98ad;font-size:11px;padding:4px 10px;display:flex;flex-direction:column;align-items:center;gap:2px;border-radius:10px;position:relative}
.nav button.active{color:#23ade5}
.ico{font-size:18px}
.dot{position:absolute;top:2px;right:10px;width:7px;height:7px;border-radius:50%;background:#fb7299;display:none}
</style>
</head>
<body>
<div id="toast" class="toast"></div>

<div id="ckModal" class="modal-bg">
  <div class="modal">
    <div class="iname" style="font-size:15px;margin-bottom:6px">🔑 Cookies (ដាក់តែម្តងទុកចោលរហូត)</div>
    <div class="sub" style="line-height:1.5;margin-bottom:10px">
      ប្រអប់នេះសម្រាប់តែកូដ Cookies ពីកុំព្យូទ័រប៉ុណ្ណោះ (<b>មិនមែនកន្លែងដាក់លីងវីដេអូទេ</b>)៖
    </div>
    <textarea id="ckText" rows="6" placeholder="# Netscape HTTP Cookie File..."></textarea>
    <div class="row" style="margin-top:10px;margin-bottom:0">
      <button class="b-del" onclick="clearCookies()">លុប</button>
      <button class="btn-ghost" style="flex:1" onclick="closeCk()">បិទ</button>
      <button class="btn-main" style="flex:1" onclick="saveCookies()">រក្សាទុក</button>
    </div>
  </div>
</div>

<div class="wrap">
  <div class="hdr">
    <div class="hdr-l">
      <img class="logo" src="/icon.png" alt="logo">
      <div><h1>Media Hub</h1><div class="sub">រក្សាទុកផ្ទាល់ក្នុង iPhone & Cloud</div></div>
    </div>
    <div class="hdr-r">
      <button id="ckBtn" class="badge" onclick="openCk()">🔑 Cookies</button>
      <span id="srvBadge" class="badge">Offline Ready</span>
    </div>
  </div>

  <!-- TAB 1: BROWSE -->
  <div id="p-browse" class="page active card">
    <div class="pills">
      <button class="pill active" onclick="setPlat('youtube',this)">YouTube</button>
      <button class="pill" onclick="setPlat('bilibili',this)">Bilibili</button>
      <button class="pill" onclick="setPlat('tiktok',this)">TikTok</button>
      <button class="pill" onclick="setPlat('facebook',this)">Facebook</button>
    </div>
    <div class="row">
      <input id="qInput" type="text" placeholder="វាយឈ្មោះវីដេអូ ឬ Paste លីងទីនេះ..." onkeydown="if(event.key==='Enter')handleGo()">
      <button class="btn-ghost" onclick="pasteBox()">Paste</button>
    </div>
    <div class="row">
      <select id="qSel" style="max-width:165px">
        <option value="360">360p (វីដេអូវែង/លឿន)</option>
        <option value="480" selected>480p (សន្សំទំហំ)</option>
        <option value="720">720p HD</option>
        <option value="1080">1080p Full HD</option>
        <option value="mp3">🎵 ទាញជា MP3 ផ្ទាល់</option>
      </select>
      <button class="btn-main" style="flex:1" onclick="handleGo()">⬇ ទាញយក / ស្វែងរក</button>
    </div>
    <div id="prevBox" class="player-box">
      <div class="iname" id="prevTitle" style="margin-bottom:6px"></div>
      <div id="prevFrame"></div>
    </div>
    <div id="feedBox">
      <div class="sub" style="text-align:center;padding:18px 8px">Paste លីងវីដេអូក្នុងប្រអប់ខាងលើ រួចចុច «⬇ ទាញយក / ស្វែងរក» ពេលដោនចប់វានឹងលោតចូលផ្ទាំង «កន្លែងដោនរួច» ដោយស្វ័យប្រវត្តិ</div>
    </div>
  </div>

  <!-- TAB 2: VIDEOS -->
  <div id="p-vid" class="page card">
    <div id="dlProg" class="prog">
      <div class="meta"><span id="st">កំពុងទាញយក...</span><span id="pc">0%</span></div>
      <div class="bar-bg"><div id="bar" class="bar"></div></div>
      <div class="meta"><span id="sp">—</span><span id="et">—</span></div>
      <div id="dlErr" class="err"></div>
    </div>
    <div class="row" style="margin-bottom:8px">
      <input id="upVid" type="file" accept="video/*" style="display:none" onchange="importLocalFile(this,'video')">
      <button class="btn-ghost" style="flex:1" onclick="document.getElementById('upVid').click()">+ បញ្ចូលពីទូរស័ព្ទ</button>
      <button class="btn-ghost" onclick="renderLibrary()">↻ ធ្វើបច្ចុប្បន្នភាព</button>
    </div>
    <div id="vbox" class="player-box">
      <div class="iname" id="vtitle" style="margin-bottom:6px"></div>
      <video id="vplayer" controls playsinline></video>
    </div>
    <div id="vlist"><div class="sub">មិនទាន់មានវីដេអូក្នុងអែបទេ</div></div>
  </div>

  <!-- TAB 3: MP3 -->
  <div id="p-mp3" class="page card">
    <div class="row" style="margin-bottom:8px">
      <input id="upAud1" type="file" accept="audio/*,.mp3,.m4a,.wav" style="display:none" onchange="importLocalFile(this,'audio')">
      <button class="btn-ghost" style="flex:1" onclick="document.getElementById('upAud1').click()">+ បញ្ចូលបទពីទូរស័ព្ទ</button>
      <button class="btn-ghost" onclick="renderLibrary()">↻</button>
    </div>
    <div id="abox" class="player-box">
      <div class="iname" id="atitle" style="margin-bottom:6px"></div>
      <audio id="aplayer" controls playsinline></audio>
    </div>
    <div id="alist"><div class="sub">មិនទាន់មានបទសំឡេងទេ</div></div>
  </div>

  <!-- TAB 4: MIXER -->
  <div id="p-mix" class="page card">
    <div class="iname" style="margin-bottom:7px">កន្លែងសារ៉េសំឡេង & Export</div>
    <div class="row">
      <select id="mixTrack" onchange="selectMixTrack(this.value)">
        <option value="">— ជ្រើសរើសបទដើម្បីសារ៉េ —</option>
      </select>
    </div>
    <div class="row">
      <input id="upAud2" type="file" accept="audio/*,.mp3,.m4a,.wav" style="display:none" onchange="importLocalFile(this,'audio',true)">
      <button class="btn-ghost" style="flex:1" onclick="document.getElementById('upAud2').click()">+ Upload បទ</button>
      <button class="b-play" onclick="playSelectedMix()">▶ ស្តាប់សាក</button>
    </div>
    <div id="mbox" class="player-box">
      <div class="iname" id="mtitle" style="margin-bottom:6px"></div>
      <audio id="mplayer" controls playsinline crossorigin="anonymous"></audio>
    </div>
    <div class="presets">
      <button onclick="applyPreset(0,0,0,1,1)">ធម្មតា</button>
      <button onclick="applyPreset(8,0,2,1.2,1)">បាសខ្លាំង</button>
      <button onclick="applyPreset(-3,5,4,1.3,1)">សំឡេងនិយាយច្បាស់</button>
      <button onclick="applyPreset(0,0,0,1,1.25)">1.25x</button>
    </div>
    <div class="slider-row">
      <div class="slider-lbl"><span>Bass (សំឡេងធ្ងន់)</span><span id="lbass">0 dB</span></div>
      <input id="bass" type="range" min="-12" max="12" step="1" value="0" oninput="updateEQ()">
    </div>
    <div class="slider-row">
      <div class="slider-lbl"><span>Mid (សំឡេងកណ្តាល/មនុស្ស)</span><span id="lmid">0 dB</span></div>
      <input id="mid" type="range" min="-12" max="12" step="1" value="0" oninput="updateEQ()">
    </div>
    <div class="slider-row">
      <div class="slider-lbl"><span>Treble (សំឡេងស្រួច)</span><span id="ltreble">0 dB</span></div>
      <input id="treble" type="range" min="-12" max="12" step="1" value="0" oninput="updateEQ()">
    </div>
    <div class="slider-row">
      <div class="slider-lbl"><span>Volume Boost</span><span id="lgain">100%</span></div>
      <input id="gain" type="range" min="0.1" max="2" step="0.05" value="1" oninput="updateEQ()">
    </div>
    <div class="slider-row">
      <div class="slider-lbl"><span>Speed (ល្បឿន)</span><span id="lspeed">1.00x</span></div>
      <input id="speed" type="range" min="0.5" max="2" step="0.05" value="1" oninput="updateEQ()">
    </div>
    <div class="row">
      <button class="btn-ghost" style="flex:1" onclick="applyPreset(0,0,0,1,1)">Reset</button>
      <button id="expBtn" class="btn-main" style="flex:2" onclick="exportMix()">Export យកចេញក្រៅ</button>
    </div>
    <div id="expRes" class="export-box">
      <div class="iname" id="expName"></div>
      <div class="acts" style="margin-top:7px">
        <button id="expShare" class="b-play" style="padding:7px 12px">↗ ស៊ែរ / Save</button>
        <button id="expDl" class="b-save" style="padding:7px 12px">↓ ទាញចូល Files</button>
      </div>
    </div>
  </div>
</div>

<nav class="nav">
  <button id="nb-browse" class="active" onclick="goTab('browse',this)"><span class="ico">🧭</span>មើលវីដេអូ</button>
  <button id="nb-vid" onclick="goTab('vid',this)"><span id="dlDot" class="dot"></span><span class="ico">🎬</span>កន្លែងដោនរួច</button>
  <button id="nb-mp3" onclick="goTab('mp3',this)"><span class="ico">🎵</span>MP3</button>
  <button id="nb-mix" onclick="goTab('mix',this)"><span class="ico">🎚️</span>សារ៉េសំឡេង</button>
</nav>

<script>
if('serviceWorker' in navigator){ navigator.serviceWorker.register('/sw.js').catch(()=>{}); }

let curPlat='youtube', activeJob=null, activeUrlObj=null, unifiedItems=[];
let audioCtx=null, bassF=null, midF=null, trebleF=null, gainN=null, srcAttached=false;

function updateCkBadge(){
  const has=!!(localStorage.getItem('mh_cookies')||'').trim();
  const b=document.getElementById('ckBtn');
  b.textContent=has?'🔑 Cookies ✓':'🔑 Cookies';
  b.style.color=has?'#6dffb3':'#ffd36d';
}
function openCk(){
  document.getElementById('ckText').value=localStorage.getItem('mh_cookies')||'';
  document.getElementById('ckModal').style.display='flex';
}
function closeCk(){ document.getElementById('ckModal').style.display='none'; }
function saveCookies(){
  const val=document.getElementById('ckText').value.trim();
  if(val && /^https?:\/\//i.test(val) && !val.includes('\t')){
    alert('នេះជាលីងវីដេអូ មិនមែនកូដ Cookies ទេ! សូមដាក់លីងវីដេអូនៅប្រអប់អេក្រង់ដើមវិញ។');
    return;
  }
  localStorage.setItem('mh_cookies',val);
  updateCkBadge(); closeCk(); showToast('បានរក្សាទុក Cookies!');
}
function clearCookies(){
  localStorage.removeItem('mh_cookies'); document.getElementById('ckText').value='';
  updateCkBadge(); closeCk(); showToast('បានលុប Cookies');
}
updateCkBadge();

function showToast(msg){
  const t=document.getElementById('toast');
  t.textContent=msg; t.style.display='block';
  clearTimeout(window._tt); window._tt=setTimeout(()=>t.style.display='none',3000);
}

/* ---- iOS-Safe IndexedDB (ArrayBuffer instead of network Blob) ---- */
function openDB(){
  return new Promise((res,rej)=>{
    const req=indexedDB.open('MediaHubPhoneDB_v2',1);
    req.onupgradeneeded=e=>{
      const db=e.target.result;
      if(!db.objectStoreNames.contains('media')) db.createObjectStore('media',{keyPath:'name'});
    };
    req.onsuccess=e=>res(e.target.result);
    req.onerror=e=>rej(e.target.error);
  });
}
async function dbPut(item){
  const db=await openDB();
  return new Promise((res,rej)=>{
    const tx=db.transaction('media','readwrite');
    tx.objectStore('media').put(item);
    tx.oncomplete=()=>res(item);
    tx.onerror=e=>rej(e.target.error);
  });
}
async function dbAll(){
  try{
    const db=await openDB();
    return await new Promise((res,rej)=>{
      const req=db.transaction('media','readonly').objectStore('media').getAll();
      req.onsuccess=()=>res((req.result||[]).sort((a,b)=>b.created-a.created));
      req.onerror=e=>rej(e.target.error);
    });
  }catch{ return []; }
}
async function dbGet(name){
  try{
    const db=await openDB();
    return await new Promise((res,rej)=>{
      const req=db.transaction('media','readonly').objectStore('media').get(name);
      req.onsuccess=()=>res(req.result);
      req.onerror=e=>rej(e.target.error);
    });
  }catch{ return null; }
}
async function dbDel(name){
  try{
    const db=await openDB();
    await new Promise((res,rej)=>{
      const tx=db.transaction('media','readwrite');
      tx.objectStore('media').delete(name);
      tx.oncomplete=()=>res();
      tx.onerror=e=>rej(e.target.error);
    });
  }catch{}
}

async function saveBufferToPhone(name, kind, type, arrayBuf){
  await dbPut({
    name,
    kind,
    type,
    size: (arrayBuf.byteLength / (1024 * 1024)).toFixed(1),
    buffer: arrayBuf,
    created: Date.now()
  });
}

async function pingServer(){
  const b=document.getElementById('srvBadge');
  try{
    const r=await fetch('/ping');
    if(r.ok){ b.textContent='Cloud Online'; b.style.color='#6dffb3'; }
  }catch{ b.textContent='Offline Mode'; b.style.color='#ffd36d'; }
}
pingServer();

function goTab(id,btn){
  document.querySelectorAll('.page').forEach(p=>p.classList.remove('active'));
  document.querySelectorAll('.nav button').forEach(b=>b.classList.remove('active'));
  document.getElementById('p-'+id).classList.add('active');
  if(btn) btn.classList.add('active');
  if(id!=='browse') renderLibrary();
}

function setPlat(p,btn){
  curPlat=p;
  document.querySelectorAll('.pill').forEach(x=>x.classList.remove('active'));
  btn.classList.add('active');
  const box=document.getElementById('feedBox');
  if(p==='tiktok'||p==='facebook'){
    const link=p==='tiktok'?'https://www.tiktok.com':'https://m.facebook.com';
    box.innerHTML=`<div style="text-align:center;padding:16px 8px">
      <div class="sub" style="margin-bottom:10px">បើកមើលវីដេអូក្នុង ${p.toUpperCase()} រួច Copy Link ហើយត្រឡប់មកចុច Paste ក្នុងប្រអប់ខាងលើដើម្បីដោន</div>
      <a class="btn-a btn-main" href="${link}" target="_blank" style="display:inline-block;padding:10px 18px">បើក ${p.toUpperCase()}</a>
    </div>`;
  }
}

async function pasteBox(){
  try{
    const t=await navigator.clipboard.readText();
    if(t){ document.getElementById('qInput').value=t.trim(); return; }
  }catch{}
  const el=document.getElementById('qInput'); el.focus();
  showToast('សូមចុចសង្កត់ក្នុងប្រអប់ រួចរើស Paste');
}

async function handleGo(){
  const v=document.getElementById('qInput').value.trim();
  if(!v){ showToast('សូមវាយឈ្មោះវីដេអូ ឬ Paste លីងសិន'); return; }
  if(v.includes('# Netscape HTTP Cookie') || v.includes('cookie_spec.html')){
    alert('នេះជាអត្ថបទ Cookies មិនមែនលីងវីដេអូទេ! សូម Copy លីងវីដេអូពី YouTube ឬ Bilibili មកដាក់វិញ។');
    document.getElementById('qInput').value='';
    return;
  }
  if(/https?:\/\//i.test(v)) startDownload(v);
  else doSearch(v);
}

async function doSearch(q){
  const box=document.getElementById('feedBox');
  box.innerHTML='<div class="sub" style="text-align:center;padding:18px">កំពុងស្វែងរកវីដេអូ...</div>';
  try{
    const r=await fetch('/search',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({p:curPlat,q,cookies:localStorage.getItem('mh_cookies')||''})});
    const d=await r.json();
    if(!d.items||!d.items.length){
      box.innerHTML='<div class="sub" style="text-align:center;padding:18px">រកមិនឃើញទេ សូមសាកពាក្យផ្សេង ឬ Paste លីងផ្ទាល់</div>';
      return;
    }
    box.innerHTML='';
    for(const it of d.items){
      const c=document.createElement('div'); c.className='feed-card';
      const tw=document.createElement('div'); tw.className='fthumb-w';
      tw.onclick=()=>previewItem(it);
      const im=document.createElement('img'); im.className='fthumb'; im.src=it.thumb||'/icon.png'; im.loading='lazy';
      tw.appendChild(im);
      if(it.duration){ const du=document.createElement('span'); du.className='fdur'; du.textContent=it.duration; tw.appendChild(du); }
      const m=document.createElement('div'); m.className='fmeta'; m.onclick=()=>previewItem(it);
      const ti=document.createElement('div'); ti.className='ftitle'; ti.textContent=it.title;
      const ch=document.createElement('div'); ch.className='fchan'; ch.textContent=it.channel;
      m.append(ti,ch);
      const dl=document.createElement('button'); dl.className='fdl'; dl.textContent='⬇';
      dl.onclick=(e)=>{ e.stopPropagation(); startDownload(it.url); };
      c.append(tw,m,dl); box.appendChild(c);
    }
  }catch{
    box.innerHTML='<div class="sub" style="text-align:center;padding:18px">Server កំពុងភ្ញាក់ សូមចុចម្តងទៀតក្រោយ ១៥ វិនាទី</div>';
  }
}

function previewItem(it){
  const box=document.getElementById('prevBox'), fr=document.getElementById('prevFrame');
  document.getElementById('prevTitle').textContent=it.title;
  if(it.url.includes('youtube.com/watch?v=')){
    const vid=new URL(it.url).searchParams.get('v');
    box.style.display='block';
    fr.innerHTML=`<iframe height="200" src="https://www.youtube.com/embed/${vid}?autoplay=1&playsinline=1" allow="autoplay;encrypted-media" allowfullscreen></iframe>`;
  } else {
    window.open(it.url,'_blank');
  }
}

async function startDownload(url){
  const qVal=document.getElementById('qSel').value;
  goTab(qVal==='mp3'?'mp3':'vid', document.getElementById(qVal==='mp3'?'nb-mp3':'nb-vid'));
  if(qVal==='mp3') goTab('vid', document.getElementById('nb-vid'));
  document.getElementById('dlDot').style.display='block';
  document.getElementById('dlProg').style.display='block';
  document.getElementById('st').textContent='កំពុងភ្ជាប់ទៅ Server...';
  document.getElementById('pc').textContent='0%';
  document.getElementById('bar').style.width='0%';
  document.getElementById('dlErr').textContent='';
  try{
    const r=await fetch('/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url,q:qVal,cookies:localStorage.getItem('mh_cookies')||''})});
    const d=await r.json();
    if(d.job){ activeJob=d.job; pollJob(); }
  }catch{
    document.getElementById('dlErr').textContent='មិនអាចភ្ជាប់ Server បានទេ សូមសាកម្តងទៀត';
  }
}

async function pollJob(){
  if(!activeJob) return;
  try{
    const r=await fetch('/status?job='+encodeURIComponent(activeJob));
    const d=await r.json();
    document.getElementById('st').textContent=d.status||'កំពុងទាញយក...';
    document.getElementById('pc').textContent=Math.round(d.pct||0)+'%';
    document.getElementById('bar').style.width=(d.pct||0)+'%';
    document.getElementById('sp').textContent=d.speed||'—';
    document.getElementById('et').textContent=d.eta?('នៅសល់ '+d.eta):'—';
    document.getElementById('dlErr').textContent=d.error||'';
    if(d.running){ setTimeout(pollJob,750); return; }

    document.getElementById('dlDot').style.display='none';
    const finishedJob=activeJob;
    activeJob=null;

    if(d.file){
      // Show file immediately from server list first!
      await renderLibrary();
      // Auto-cache into iPhone offline storage if <= 80MB using iOS-safe ArrayBuffer
      if((d.bytes||0) > 0 && (d.bytes||0) <= 80 * 1024 * 1024){
        try{
          document.getElementById('st').textContent='កំពុងរក្សាទុកចូលអង្គចងចាំ iPhone...';
          const fr=await fetch('/stream/'+encodeURIComponent(d.file));
          if(fr.ok){
            const ab=await fr.arrayBuffer();
            const isMp3=d.file.toLowerCase().endsWith('.mp3');
            await saveBufferToPhone(d.file, isMp3?'audio':'video', isMp3?'audio/mpeg':'video/mp4', ab);
          }
        }catch{}
      }
      document.getElementById('dlProg').style.display='none';
      if(d.file.toLowerCase().endsWith('.mp3')){
        goTab('mp3', document.getElementById('nb-mp3'));
      } else {
        await renderLibrary();
      }
      showToast('ដោនរួចរាល់៖ '+d.file);
    } else {
      await renderLibrary();
    }
  }catch{ setTimeout(pollJob,1500); }
}

async function importLocalFile(inp,kind,toMix=false){
  const f=inp.files[0]; if(!f) return;
  const ab=await f.arrayBuffer();
  await saveBufferToPhone(f.name, kind, f.type||(kind==='video'?'video/mp4':'audio/mpeg'), ab);
  inp.value='';
  await renderLibrary();
  showToast('បានបញ្ចូល '+f.name);
  if(toMix){ document.getElementById('mixTrack').value=f.name; selectMixTrack(f.name); }
}

async function getPlayableUrl(name){
  const loc=await dbGet(name);
  if(loc && loc.buffer){
    if(activeUrlObj) URL.revokeObjectURL(activeUrlObj);
    activeUrlObj=URL.createObjectURL(new Blob([loc.buffer],{type:loc.type}));
    return activeUrlObj;
  }
  return '/stream/'+encodeURIComponent(name);
}

async function getItemBlob(name){
  const loc=await dbGet(name);
  if(loc && loc.buffer) return new Blob([loc.buffer],{type:loc.type});
  const r=await fetch('/stream/'+encodeURIComponent(name));
  if(!r.ok) throw new Error('រកមិនឃើញហ្វាល');
  const ab=await r.arrayBuffer();
  const isAud=/\.(mp3|m4a|wav)$/i.test(name);
  const type=isAud?'audio/mpeg':'video/mp4';
  if(ab.byteLength <= 80*1024*1024){
    try{ await saveBufferToPhone(name,isAud?'audio':'video',type,ab); }catch{}
  }
  return new Blob([ab],{type});
}

async function playItem(name,isVid){
  const u=await getPlayableUrl(name);
  if(isVid){
    document.getElementById('vbox').style.display='block';
    document.getElementById('vtitle').textContent=name;
    const v=document.getElementById('vplayer'); v.src=u; v.play();
  } else {
    document.getElementById('abox').style.display='block';
    document.getElementById('atitle').textContent=name;
    const a=document.getElementById('aplayer'); a.src=u; a.play();
    if('mediaSession' in navigator) navigator.mediaSession.metadata=new MediaMetadata({title:name,artist:'Media Hub'});
  }
}

function audioBufferToWav(buffer){
  const numCh=buffer.numberOfChannels, sr=buffer.sampleRate, len=buffer.length;
  const bytesPerSample=2, blockAlign=numCh*bytesPerSample, dataSize=len*blockAlign;
  const ab=new ArrayBuffer(44+dataSize), dv=new DataView(ab);
  const wStr=(o,s)=>{ for(let i=0;i<s.length;i++) dv.setUint8(o+i,s.charCodeAt(i)); };
  wStr(0,'RIFF'); dv.setUint32(4,36+dataSize,true); wStr(8,'WAVE'); wStr(12,'fmt ');
  dv.setUint32(16,16,true); dv.setUint16(20,1,true); dv.setUint16(22,numCh,true);
  dv.setUint32(24,sr,true); dv.setUint32(28,sr*blockAlign,true);
  dv.setUint16(32,blockAlign,true); dv.setUint16(34,16,true); wStr(36,'data'); dv.setUint32(40,dataSize,true);
  const chans=[]; for(let c=0;c<numCh;c++) chans.push(buffer.getChannelData(c));
  let off=44;
  for(let i=0;i<len;i++){
    for(let c=0;c<numCh;c++){
      let s=Math.max(-1,Math.min(1,chans[c][i]));
      dv.setInt16(off,s<0?s*0x8000:s*0x7FFF,true); off+=2;
    }
  }
  return ab;
}

async function convertToMp3(name){
  showToast('កំពុងបំប្លែងជា MP3...');
  const stem=name.replace(/\.[^.]+$/,'');
  // Fast path: convert directly on server if present there!
  try{
    const sr=await fetch('/to_mp3_server',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});
    if(sr.ok){
      const d=await sr.json();
      if(d.ok && d.file){
        try{
          const mr=await fetch('/stream/'+encodeURIComponent(d.file));
          if(mr.ok) await saveBufferToPhone(d.file,'audio','audio/mpeg',await mr.arrayBuffer());
        }catch{}
        showToast('បំប្លែង MP3 រួចរាល់!');
        goTab('mp3', document.getElementById('nb-mp3'));
        return;
      }
    }
  }catch{}
  // Fallback: upload local buffer or decode locally
  try{
    const blob=await getItemBlob(name);
    const r=await fetch('/api/to_mp3',{method:'POST',headers:{'X-Filename':encodeURIComponent(name)},body:blob});
    if(r.ok){
      const ab=await r.arrayBuffer();
      await saveBufferToPhone(stem+'.mp3','audio','audio/mpeg',ab);
      showToast('បំប្លែង MP3 រួចរាល់!');
      goTab('mp3', document.getElementById('nb-mp3'));
      return;
    }
  }catch{}
  try{
    const blob=await getItemBlob(name);
    const AC=window.AudioContext||window.webkitAudioContext;
    const ctx=new AC();
    const buf=await ctx.decodeAudioData(await blob.arrayBuffer());
    const wavAb=audioBufferToWav(buf);
    await saveBufferToPhone(stem+'.wav','audio','audio/wav',wavAb);
    showToast('បំប្លែងសំឡេង Offline រួចរាល់!');
    goTab('mp3', document.getElementById('nb-mp3'));
  }catch{ alert('មិនអាចបំប្លែងហ្វាលនេះបានទេ'); }
}

async function saveFileToDevice(name){
  const loc=await dbGet(name);
  if(loc && loc.buffer){
    const u=URL.createObjectURL(new Blob([loc.buffer],{type:loc.type}));
    const a=document.createElement('a'); a.href=u; a.download=name; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(()=>URL.revokeObjectURL(u),4000);
  } else {
    window.location.href='/download/'+encodeURIComponent(name);
  }
}

async function shareItem(name){
  try{
    showToast('កំពុងរៀបចំហ្វាលសម្រាប់ស៊ែរ...');
    const blob=await getItemBlob(name);
    const file=new File([blob],name,{type:blob.type});
    if(navigator.canShare && navigator.canShare({files:[file]})){
      await navigator.share({files:[file],title:name});
      return;
    }
  }catch{}
  saveFileToDevice(name);
}

async function deleteItem(name){
  if(!confirm('លុប '+name+' មែនទេ?')) return;
  await dbDel(name);
  fetch('/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})}).catch(()=>{});
  setTimeout(renderLibrary,200);
}

function openInMixer(name){
  goTab('mix',document.getElementById('nb-mix'));
  setTimeout(async()=>{
    await renderLibrary();
    document.getElementById('mixTrack').value=name;
    await selectMixTrack(name);
    playSelectedMix();
  },120);
}

async function renderLibrary(){
  const localList=await dbAll();
  let srvVids=[], srvAuds=[];
  try{
    const r=await fetch('/files');
    if(r.ok){ const d=await r.json(); srvVids=d.videos||[]; srvAuds=d.audios||[]; }
  }catch{}

  const mapV=new Map(), mapA=new Map();
  for(const x of localList){
    if(x.kind==='video') mapV.set(x.name,{name:x.name,size:x.size,local:true});
    else mapA.set(x.name,{name:x.name,size:x.size,local:true});
  }
  for(const x of srvVids){
    if(!mapV.has(x.name)) mapV.set(x.name,{name:x.name,size:x.size,local:false});
  }
  for(const x of srvAuds){
    if(!mapA.has(x.name)) mapA.set(x.name,{name:x.name,size:x.size,local:false});
  }

  const vids=Array.from(mapV.values());
  const auds=Array.from(mapA.values());
  drawCompact('vlist',vids,true);
  drawCompact('alist',auds,false);

  const sel=document.getElementById('mixTrack');
  const prev=sel.value;
  sel.innerHTML='<option value="">— ជ្រើសរើសបទដើម្បីសារ៉េ —</option>';
  for(const a of auds){
    const o=document.createElement('option'); o.value=a.name; o.textContent=`${a.name} (${a.size} MB)`;
    sel.appendChild(o);
  }
  if(prev && auds.some(x=>x.name===prev)) sel.value=prev;
}

function drawCompact(elId,items,isVid){
  const box=document.getElementById(elId);
  if(!items.length){ box.innerHTML='<div class="sub">មិនទាន់មានហ្វាលទេ</div>'; return; }
  box.innerHTML='';
  for(const f of items){
    const d=document.createElement('div'); d.className='item';
    const ic=document.createElement('span'); ic.className='iico'; ic.textContent=isVid?'🎬':'🎵';
    const info=document.createElement('div'); info.className='iinfo'; info.onclick=()=>playItem(f.name,isVid);
    const n=document.createElement('div'); n.className='iname'; n.textContent=f.name;
    const sz=document.createElement('div'); sz.className='isize'; sz.textContent=`${f.size} MB • ${f.local?'📱 ក្នុងទូរស័ព្ទ':'☁️ Cloud'}`;
    info.append(n,sz);
    const a=document.createElement('div'); a.className='acts';
    const bp=document.createElement('button'); bp.className='b-play'; bp.textContent='▶'; bp.onclick=()=>playItem(f.name,isVid);
    const bm=document.createElement('button'); bm.className='b-mp3'; bm.textContent=isVid?'MP3':'🎚';
    bm.onclick=()=>isVid?convertToMp3(f.name):openInMixer(f.name);
    const bs=document.createElement('button'); bs.className='b-save'; bs.textContent='↓'; bs.onclick=()=>saveFileToDevice(f.name);
    const bsh=document.createElement('button'); bsh.className='b-save'; bsh.textContent='↗'; bsh.onclick=()=>shareItem(f.name);
    const bd=document.createElement('button'); bd.className='b-del'; bd.textContent='🗑'; bd.onclick=()=>deleteItem(f.name);
    a.append(bp,bm,bs,bsh,bd); d.append(ic,info,a); box.appendChild(d);
  }
}

function initMixAudio(){
  if(srcAttached) return;
  const el=document.getElementById('mplayer');
  const AC=window.AudioContext||window.webkitAudioContext;
  if(!AC) return;
  audioCtx=new AC();
  const src=audioCtx.createMediaElementSource(el);
  bassF=audioCtx.createBiquadFilter(); bassF.type='lowshelf'; bassF.frequency.value=120;
  midF=audioCtx.createBiquadFilter(); midF.type='peaking'; midF.frequency.value=1000; midF.Q.value=1;
  trebleF=audioCtx.createBiquadFilter(); trebleF.type='highshelf'; trebleF.frequency.value=7000;
  gainN=audioCtx.createGain();
  src.connect(bassF); bassF.connect(midF); midF.connect(trebleF); trebleF.connect(gainN); gainN.connect(audioCtx.destination);
  srcAttached=true; updateEQ();
}

function updateEQ(){
  const b=+document.getElementById('bass').value;
  const m=+document.getElementById('mid').value;
  const t=+document.getElementById('treble').value;
  const g=+document.getElementById('gain').value;
  const s=+document.getElementById('speed').value;
  document.getElementById('lbass').textContent=(b>0?'+':'')+b+' dB';
  document.getElementById('lmid').textContent=(m>0?'+':'')+m+' dB';
  document.getElementById('ltreble').textContent=(t>0?'+':'')+t+' dB';
  document.getElementById('lgain').textContent=Math.round(g*100)+'%';
  document.getElementById('lspeed').textContent=s.toFixed(2)+'x';
  if(bassF){ bassF.gain.value=b; midF.gain.value=m; trebleF.gain.value=t; gainN.gain.value=g; }
  document.getElementById('mplayer').playbackRate=s;
}

function applyPreset(b,m,t,g,s){
  document.getElementById('bass').value=b;
  document.getElementById('mid').value=m;
  document.getElementById('treble').value=t;
  document.getElementById('gain').value=g;
  document.getElementById('speed').value=s;
  updateEQ();
}

let mixObjUrl=null;
async function selectMixTrack(name){
  if(!name) return;
  const loc=await dbGet(name);
  if(mixObjUrl){ URL.revokeObjectURL(mixObjUrl); mixObjUrl=null; }
  let srcUrl='/stream/'+encodeURIComponent(name);
  if(loc && loc.buffer){
    mixObjUrl=URL.createObjectURL(new Blob([loc.buffer],{type:loc.type}));
    srcUrl=mixObjUrl;
  }
  document.getElementById('mbox').style.display='block';
  document.getElementById('mtitle').textContent=name;
  document.getElementById('mplayer').src=srcUrl;
  document.getElementById('expRes').style.display='none';
}

async function playSelectedMix(){
  const name=document.getElementById('mixTrack').value;
  if(!name){ showToast('សូមជ្រើសរើសបទសិន'); return; }
  initMixAudio(); if(audioCtx && audioCtx.state==='suspended') audioCtx.resume();
  const m=document.getElementById('mplayer');
  if(!m.src) await selectMixTrack(name);
  m.play(); updateEQ();
}

async function exportMix(){
  const name=document.getElementById('mixTrack').value;
  if(!name){ showToast('សូមជ្រើសរើសបទដើម្បី Export សិន'); return; }
  const btn=document.getElementById('expBtn');
  btn.disabled=true; btn.textContent='កំពុង Export...';
  const b=+document.getElementById('bass').value;
  const m=+document.getElementById('mid').value;
  const t=+document.getElementById('treble').value;
  const g=+document.getElementById('gain').value;
  const s=+document.getElementById('speed').value;
  const stem=name.replace(/\.[^.]+$/,'');
  let outName='';
  try{
    const blob=await getItemBlob(name);
    const qs=`bass=${b}&mid=${m}&treble=${t}&gain=${g}&speed=${s}`;
    const r=await fetch('/api/export_mix?'+qs,{method:'POST',headers:{'X-Filename':encodeURIComponent(name)},body:blob});
    if(!r.ok) throw new Error('offline');
    const ab=await r.arrayBuffer();
    outName=`${stem}_mixed_${Date.now()%1000}.mp3`;
    await saveBufferToPhone(outName,'audio','audio/mpeg',ab);
  }catch{
    try{
      const blob=await getItemBlob(name);
      const AC=window.AudioContext||window.webkitAudioContext;
      const tmp=new AC();
      const decoded=await tmp.decodeAudioData(await blob.arrayBuffer());
      const outLen=Math.max(1,Math.floor(decoded.length/s));
      const off=new OfflineAudioContext(decoded.numberOfChannels,outLen,decoded.sampleRate);
      const src=off.createBufferSource(); src.buffer=decoded; src.playbackRate.value=s;
      const bf=off.createBiquadFilter(); bf.type='lowshelf'; bf.frequency.value=120; bf.gain.value=b;
      const mf=off.createBiquadFilter(); mf.type='peaking'; mf.frequency.value=1000; mf.Q.value=1; mf.gain.value=m;
      const tf=off.createBiquadFilter(); tf.type='highshelf'; tf.frequency.value=7000; tf.gain.value=t;
      const gn=off.createGain(); gn.gain.value=g;
      src.connect(bf); bf.connect(mf); mf.connect(tf); tf.connect(gn); gn.connect(off.destination);
      src.start(0);
      const rendered=await off.startRendering();
      const wavAb=audioBufferToWav(rendered);
      outName=`${stem}_mixed_${Date.now()%1000}.wav`;
      await saveBufferToPhone(outName,'audio','audio/wav',wavAb);
    }catch(e){
      btn.disabled=false; btn.textContent='Export យកចេញក្រៅ';
      alert('Export បរាជ័យ៖ '+e); return;
    }
  }
  btn.disabled=false; btn.textContent='Export យកចេញក្រៅ';
  await renderLibrary();
  document.getElementById('expRes').style.display='block';
  document.getElementById('expName').textContent='រួចរាល់៖ '+outName;
  document.getElementById('expShare').onclick=()=>shareItem(outName);
  document.getElementById('expDl').onclick=()=>saveFileToDevice(outName);
  showToast('Export រួចរាល់!');
}

renderLibrary();
</script>
</body></html>"""


class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _serve_media(self, raw_name, attach=False):
        name, path = safe_media_path(raw_name)
        if not path or not os.path.isfile(path):
            self.send_error(404)
            return
        low = name.lower()
        ctype = (
            "audio/mpeg"
            if low.endswith(".mp3")
            else ("audio/mp4" if low.endswith(".m4a") else ("audio/wav" if low.endswith(".wav") else "video/mp4"))
        )
        size = os.path.getsize(path)
        rng = self.headers.get("Range")
        if rng and not attach:
            m = re.match(r"bytes=(\d+)-(\d*)", rng)
            if m:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
                end = min(end, size - 1)
                if start <= end:
                    length = end - start + 1
                    self.send_response(206)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.send_header("Content-Length", str(length))
                    self.end_headers()
                    with open(path, "rb") as f:
                        f.seek(start)
                        rem = length
                        while rem > 0:
                            chunk = f.read(min(65536, rem))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            rem -= len(chunk)
                    return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(size))
        if attach:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{urllib.parse.quote(name)}")
        self.end_headers()
        with open(path, "rb") as f:
            shutil.copyfileobj(f, self.wfile)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        if path == "/ping":
            self._json({"ok": True})
        elif path == "/files":
            self._json({
                "videos": [{"name": x["name"], "size": x["size"]} for x in list_server_media(".mp4")],
                "audios": [{"name": x["name"], "size": x["size"]} for x in list_server_media((".mp3", ".m4a", ".wav"))],
            })
        elif path == "/manifest.json":
            b = MANIFEST.encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/manifest+json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif path == "/sw.js":
            b = SW_JS.encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif path == "/icon.png":
            ensure_icon()
            b = open(ICON_PATH, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif path == "/status":
            jid = (qs.get("job") or [""])[0]
            with LOCK:
                j = JOBS.get(jid)
                if not j:
                    self._json({
                        "running": False,
                        "pct": 0,
                        "status": "Server បានចាប់ផ្តើមឡើងវិញ",
                        "error": "វីដេអូមិញអាចធំពេកសម្រាប់ RAM ហ្វ្រី (512MB) សូមជ្រើស 360p ឬ 480p រួចសាកម្តងទៀត!",
                    })
                else:
                    self._json({k: v for k, v in j.items() if k not in ("proc", "dir")})
        elif path.startswith("/stream/"):
            self._serve_media(path[len("/stream/"):], attach=False)
        elif path.startswith("/download/"):
            self._serve_media(path[len("/download/"):], attach=True)
        else:
            b = HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        n = int(self.headers.get("Content-Length", "0"))

        if path == "/api/to_mp3":
            data = self.rfile.read(n)
            with tempfile.TemporaryDirectory() as td:
                src = os.path.join(td, "in_media")
                dst = os.path.join(td, "out.mp3")
                with open(src, "wb") as f:
                    f.write(data)
                r = subprocess.run(
                    [find_bin("ffmpeg"), "-y", "-i", src, "-vn", "-ar", "44100", "-ac", "2", "-b:a", "192k", dst],
                    capture_output=True,
                    env=ENV,
                )
                if r.returncode != 0 or not os.path.isfile(dst):
                    self.send_error(500)
                    return
                mp3 = open(dst, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(mp3)))
            self.end_headers()
            self.wfile.write(mp3)
            return

        if path == "/api/export_mix":
            data = self.rfile.read(n)
            bass = max(-12.0, min(12.0, float((qs.get("bass") or ["0"])[0])))
            mid = max(-12.0, min(12.0, float((qs.get("mid") or ["0"])[0])))
            treble = max(-12.0, min(12.0, float((qs.get("treble") or ["0"])[0])))
            gain = max(0.1, min(2.0, float((qs.get("gain") or ["1"])[0])))
            speed = max(0.5, min(2.0, float((qs.get("speed") or ["1"])[0])))
            af = f"equalizer=f=120:t=o:w=1:g={bass},equalizer=f=1000:t=o:w=1:g={mid},equalizer=f=7000:t=o:w=1:g={treble},volume={gain},atempo={speed}"
            with tempfile.TemporaryDirectory() as td:
                src = os.path.join(td, "in_audio")
                dst = os.path.join(td, "mixed.mp3")
                with open(src, "wb") as f:
                    f.write(data)
                r = subprocess.run(
                    [find_bin("ffmpeg"), "-y", "-i", src, "-af", af, "-ar", "44100", "-ac", "2", "-b:a", "192k", dst],
                    capture_output=True,
                    env=ENV,
                )
                if r.returncode != 0 or not os.path.isfile(dst):
                    self.send_error(500)
                    return
                mp3 = open(dst, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(mp3)))
            self.end_headers()
            self.wfile.write(mp3)
            return

        body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        if path == "/search":
            self._json({"items": search_videos(body.get("p", "youtube"), body.get("q", ""), body.get("cookies", ""))})
        elif path == "/start":
            jid = uuid.uuid4().hex[:10]
            jdir = os.path.join(MEDIA_DIR, f"_job_{jid}")
            os.makedirs(jdir, exist_ok=True)
            with LOCK:
                JOBS[jid] = {
                    "running": True,
                    "pct": 0,
                    "speed": "",
                    "eta": "",
                    "status": "កំពុងភ្ជាប់...",
                    "error": "",
                    "file": "",
                    "bytes": 0,
                    "dir": jdir,
                    "proc": None,
                    "ts": time.time(),
                }
            threading.Thread(
                target=run_dl,
                args=(jid, body.get("url", ""), body.get("q", "480"), body.get("cookies", "")),
                daemon=True,
            ).start()
            self._json({"ok": True, "job": jid})
        elif path == "/to_mp3_server":
            name, src = safe_media_path(body.get("name", ""))
            if not src or not os.path.isfile(src):
                self._json({"ok": False, "error": "not_on_server"}, 404)
                return
            out_name = os.path.splitext(name)[0] + ".mp3"
            out_path = os.path.join(MEDIA_DIR, out_name)
            r = subprocess.run(
                [find_bin("ffmpeg"), "-y", "-i", src, "-vn", "-ar", "44100", "-ac", "2", "-b:a", "192k", out_path],
                capture_output=True,
                env=ENV,
            )
            self._json({"ok": r.returncode == 0 and os.path.isfile(out_path), "file": out_name})
        elif path == "/delete":
            _, src = safe_media_path(body.get("name", ""))
            if src and os.path.isfile(src):
                try:
                    os.remove(src)
                except Exception:
                    pass
            self._json({"ok": True})
        else:
            self.send_error(404)


if __name__ == "__main__":
    ensure_icon()
    print(f"Media Hub v3 listening on 0.0.0.0:{PORT}", flush=True)
    ThreadedHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()