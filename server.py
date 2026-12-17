"""Static file server + OpenRouter proxy for Purvesh Mandawkar's portfolio Digital Twin."""

from collections import defaultdict
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.request

ROOT_DIR = Path(__file__).resolve().parent
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
MODEL_NAME = "nvidia/nemotron-3.5-lightning:free"
PORT = int(os.environ.get("PORT", "8080"))
MAX_BODY_BYTES = 64 * 1024
RATE_LIMIT_MAX = 20
RATE_LIMIT_WINDOW = 60.0
ALLOWED_ORIGINS = {
    "https://purvesh.dev",
    "https://www.purvesh.dev",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
}

_REQUEST_LOG: dict[str, list[float]] = defaultdict(list)


def is_rate_limited(client_ip: str) -> bool:
    """Allow at most RATE_LIMIT_MAX requests per IP within RATE_LIMIT_WINDOW seconds."""
    now = time.monotonic()
    recent = [ts for ts in _REQUEST_LOG[client_ip] if now - ts < RATE_LIMIT_WINDOW]
    if len(recent) >= RATE_LIMIT_MAX:
        _REQUEST_LOG[client_ip] = recent
        return True
    recent.append(now)
    _REQUEST_LOG[client_ip] = recent
    return False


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
        if ".env" in clean_path.split("/")[-1]:
            self.send_error(403, "Forbidden")
            return
        super().do_GET()

    def do_OPTIONS(self):
        if self.path.split("?", 1)[0] == "/api/chat":
            self.send_response(204)
            self._add_cors_headers()
            self.end_headers()
            return
        self.send_error(404, "Not Found")

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/api/chat":
            self._send_json(404, {"error": "Not Found"})
            return

        client_ip = self.client_address[0] if self.client_address else "unknown"
        if is_rate_limited(client_ip):
            self._send_json(429, {"error": "Too many requests. Please wait a moment and try again."})
            return

        api_key = load_openrouter_key()
        if not api_key:
            self._send_json(500, {"error": "OpenRouter API key not configured on the server."})
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length header."})
            return

        if content_length <= 0 or content_length > MAX_BODY_BYTES:
            status = 413 if content_length > MAX_BODY_BYTES else 400
            self._send_json(status, {"error": "Request body size is invalid or too large."})
            return

        try:
            body = self.rfile.read(content_length)
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send_json(400, {"error": "Invalid JSON request body."})
            return

        if not isinstance(payload, dict):
            self._send_json(400, {"error": "JSON object expected."})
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
                err_msg = err_json.get("error", {}).get("message") or f"OpenRouter HTTP {err.status}"
            except ValueError:
                err_msg = f"OpenRouter HTTP {err.status}"
            self._send_json(502, {"error": f"OpenRouter error: {err_msg}"})
            return
        except urllib.error.URLError as err:
            self._send_json(502, {"error": f"Network error contacting OpenRouter: {err.reason}"})
            return

        if not reply:
            self._send_json(502, {"error": "Empty response from model. Please try asking again."})
            return

        self._send_json(200, {"reply": reply})

    def _add_cors_headers(self):
        origin = self.headers.get("Origin", "")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, status: int, body: dict):
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self._add_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", PORT), PortfolioHandler)
    print(f"Serving portfolio + Digital Twin API on http://localhost:{PORT}")
    server.serve_forever()
