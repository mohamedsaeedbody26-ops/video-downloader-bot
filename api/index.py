import os, re, json, hashlib, glob, shutil, tempfile, stat
from http.server import BaseHTTPRequestHandler
import requests
import yt_dlp

TOKEN = os.environ.get("BOT_TOKEN", "")
API = f"https://api.telegram.org/bot{TOKEN}"
ALLOWED = {int(x) for x in os.environ.get("ALLOWED_IDS", "").split(",") if x.strip()}
SECRET = hashlib.sha256(("vidbot:" + TOKEN).encode()).hexdigest()[:32]
LIMIT = 49 * 1024 * 1024  # Telegram bots can upload at most 50 MB
URL_RE = re.compile(r"https?://\S+")
SEEN = set()  # best-effort dedupe of Telegram retries (per warm instance)


def tg(method, files=None, **kw):
    r = requests.post(f"{API}/{method}", data=kw, files=files, timeout=240)
    try:
        return r.json()
    except Exception:
        return {}


def ffmpeg_path():
    try:
        import imageio_ffmpeg
        src = imageio_ffmpeg.get_ffmpeg_exe()
        dst = "/tmp/ffmpeg"
        if not os.path.exists(dst):
            shutil.copy(src, dst)
            os.chmod(dst, os.stat(dst).st_mode | stat.S_IEXEC)
        return dst
    except Exception:
        return None


def base_opts():
    o = {"quiet": True, "no_warnings": True, "noplaylist": True,
         "socket_timeout": 20, "cachedir": False, "max_filesize": LIMIT}
    ff = ffmpeg_path()
    if ff:
        o["ffmpeg_location"] = ff
    if os.path.exists(os.path.join(os.path.dirname(__file__), "..", "cookies.txt")):
        # yt-dlp needs a writable cookie file
        shutil.copy(os.path.join(os.path.dirname(__file__), "..", "cookies.txt"), "/tmp/cookies.txt")
        o["cookiefile"] = "/tmp/cookies.txt"
    return o


def keyboard(heights):
    rows, row = [], []
    for h in [x for x in heights if x >= 144][:6]:
        row.append({"text": f"🎬 {h}p", "callback_data": f"v|{h}"})
        if len(row) == 2:
            rows.append(row); row = []
    if row:
        rows.append(row)
    rows.append([{"text": "⭐ أعلى جودة", "callback_data": "v|0"},
                 {"text": "🎵 صوت فقط MP3", "callback_data": "a|0"}])
    return json.dumps({"inline_keyboard": rows})


def on_link(chat, msg_id, url):
    try:
        with yt_dlp.YoutubeDL(base_opts()) as y:
            info = y.extract_info(url, download=False)
    except Exception as e:
        tg("sendMessage", chat_id=chat, reply_to_message_id=msg_id,
           text="❌ مقدرتش أقرأ الرابط ده.\n" + str(e)[:300])
        return
    heights = sorted({f["height"] for f in info.get("formats", [])
                      if f.get("height") and f.get("vcodec") not in (None, "none")}, reverse=True)
    dur = info.get("duration")
    d = f"\n⏱ {int(dur)//60}:{int(dur)%60:02d}" if dur else ""
    tg("sendMessage", chat_id=chat, reply_to_message_id=msg_id,
       text=f"📹 {(info.get('title') or '')[:100]}{d}\nاختار الجودة:",
       reply_markup=keyboard(heights))


