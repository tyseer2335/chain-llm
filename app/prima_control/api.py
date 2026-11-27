"""The bridge the UI talks to: the pywebview window calls Api directly, and --browser
mode reaches the same Api over HTTP on 127.0.0.1 (for testing the UI in a browser).
Only the actions listed in ACTIONS can be called."""

import json
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

UI_DIR = Path(__file__).parent / "ui"
ACTIONS = {
    "add_device", "remove_device", "rename_device", "toggle_build_steps", "check", "check_all", "set_selected",
    "move", "set_model", "add_model", "copy_model", "upload_model", "set_split_mode", "set_window", "set_option",
    "start_ring", "stop_ring", "send_chat", "stop_chat", "clear_chat", "run_benchmark",
}


class Api:
    def __init__(self, controller):
        self._c = controller

    def call(self, name, args=None):
        if name not in ACTIONS:
            raise ValueError("unknown action: " + str(name))
        result = getattr(self._c, name)(*(args or []))
        return result if isinstance(result, (bool, int, str, type(None))) else True

    def pick_model_file(self):
        """The desktop window's file dialog for a .gguf; its path, or "" if cancelled."""
        import webview
        if not webview.windows:
            return ""
        kind = webview.FileDialog.OPEN if hasattr(webview, "FileDialog") else webview.OPEN_DIALOG
        chosen = webview.windows[0].create_file_dialog(kind, allow_multiple=False,
                                                       file_types=("GGUF models (*.gguf)", "All files (*.*)"))
        return chosen[0] if chosen else ""

    def state(self, version=-1):
        """The snapshot, or just {"version"} when nothing changed since `version`."""
        if version == self._c.version:
            return {"version": version, "unchanged": True}
        return self._c.snapshot()


def serve(api, port=8765):
    """Serve the UI and the Api on 127.0.0.1 only. Returns the server (runs in a thread)."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/api/state":
                v = int(parse_qs(url.query).get("v", ["-1"])[0])
                return self._send(200, api.state(v))
            name = "index.html" if url.path in ("/", "") else url.path.lstrip("/")
            path = (UI_DIR / name).resolve()
            if UI_DIR.resolve() not in path.parents or not path.is_file():
                return self._send(404, {"error": "not found"})
            self._send(200, path.read_bytes(), mimetypes.guess_type(path.name)[0] or "application/octet-stream")

        def do_POST(self):
            if self.path != "/api/call":
                return self._send(404, {"error": "not found"})
            if self.headers.get("Origin") not in (None, f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                return self._send(403, {"error": "forbidden"})
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            try:
                return self._send(200, {"result": api.call(body.get("name"), body.get("args"))})
            except (ValueError, TypeError) as e:
                return self._send(400, {"error": str(e)})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
