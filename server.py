# التشغيل:  python server.py   ثم افتح  http://localhost:8000
# السيرفر يثبّت yt-dlp ويحدّثه تلقائياً (عند التشغيل وكل 12 ساعة وعند أي فشل).
# يفضّل تنصيب ffmpeg (لدمج الصوت والفيديو وتحويل الصوت إلى MP3).
# اختياري: ضع ملف cookies.txt بجانب هذا الملف للفيديوهات اللي تحتاج تسجيل دخول.
import os, sys, glob, json, shutil, tempfile, threading, subprocess, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

HERE = os.path.dirname(os.path.abspath(__file__))
ALLOWED = ("tiktok.com", "facebook.com", "fb.watch", "fb.com", "instagram.com",
           "youtube.com", "youtu.be")
HAS_FFMPEG = shutil.which("ffmpeg") is not None
COOKIES = os.path.join(HERE, "cookies.txt")
lock = threading.Lock()

def update_ytdlp():
    with lock:
        print("[update] تحديث yt-dlp ...")
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-U", "yt-dlp",
                            "--quiet", "--disable-pip-version-check"],
                           capture_output=True, text=True)
        if r.returncode != 0:  # بعض الأنظمة تمنع pip العادي
            subprocess.run([sys.executable, "-m", "pip", "install", "-U", "yt-dlp",
                            "--quiet", "--break-system-packages"], capture_output=True)

def update_loop():
    while True:
        update_ytdlp()
        time.sleep(12 * 3600)

def allowed(url):
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in ALLOWED)

def run_ytdlp(args, timeout=900):
    cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-warnings"]
    if os.path.exists(COOKIES):
        cmd += ["--cookies", COOKIES]
    r = subprocess.run(cmd + args, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:  # غالباً سبب الفشل تغيّر في الموقع -> حدّث وجرّب مرة ثانية
        update_ytdlp()
        r = subprocess.run(cmd + args, capture_output=True, text=True, timeout=timeout)
    return r

def last_line(s):
    lines = [l for l in (s or "").strip().splitlines() if l.strip()]
    return lines[-1][:200] if lines else "خطأ غير معروف"

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Expose-Headers", "X-Filename")

    def send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204); self.cors()
        self.send_header("Access-Control-Allow-Headers", "*"); self.end_headers()

    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        url = q.get("url", [""])[0]
        if u.path in ("/", "/index.html"):
            p = os.path.join(HERE, "downloader.html")
            if not os.path.exists(p):
                return self.send_json(404, {"error": "downloader.html غير موجود"})
            body = open(p, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); return self.wfile.write(body)
        if u.path not in ("/info", "/download"):
            return self.send_json(404, {"error": "not found"})
        if not allowed(url):
            return self.send_json(400, {"error": "الرابط لازم يكون من تيكتوك أو فيسبوك أو انستقرام أو يوتيوب"})
        try:
            if u.path == "/info": self.info(url)
            else: self.download(url, q)
        except subprocess.TimeoutExpired:
            self.send_json(504, {"error": "انتهى الوقت، جرّب مرة ثانية"})
        except Exception as e:
            self.send_json(500, {"error": str(e)[:200]})

    def info(self, url):
        r = run_ytdlp(["-J", url], timeout=120)
        if r.returncode != 0:
            return self.send_json(400, {"error": last_line(r.stderr)})
        d = json.loads(r.stdout)
        heights = sorted({f["height"] for f in d.get("formats", [])
                          if f.get("height") and f.get("vcodec") not in (None, "none")},
                         reverse=True)
        self.send_json(200, {"title": d.get("title") or "video",
                             "thumbnail": d.get("thumbnail"),
                             "uploader": d.get("uploader"),
                             "duration": d.get("duration"),
                             "heights": heights, "ffmpeg": HAS_FFMPEG})

    def download(self, url, q):
        kind = q.get("type", ["video"])[0]
        h = q.get("height", [""])[0]
        tmp = tempfile.mkdtemp()
        try:
            out = ["-o", os.path.join(tmp, "f.%(ext)s")]
            if kind == "audio":
                if HAS_FFMPEG:
                    args = ["-f", "bestaudio/best", "-x", "--audio-format", "mp3", "--audio-quality", "0"]
                else:
                    args = ["-f", "bestaudio[ext=m4a]/bestaudio"]
            else:
                lim = f"[height<={int(h)}]" if h.isdigit() else ""
                if HAS_FFMPEG:
                    args = ["-f", f"bv*{lim}+ba/b{lim}/b", "--merge-output-format", "mp4"]
                else:
                    args = ["-f", f"b{lim}[ext=mp4]/b{lim}/b"]
            r = run_ytdlp(args + out + [url])
            files = glob.glob(os.path.join(tmp, "f.*"))
            if r.returncode != 0 or not files:
                return self.send_json(500, {"error": last_line(r.stderr)})
            f = files[0]; ext = os.path.splitext(f)[1].lstrip(".")
            ctype = "video/mp4" if kind != "audio" else "audio/mpeg" if ext == "mp3" else "application/octet-stream"
            self.send_response(200); self.cors()
            self.send_header("Content-Type", ctype)
            self.send_header("X-Filename", quote(f"download.{ext}"))
            self.send_header("Content-Length", str(os.path.getsize(f)))
            self.end_headers()
            with open(f, "rb") as fh:
                shutil.copyfileobj(fh, self.wfile)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

if __name__ == "__main__":
    update_ytdlp()                       # تحديث أول مرة قبل البدء
    threading.Thread(target=lambda: (time.sleep(12 * 3600), update_loop()), daemon=True).start()
    print("ffmpeg:", "موجود" if HAS_FFMPEG else "غير موجود (الجودة العالية وMP3 تحتاجه)")
    print("افتح: http://localhost:8000")
    ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
