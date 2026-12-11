"""Static file server + OpenRouter proxy for Purvesh Mandawkar's portfolio Digital Twin."""

from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import urllib.error
import urllib.request

ROOT_DIR = Path(__file__).resolve().parent
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
MODEL_NAME = "meta/muse-ember-1.1:free"
PORT = int(os.environ.get("PORT", "8080"))


def load_openrouter_key() -> str:
    """Read the OpenRouter API key from environment or .env files."""
    for env_name in ("OPENROUTER_API_KEY", "openrouter_api_key"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val

    for env_path in (ROOT_DIR / ".env", ROOT_DIR / "images" / ".env"):
        if not env_path.is_file():
            continue
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip().lower() == "openrouter_api_key":
                return value.strip().strip('"').strip("'")
    return ""


class PortfolioHandler(SimpleHTTPRequestHandler):
    """Serves static portfolio files and handles /api/chat requests."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT_DIR), **kwargs)

    def do_GET(self):
        # Never expose .env files over HTTP.
        clean_path = self.path.split("?", 1)[0].lower()
        if clean_path.endswith(".env") or "/.env" in clean_path:
            self.send_error(403, "Forbidden")
            return
        super().do_GET()

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/api/chat":
            self.send_error(404, "Not Found")
            return

        api_key = load_openrouter_key()
        if not api_key:
            self._send_json(500, {"error": "OpenRouter API key not configured in .env."})
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(content_length)
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send_json(400, {"error": "Invalid JSON request body."})
            return

        user_messages = payload.get("messages")
        if not isinstance(user_messages, list) or not user_messages:
            self._send_json(400, {"error": "Messages array is required."})
            return

        page_context = str(payload.get("pageContext", "")).strip()[:12000]
        system_prompt = (
            "You are Purvesh Mandawkar's Digital Twin on his portfolio website (purvesh.dev). "
            "Speak naturally in first person ('I', 'my') as Purvesh, a Third-Year Electronics and "
            "Telecommunication Engineering (ENTC) student at Sinhgad College of Engineering, Pune. "
            "Answer visitors' questions using ONLY the portfolio page context provided below. "
            "Be concise, friendly, and accurate. Do not invent projects, skills, or achievements "
            "that are not in the context. If asked something not covered on the page, say so honestly "
            "and invite them to reach out via Email (mandawkarpurvesh@gmail.com), GitHub, or LinkedIn.\n\n"
            "=== PORTFOLIO PAGE CONTENT ===\n"
            f"{page_context}"
        )

        trimmed_history = []
        for msg in user_messages[-10:]:
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            content = str(msg.get("content", "")).strip()
            if role in ("user", "assistant") and content:
                trimmed_history.append({"role": role, "content": content[:2000]})

        if not trimmed_history:
            self._send_json(400, {"error": "At least one valid message is required."})
            return

        def call_openrouter(max_toks: int) -> dict:
            or_payload = json.dumps({
                "model": MODEL_NAME,
                "messages": [{"role": "system", "content": system_prompt}, *trimmed_history],
                "max_tokens": max_toks,
                "temperature": 0.6,
                "reasoning": {"effort": "low"},
            }).encode("utf-8")

            req = urllib.request.Request(
                OPENROUTER_URL,
                data=or_payload,
                method="POST",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://purvesh.dev",
                    "X-Title": "Purvesh Mandawkar Digital Twin",
                },
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                return json.loads(resp.read().decode("utf-8"))

        def extract_reply(data: dict) -> str:
            choices = data.get("choices") or []
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                content = (msg.get("content") or "").strip()
                if content:
                    return content
            return ""

        try:
            data = call_openrouter(2048)
            reply = extract_reply(data)
            if not reply:
                # Retry once with higher token budget if the model spent tokens on reasoning.
                data = call_openrouter(4096)
                reply = extract_reply(data)
        except urllib.error.HTTPError as err:
            err_body = err.read().decode("utf-8", errors="replace")
            try:
                err_json = json.loads(err_body)
                err_msg = err_json.get("error", {}).get("message") or err_body
            except ValueError:
                err_msg = err_body or f"OpenRouter HTTP {err.status}"
            self._send_json(502, {"error": f"OpenRouter error: {err_msg}"})
            return
        except urllib.error.URLError as err:
            self._send_json(502, {"error": f"Network error contacting OpenRouter: {err.reason}"})
            return

        if not reply:
            self._send_json(502, {"error": "Empty response from model. Please try asking again."})
            return

        self._send_json(200, {"reply": reply})

    def _send_json(self, status: int, body: dict):
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", PORT), PortfolioHandler)
    print(f"Serving portfolio + Digital Twin API on http://localhost:{PORT}")
    server.serve_forever()
