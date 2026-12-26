import ctypes, datetime, glob, json, os, queue, re, sqlite3, sys, threading, time, webbrowser
from urllib.parse import quote_plus
import psutil, requests, webview

OLLAMA = "http://127.0.0.1:11434"
DATA = os.path.join(os.environ.get("LOCALAPPDATA", "."), "JARVIS")
os.makedirs(DATA, exist_ok=True)
CFG = os.path.join(DATA, "config.json")
KEYS = {"mute": 0xAD, "volume down": 0xAE, "volume up": 0xAF, "next": 0xB0, "previous": 0xB1, "play": 0xB3, "pause": 0xB3}
APPS = {"chrome": "chrome", "edge": "msedge", "firefox": "firefox", "vs code": "code", "vscode": "code",
        "visual studio code": "code", "notepad": "notepad", "calculator": "calc", "file explorer": "explorer",
        "terminal": "wt", "command prompt": "cmd", "powershell": "powershell", "word": "winword",
        "excel": "excel", "spotify": "spotify:"}

def press(vk):
    for flag in (0, 2):
        ctypes.windll.user32.keybd_event(vk, 0, flag, 0)

def open_app(name):
    links = []
    for root in (os.environ.get("APPDATA", ""), os.environ.get("PROGRAMDATA", "")):
        links += glob.glob(os.path.join(root, "Microsoft", "Windows", "Start Menu", "**", "*.lnk"), recursive=True)
    exact = [l for l in links if os.path.basename(l)[:-4].lower() == name]
    for target in exact + [APPS.get(name)] + [l for l in links if name in os.path.basename(l).lower()]:
        if target:
            try:
                os.startfile(target)
                return f"Opening {name}, Sir."
            except OSError:
                pass
    return f"I couldn't find {name} on this computer, Sir."

