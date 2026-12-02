import os, re, json, time, threading, tempfile, shutil, glob
from http.server import BaseHTTPRequestHandler, HTTPServer
import requests
import yt_dlp

TOKEN = os.environ["BOT_TOKEN"]
API = f"https://api.telegram.org/bot{TOKEN}"
ALLOWED = {int(x) for x in os.environ.get("ALLOWED_IDS", "").split(",") if x.strip()}
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").rstrip("/")
SECRET = os.environ.get("WEBHOOK_SECRET", "vidbot-secret")
PORT = int(os.environ.get("PORT", "8080"))
LIMIT = 49 * 1024 * 1024  # Telegram bot upload limit is 50 MB
URL_RE = re.compile(r"https?://\S+")
PENDING = {}  # token -> url

def tg(method, **kw):
    files = kw.pop("files", None)
    r = requests.post(f"{API}/{method}", data=kw, files=files, timeout=600)
    try:
        return r.json()
    except Exception:
        return {}

def say(chat, text, **kw):
    return tg("sendMessage", chat_id=chat, text=text, **kw)

def ydl_base():
    o = {"quiet": True, "no_warnings": True, "noplaylist": True,
         "extractor_args": {"tiktok": {"api_hostname": "api16-normal-c-useast1a.tiktokv.com"}}}
    if os.path.exists("cookies.txt"):
        o["cookiefile"] = "cookies.txt"
    return o

def analyze(url):
    with yt_dlp.YoutubeDL(ydl_base()) as y:
        info = y.extract_info(url, download=False)
    heights = sorted({f["height"] for f in info.get("formats", [])
                      if f.get("height") and f.get("vcodec") not in (None, "none")}, reverse=True)
    return info, heights

def keyboard(key, heights):
    rows, row = [], []
    shown = [h for h in heights if h >= 144][:6] or []
    for h in shown:
        row.append({"text": f"🎬 {h}p", "callback_data": f"v|{h}|{key}"})
        if len(row) == 2:
            rows.append(row); row = []
    if row: rows.append(row)
    rows.append([{"text": "⭐ أعلى جودة", "callback_data": f"v|0|{key}"},
                 {"text": "🎵 صوت فقط MP3", "callback_data": f"a|0|{key}"}])
    return {"inline_keyboard": rows}

def handle_link(chat, url):
    m = say(chat, "⏳ بحلل الرابط...")
    mid = m.get("result", {}).get("message_id")
    try:
        info, heights = analyze(url)
    except Exception as e:
        tg("editMessageText", chat_id=chat, message_id=mid,
           text="❌ مقدرتش أقرأ الرابط ده.\n" + str(e)[:300])
        return
    key = str(int(time.time() * 1000))[-9:]
    PENDING[key] = url
    if len(PENDING) > 200:
        PENDING.pop(next(iter(PENDING)))
    title = (info.get("title") or "")[:100]
    dur = info.get("duration")
    d = f"\n⏱ {int(dur)//60}:{int(dur)%60:02d}" if dur else ""
    tg("editMessageText", chat_id=chat, message_id=mid,
       text=f"📹 {title}{d}\nاختار الجودة:",
       reply_markup=json.dumps(keyboard(key, heights)))

def download_and_send(chat, kind, h, url):
    tmp = tempfile.mkdtemp()
    try:
        o = ydl_base()
        o["outtmpl"] = os.path.join(tmp, "%(id)s.%(ext)s")
        if kind == "a":
            o["format"] = "bestaudio/best"
            o["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}]
        else:
            cap = f"[height<={h}]" if h else ""
            o["format"] = f"bv*{cap}+ba/b{cap}/b"
            o["merge_output_format"] = "mp4"
        with yt_dlp.YoutubeDL(o) as y:
            info = y.extract_info(url, download=True)
        files = [f for f in glob.glob(os.path.join(tmp, "*")) if not f.endswith((".part", ".json"))]
        if not files:
            say(chat, "❌ التحميل فشل."); return
        path = max(files, key=os.path.getsize)
        size = os.path.getsize(path)
        if size > LIMIT:
            say(chat, f"⚠️ الملف {size//1024//1024}MB وتليجرام بيسمح للبوتات بـ50MB بس. اختار جودة أقل أو صوت فقط.")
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
            say(chat, "❌ فشل الرفع: " + str(r.get("description", ""))[:200])
    except Exception as e:
        say(chat, "❌ حصل خطأ: " + str(e)[:300])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def on_update(u):
    if "message" in u:
        m = u["message"]; chat = m["chat"]["id"]
        if ALLOWED and m.get("from", {}).get("id") not in ALLOWED:
            say(chat, "البوت ده خاص."); return
        text = m.get("text", "") or ""
        if text.startswith("/start"):
            say(chat, "أهلاً! ابعتلي رابط أي فيديو (يوتيوب، تيك توك، انستجرام، فيسبوك، تويتر...) واختار الجودة أو صوت فقط."); return
        mt = URL_RE.search(text)
        if mt:
            threading.Thread(target=handle_link, args=(chat, mt.group(0)), daemon=True).start()
        else:
            say(chat, "ابعتلي رابط فيديو.")
    elif "callback_query" in u:
        cq = u["callback_query"]; chat = cq["message"]["chat"]["id"]
        if ALLOWED and cq["from"]["id"] not in ALLOWED: return
        tg("answerCallbackQuery", callback_query_id=cq["id"])
        try:
            kind, h, key = cq["data"].split("|")
        except ValueError:
            return
        url = PENDING.get(key)
        if not url:
            say(chat, "الرابط انتهت صلاحيته، ابعته تاني."); return
        say(chat, "⬇️ جاري التحميل...")
        threading.Thread(target=download_and_send, args=(chat, kind, int(h), url), daemon=True).start()

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def do_POST(self):
        if self.headers.get("X-Telegram-Bot-Api-Secret-Token") != SECRET:
            self.send_response(403); self.end_headers(); return
        n = int(self.headers.get("Content-Length", 0))
        try:
            u = json.loads(self.rfile.read(n))
            threading.Thread(target=on_update, args=(u,), daemon=True).start()
        except Exception:
            pass
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")

def main():
    if WEBHOOK_URL:
        tg("setWebhook", url=WEBHOOK_URL + "/hook", secret_token=SECRET, drop_pending_updates="true")
        HTTPServer(("0.0.0.0", PORT), H).serve_forever()
    else:
        tg("deleteWebhook")
        threading.Thread(target=lambda: HTTPServer(("0.0.0.0", PORT), H).serve_forever(), daemon=True).start()
        off = 0
        while True:
            try:
                r = requests.get(f"{API}/getUpdates", params={"offset": off, "timeout": 50}, timeout=70).json()
                for u in r.get("result", []):
                    off = u["update_id"] + 1
                    on_update(u)
            except Exception:
                time.sleep(3)

if __name__ == "__main__":
    main()
