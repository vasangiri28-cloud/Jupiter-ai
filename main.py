import hashlib
import http.server
import json
import os
import socketserver
import threading
import urllib.parse
import requests

from kivy.app import App
from kivy.clock import Clock
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.screenmanager import Screen, ScreenManager
from kivy.uix.textinput import TextInput

try:
    from plyer import tts, telephony
except ImportError:
    tts = None
    telephony = None

try:
    from android.permissions import Permission, request_permissions
    from android.runnable import run_on_ui_thread
    from jnius import autoclass
    USING_ANDROID = True
except ImportError:
    USING_ANDROID = False
    import webbrowser

    def run_on_ui_thread(func):
        return func


PORT = 8080
# Set JUPITER_PASS_HASH in your environment; fallback hash is for local dev only.
MASTER_PASSWORD_HASH = os.environ.get(
    "JUPITER_PASS_HASH",
    hashlib.sha256(b"VASAGAM_SENI_986").hexdigest(),
)
AI_API_URL = os.environ.get("JUPITER_AI_URL", "")
AI_API_KEY = os.environ.get("JUPITER_AI_KEY", "")
AI_MODEL = os.environ.get("JUPITER_AI_MODEL", "gpt-4o-mini")


def get_vault_dir() -> str:
    app = App.get_running_app()
    base = app.user_data_dir if (app and app.user_data_dir) else os.path.expanduser("~")
    vault = os.path.join(base, "Jupiter_Vault")
    os.makedirs(vault, exist_ok=True)
    return vault


