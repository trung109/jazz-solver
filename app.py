"""Local web app for the Jazz trait solver.

Run:  python app.py            (opens http://127.0.0.1:8019 in your browser)
      python app.py --port 9000 --no-browser
"""
import argparse
import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import solver

PAGE = Path(__file__).with_name("jazz-solver.html")
_latest = 0
_lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the page moved on to a newer request

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json")

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif path == "/data":
            self._json({k: solver.DATA[k] for k in
                        ("traits", "champs", "countable", "odds", "jazz", "traitStats", "unlocks", "teamTraits",
                         "collabGroups", "craft", "uncraftable", "tactician", "roles")})
        else:
            self._send(404, b"Not found", "text/plain")

    def do_POST(self):
        global _latest
        if self.path != "/solve":
            return self._send(404, b"Not found", "text/plain")
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        except ValueError:
            return self._json({"error": "Bad request."}, 400)
        with _lock:
            _latest += 1
            seq = _latest
        try:
            out = solver.solve(req, should_stop=lambda: _latest != seq)
        except Exception as exc:  # show solver problems on the page instead of a dead request
            out = {"error": f"Solver failed: {exc}"}
        self._json(out)

    def log_message(self, *args):
        pass


def main():
    ap = argparse.ArgumentParser(description="Jazz trait solver for TFT Set 19")
    ap.add_argument("--port", type=int, default=8019)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    url = f"http://127.0.0.1:{args.port}/"
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Jazz trait solver running at {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