class Api:
    def __init__(self):
        self._window = None
        self._stop = threading.Event()
        self._busy = threading.Lock()
        self._speech = queue.Queue()
        self._whisper = None
        self._history = []
        try:
            with open(CFG) as f: self._cfg = json.load(f)
        except (OSError, ValueError):
            self._cfg = {"model": "qwen3.5:4b", "voice": True}
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS memory(id INTEGER PRIMARY KEY, text TEXT)")
        threading.Thread(target=self._speaker, daemon=True).start()

    def _db(self):
        return sqlite3.connect(os.path.join(DATA, "jarvis.db"))

    def _save(self):
        with open(CFG, "w") as f: json.dump(self._cfg, f)

    def _js(self, fn, *args):
        self._window.evaluate_js(f"{fn}({','.join(json.dumps(a) for a in args)})")

    def _speaker(self):
        try:
            import comtypes, comtypes.client
            comtypes.CoInitialize()
            voice = comtypes.client.CreateObject("SAPI.SpVoice", dynamic=True)
            tokens = voice.GetVoices()
            for i in range(tokens.Count):
                if any(n in tokens.Item(i).GetDescription() for n in ("George", "Great Britain")):
                    voice.Voice = tokens.Item(i)
                    break
        except Exception as e:
            print("Voice unavailable:", e)
            return
        while True:
            text = self._speech.get()
            voice.Speak(text or "", 3)  # async, replacing current speech

    def status(self):
        battery = psutil.sensors_battery()
        try:
            models = [m["name"] for m in requests.get(OLLAMA + "/api/tags", timeout=2).json()["models"]]
        except (requests.RequestException, KeyError, ValueError):
            models = None
        return {"cpu": psutil.cpu_percent(), "ram": psutil.virtual_memory().percent,
                "battery": battery.percent if battery else None, "models": models, **self._cfg}

    def set_model(self, name):
        try:
            requests.post(OLLAMA + "/api/generate", json={"model": name}, timeout=300).raise_for_status()
        except requests.RequestException as e:
            return f"Could not load {name}: {e}"
        self._cfg["model"] = name
        self._save()
        return f"Now using {name}, Sir."

    def pull(self, name):
        try:
            with requests.post(OLLAMA + "/api/pull", json={"model": name}, stream=True, timeout=600) as r:
                r.raise_for_status()
                for line in r.iter_lines():
                    d = json.loads(line)
                    if "error" in d: return d["error"]
                    pct = f" {100 * d.get('completed', 0) // d['total']}%" if d.get("total") else ""
                    self._js("state", d.get("status", "") + pct)
        except requests.RequestException as e:
            return f"Download failed: {e}"
        return f"{name} downloaded, Sir."

    def stop(self):
        self._stop.set()
        self._speech.put(None)

    def toggle_voice(self):
        self._cfg["voice"] = not self._cfg["voice"]
        self._save()
        self._speech.put(None)
        return self._cfg["voice"]

    def _command(self, text):
        """Fast deterministic router. Only the user's own words reach it, never model output."""
        t = re.sub(r"^(hey )?jarvis[,\s]*", "", text.strip(), flags=re.I).rstrip(".!?")
        low = t.lower()
        if m := re.match(r"(?:open|launch|start) (.+)", low):
            target = m[1]
            if re.fullmatch(r"[\w-]+(\.[\w-]+)*\.(com|org|net|in|io)", target):
                webbrowser.open("https://" + target)
                return f"Opening {target}, Sir."
            if target in ("downloads", "documents", "desktop", "pictures"):
                os.startfile(os.path.join(os.path.expanduser("~"), target))
                return f"Opening {target}, Sir."
            return open_app(target)
        if m := re.match(r"(?:search(?: the web)?(?: for)?|google) (.+)", t, re.I):
            webbrowser.open("https://www.google.com/search?q=" + quote_plus(m[1]))
            return f"Searching for {m[1]}, Sir."
        key = re.sub(r"( the)?( music| track| song)", "", low)
        if key in KEYS:
            press(KEYS[key])
            return "Done, Sir."
        if low in ("what time is it", "what's the time"):
            return datetime.datetime.now().strftime("It is %I:%M %p, Sir.")
        if "battery" in low and len(low) < 40:
            b = psutil.sensors_battery()
            return f"Battery is at {round(b.percent)} percent, Sir." if b else "No battery detected, Sir."
        if low == "lock computer":
            ctypes.windll.user32.LockWorkStation()
            return "Locking, Sir."
        if m := re.match(r"(?:switch to|use) (?:model )?([\w./-]+:?[\w.-]*)$", low):
            return self.set_model(m[1])
        if m := re.match(r"remember (?:that )?(.+)", t, re.I):
            with self._db() as db: db.execute("INSERT INTO memory(text) VALUES(?)", (m[1],))
            return "I'll remember that, Sir."
        if low in ("what do you remember", "/memory"):
            with self._db() as db: rows = db.execute("SELECT id, text FROM memory").fetchall()
            return "\n".join(f"{i}. {x}" for i, x in rows) or "Nothing saved yet, Sir."
        if m := re.match(r"forget (\d+)$", low):
            with self._db() as db: n = db.execute("DELETE FROM memory WHERE id=?", (m[1],)).rowcount
            return "Forgotten, Sir." if n else "There is no memory with that number, Sir."

    def ask(self, text):
        if not self._busy.acquire(blocking=False):
            return
        try:
            self._stop.clear()
            self._speech.put(None)
            self._js("state", "THINKING")
            reply = self._command(text)
            if reply:
                self._js("token", reply)
            else:
                reply = self._chat(text)
            if reply and self._cfg["voice"] and not self._stop.is_set():
                self._speech.put(reply)
        except Exception as e:
            self._js("token", f"Error: {e}")
        finally:
            self._js("state", "IDLE")
            self._busy.release()

    def _chat(self, text):
        with self._db() as db:
            facts = "; ".join(r[0] for r in db.execute("SELECT text FROM memory"))
        system = ("You are JARVIS: calm, concise, slightly witty; address the user as Sir. You cannot perform "
                  "computer actions from this chat, so never claim you did. Known facts: " + facts)
        messages = [{"role": "system", "content": system}, *self._history[-12:], {"role": "user", "content": text}]
        reply = ""
        with requests.post(OLLAMA + "/api/chat", stream=True, timeout=300,
                           json={"model": self._cfg["model"], "messages": messages, "think": False}) as r:
            if not r.ok:
                raise RuntimeError(r.text)
            for line in r.iter_lines():
                if self._stop.is_set(): break
                part = json.loads(line).get("message", {}).get("content", "")
                reply += part
                self._js("token", part)
        self._history += [{"role": "user", "content": text}, {"role": "assistant", "content": reply}]
        return reply

    def listen(self):
        try:
            import numpy as np, sounddevice as sd
            from faster_whisper import WhisperModel
            self.stop()
            if not self._whisper:
                self._js("state", "LOADING SPEECH MODEL")
                self._whisper = WhisperModel("base.en", device="cpu", compute_type="int8",
                                             download_root=os.path.join(DATA, "models"))
            self._js("state", "LISTENING")
            frames, heard, quiet = [], False, 0
            with sd.InputStream(samplerate=16000, channels=1, dtype="float32") as mic:
                for _ in range(150):  # 15 s maximum
                    block = mic.read(1600)[0][:, 0]
                    frames.append(block.copy())
                    level = float(np.sqrt(np.mean(block ** 2)))
                    self._js("level", level)
                    if level > 0.015: heard, quiet = True, 0
                    else: quiet += 1
                    if (heard and quiet >= 12) or (not heard and quiet >= 60): break
            self._js("level", 0)
            if not heard: return ""
            segments, _ = self._whisper.transcribe(np.concatenate(frames), language="en")
            return " ".join(s.text for s in segments).strip()
        except Exception as e:
            self._js("token", f"Microphone error: {e}")
            return ""
        finally:
            self._js("state", "IDLE")

if __name__ == "__main__":
    api = Api()
    page = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "ui.html")
    api._window = webview.create_window("J.A.R.V.I.S.", page, js_api=api, width=1200, height=750,
                                        min_size=(900, 600), background_color="#030B16")
    webview.start()