HTML_UI_CONTENT = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Jupiter HUD</title>
  <style>
    body { margin: 0; background: #020617; color: #00ffcc; font-family: monospace; overflow: hidden; }
    #canvas-container { position: fixed; inset: 0; z-index: 1; }
    .hud { position: relative; z-index: 2; height: 100vh; display: grid; grid-template-rows: 56px 1fr 64px; gap: 12px; padding: 14px; box-sizing: border-box; }
    .bar, .panel { background: rgba(2, 16, 32, 0.78); border: 1px solid #00a2ff; border-radius: 8px; padding: 12px; }
    .bar { display: flex; align-items: center; justify-content: space-between; font-weight: bold; letter-spacing: 2px; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; min-height: 0; }
    .panel { overflow-y: auto; }
    .controls { display: flex; gap: 8px; }
    input { flex: 1; background: #0b1329; border: 1px solid #00ffcc; color: #fff; padding: 10px; border-radius: 6px; }
    button { background: #00a2ff; color: #fff; border: 0; padding: 10px 16px; border-radius: 6px; font-weight: bold; cursor: pointer; }
    button.danger { background: #7f1d1d; }
    pre { white-space: pre-wrap; margin: 0; color: #e2e8f0; }
  </style>
  <script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>
</head>
<body>
  <div id="canvas-container"></div>
  <div class="hud">
    <div class="bar">
      <span>JUPITER // HUD</span>
      <span id="mode-badge">ONLINE</span>
    </div>
    <div class="grid">
      <div class="panel">
        <div><strong>LOGS</strong></div>
        <pre id="logs">Ready.</pre>
      </div>
      <div class="panel">
        <div><strong>AI / COMMAND RESPONSE</strong></div>
        <pre id="output">No query executed.</pre>
      </div>
    </div>
    <div class="controls">
      <input id="cmd" type="text" placeholder="Ask AI, 'translate hello to tamil', 'call 112', 'upload notes', 'protect'" />
      <button onclick="sendCmd()">SEND</button>
      <button class="danger" onclick="sendCmd('protect')">SHIELDS</button>
    </div>
  </div>
  <script>
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(75, innerWidth / innerHeight, 0.1, 1000);
    camera.position.z = 12;
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setSize(innerWidth, innerHeight);
    document.getElementById('canvas-container').appendChild(renderer.rew || renderer.domElement);
    const sphere = new THREE.Mesh(
      new THREE.SphereGeometry(4.5, 24, 24),
      new THREE.MeshBasicMaterial({ color: 0x00a2ff, wireframe: true, transparent: true, opacity: 0.35 })
    );
    scene.add(sphere);
    (function loop() { requestAnimationFrame(loop); sphere.rotation.y += 0.004; renderer.render(scene, camera); })();

    function log(msg) {
      const el = document.getElementById('logs');
      el.textContent += "\\n> " + msg;
      el.scrollTop = el.scrollHeight;
    }

    async function sendCmd(override) {
      const input = document.getElementById('cmd');
      const command = (override ?? input.value).trim();
      if (!command) return;
      if (!override) input.value = "";
      log("CMD: " + command);
      try {
        const res = await fetch('/command', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ command })
        });
        const data = await res.json();
        document.getElementById('output').textContent = data.response || "";
        document.getElementById('mode-badge').textContent = (data.mode || "online").toUpperCase();
      } catch (e) {
        log("ERROR: " + e.message);
      }
    }
  </script>
</body>
</html>
"""


class JupiterBrain:
    def __init__(self):
        self.online_mode = True
        self.offline_dictionary = {
            "hello": {"tamil": "வணக்கம்", "hindi": "नमस्ते", "spanish": "Hola"},
            "how are you": {"tamil": "எப்படி இருக்கிறீர்கள்?", "hindi": "आप कैसे हैं?", "spanish": "¿Cómo estás?"},
            "system secure": {"tamil": "அமைப்பு பாதுகாப்பானது", "hindi": "सिस्टम सुरक्षित है", "spanish": "Sistema seguro"},
        }

    def speak(self, text: str):
        print(f"[TTS]: {text}")
        if tts:
            try:
                tts.speak(text)
            except Exception:
                pass

    def ask_llm(self, prompt: str) -> str | None:
        if not (self.online_mode and AI_API_URL and AI_API_KEY):
            return None
        try:
            resp = requests.post(
                AI_API_URL,
                headers={
                    "Authorization": f"Bearer {AI_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": AI_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=12,
            )
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"].strip()
        except Exception as exc:
            return f"[LLM Fallback Error] {exc}"

    def run_command_logic(self, raw_cmd: str) -> dict:
        cmd = (raw_cmd or "").strip()
        low = cmd.lower()
        if not cmd:
            return {"response": "Empty command.", "mode": "online" if self.online_mode else "offline"}

        if "protect" in low or "secure" in low:
            self.online_mode = False
            self.speak("Shields up.")
            return {"response": "Offline shield mode enabled.", "mode": "offline"}

        if "online" in low or "unshield" in low:
            self.online_mode = True
            return {"response": "Online mode restored.", "mode": "online"}

        if low.startswith(("upload", "save file")):
            path = os.path.join(get_vault_dir(), "saved_asset.dat")
            with open(path, "w", encoding="utf-8") as f:
                f.write(cmd)
            return {"response": f"Saved to app vault: {path}", "mode": "online" if self.online_mode else "offline"}

        if low.startswith("call "):
            digits = "".join(ch for ch in cmd if ch.isdigit())
            if not digits:
                return {"response": "Provide a phone number.", "mode": "online"}
            if telephony:
                try:
                    telephony.make_call(tel=digits)
                    return {"response": f"Dialing {digits}.", "mode": "online"}
                except Exception as exc:
                    return {"response": f"Dial failed: {exc}", "mode": "online"}
            return {"response": f"Telephony unavailable on this build; target: {digits}", "mode": "online"}

        if low.startswith("translate ") and " to " in low:
            body = cmd[10:]
            phrase, lang = body.rsplit(" to ", 1)
            phrase, lang = phrase.strip(), lang.strip().lower()
            if self.online_mode:
                try:
                    q = urllib.parse.quote(phrase)
                    r = requests.get(
                        f"https://api.mymemory.translated.net/get?q={q}&langpair=en|{lang}",
                        timeout=5,
                    ).json()
                    translated = r.get("responseData", {}).get("translatedText")
                    if translated:
                        return {"response": translated, "mode": "online"}
                except Exception:
                    pass
            cached = self.offline_dictionary.get(phrase.lower(), {}).get(lang)
            if cached:
                return {"response": f"[Offline] {cached}", "mode": "offline"}
            return {"response": "Translation unavailable offline.", "mode": "offline"}

        llm_reply = self.ask_llm(cmd)
        if llm_reply:
            self.speak(llm_reply[:180])
            return {"response": llm_reply, "mode": "online"}

        return {
            "response": "No AI endpoint configured (set JUPITER_AI_URL and JUPITER_AI_KEY). Local command noted.",
            "mode": "online" if self.online_mode else "offline",
        }


GLOBAL_BRAIN = JupiterBrain()


class ReusableTCPServer(socketserver.TCPServer):
    allow_reuse_address = True


class JupiterServerHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/index.html"):
            body = HTML_UI_CONTENT.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path != "/command":
            self.send_response(404)
            self.end_headers()
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            result = GLOBAL_BRAIN.run_command_logic(str(payload.get("command", "")))
        except Exception as exc:
            result = {"response": f"Bad request: {exc}", "mode": "online"}

        body = json.dumps(result).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


def launch_jupiter_server():
    with ReusableTCPServer(("127.0.0.1", PORT), JupiterServerHandler) as httpd:
        httpd.serve_forever()


class GateScreen(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        layout = BoxLayout(orientation="vertical", padding=24, spacing=12)
        layout.add_widget(Label(text="JUPITER ACCESS GATE", font_size=22))
        self.pass_input = TextInput(password=True, multiline=False, hint_text="Master passcode")
        layout.add_widget(self.pass_input)
        btn = Button(text="UNLOCK & LAUNCH HUD", size_hint_y=None, height=52)
        btn.bind(on_press=self.unlock)
        layout.add_widget(btn)
        self.status = Label(text="", color=(1, 0.3, 0.3, 1))
        layout.add_widget(self.status)
        self.add_widget(layout)

    def unlock(self, _instance):
        digest = hashlib.sha256(self.pass_input.text.encode("utf-8")).hexdigest()
        if digest != MASTER_PASSWORD_HASH:
            self.status.text = "Invalid passcode."
            return
        self.status.text = ""
        self.pass_input.text = ""
        self.manager.current = "hud"
        Clock.schedule_once(lambda _dt: App.get_running_app().open_hud(), 0.1)


class HudScreen(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        layout = BoxLayout(orientation="vertical", padding=24)
        layout.add_widget(Label(text=f"HUD server running on http://127.0.0.1:{PORT}"))
        self.add_widget(layout)


class UnifiedJupiterApp(App):
    def build(self):
        threading.Thread(target=launch_jupiter_server, daemon=True).start()
        if USING_ANDROID:
            request_permissions([Permission.INTERNET, Permission.CALL_PHONE])
        sm = ScreenManager()
        sm.add_widget(GateScreen(name="gate"))
        sm.add_widget(HudScreen(name="hud"))
        return sm

    @run_on_ui_thread
    def open_hud(self):
        url = f"http://127.0.0.1:{PORT}"
        if USING_ANDROID:
            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            WebView = autoclass("android.webkit.WebView")
            WebViewClient = autoclass("android.webkit.WebViewClient")
            view = WebView(activity)
            view.getSettings().setJavaScriptEnabled(True)
            view.getSettings().setDomStorageEnabled(True)
            view.setWebViewClient(WebViewClient())
            view.loadUrl(url)
            activity.setContentView(view)
        else:
            webbrowser.open(url)


if __name__ == "__main__":
    UnifiedJupiterApp().run()
    