def on_choice(chat, kind, h, url):
    tmp = tempfile.mkdtemp(dir="/tmp")
    try:
        o = base_opts()
        o["outtmpl"] = os.path.join(tmp, "%(id)s.%(ext)s")
        if kind == "a":
            o["format"] = "bestaudio/best"
            o["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "128"}]
        else:
            cap = f"[height<={h}]" if h else ""
            o["format"] = (f"bv*{cap}[filesize<?45M]+ba[filesize<?5M]/b{cap}[filesize<?48M]/b{cap}")
            o["merge_output_format"] = "mp4"
        with yt_dlp.YoutubeDL(o) as y:
            info = y.extract_info(url, download=True)
        files = [f for f in glob.glob(os.path.join(tmp, "*")) if not f.endswith((".part", ".ytdl", ".json"))]
        if not files:
            tg("sendMessage", chat_id=chat, text="⚠️ الملف أكبر من 50MB (حد تليجرام للبوتات) أو التحميل فشل. جرب جودة أقل أو صوت فقط.")
            return
        path = max(files, key=os.path.getsize)
        if os.path.getsize(path) > LIMIT:
            tg("sendMessage", chat_id=chat, text="⚠️ الملف أكبر من 50MB. جرب جودة أقل أو صوت فقط.")
            return
        title = (info.get("title") or "")[:200]
        method, field = ("sendAudio", "audio") if kind == "a" else ("sendVideo", "video")
        with open(path, "rb") as fh:
            r = tg(method, chat_id=chat, caption=title, supports_streaming="true",
                   files={field: (os.path.basename(path), fh)})
        if not r.get("ok"):
            with open(path, "rb") as fh:
                r = tg("sendDocument", chat_id=chat, caption=title, files={"document": (os.path.basename(path), fh)})
        if not r.get("ok"):
            tg("sendMessage", chat_id=chat, text="❌ فشل الرفع: " + str(r.get("description", ""))[:200])
    except Exception as e:
        tg("sendMessage", chat_id=chat, text="❌ حصل خطأ: " + str(e)[:300])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def on_update(u):
    uid = u.get("update_id")
    if uid in SEEN:
        return
    SEEN.add(uid)
    if "message" in u:
        m = u["message"]; chat = m["chat"]["id"]
        if ALLOWED and m.get("from", {}).get("id") not in ALLOWED:
            return
        text = m.get("text", "") or ""
        if text.startswith("/start"):
            tg("sendMessage", chat_id=chat, text="أهلاً! ابعتلي رابط أي فيديو واختار الجودة أو صوت فقط. (حد تليجرام للبوتات 50MB)")
            return
        mt = URL_RE.search(text)
        if mt:
            on_link(chat, m["message_id"], mt.group(0))
        else:
            tg("sendMessage", chat_id=chat, text="ابعتلي رابط فيديو.")
    elif "callback_query" in u:
        cq = u["callback_query"]; chat = cq["message"]["chat"]["id"]
        if ALLOWED and cq["from"]["id"] not in ALLOWED:
            return
        tg("answerCallbackQuery", callback_query_id=cq["id"])
        orig = (cq["message"].get("reply_to_message") or {}).get("text", "")
        mt = URL_RE.search(orig)
        if not mt:
            tg("sendMessage", chat_id=chat, text="ابعت الرابط تاني.")
            return
        try:
            kind, h = cq["data"].split("|")
        except ValueError:
            return
        tg("sendMessage", chat_id=chat, text="⬇️ جاري التحميل... (لحد 5 دقايق)")
        on_choice(chat, kind, int(h), mt.group(0))


class handler(BaseHTTPRequestHandler):
    def _send(self, code, body=b"ok"):
        self.send_response(code); self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        if "setup" in self.path:
            host = self.headers.get("x-forwarded-host") or self.headers.get("host")
            r = tg("setWebhook", url=f"https://{host}/api/index", secret_token=SECRET,
                   drop_pending_updates="true", max_connections="1")
            self._send(200, json.dumps({"webhook": r.get("ok"), "desc": r.get("description")}).encode())
        else:
            self._send(200, b"vidbot ok")

    def do_POST(self):
        if self.headers.get("X-Telegram-Bot-Api-Secret-Token") != SECRET:
            return self._send(403, b"no")
        n = int(self.headers.get("Content-Length", 0))
        try:
            on_update(json.loads(self.rfile.read(n)))
        except Exception:
            pass
        self._send(200)
