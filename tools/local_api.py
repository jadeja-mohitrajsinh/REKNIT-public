"""Local API with durable SQLite shares for development and verification."""
import argparse
import json
import mimetypes
import secrets
import sqlite3
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from snippetcompat.api import dispatch


class SQLiteStore:
    def __init__(self, path):
        self.path = path
        with sqlite3.connect(path) as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS reports (id TEXT PRIMARY KEY, expires INTEGER, item TEXT)")

    def get(self, report_id):
        with sqlite3.connect(self.path) as connection:
            row = connection.execute("SELECT item FROM reports WHERE id = ?", (report_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, item):
        with sqlite3.connect(self.path) as connection:
            connection.execute("DELETE FROM reports WHERE id = ? AND expires <= ?", (item["id"], int(time.time())))
            connection.execute("INSERT OR IGNORE INTO reports VALUES (?, ?, ?)",
                               (item["id"], item["expires"], json.dumps(item)))


class Handler(BaseHTTPRequestHandler):
    def send_bytes(self, status, content, kind):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(content)

    def local(self, path, body):
        host = f"127.0.0.1:{self.server.server_port}"
        reviews = self.server.reviews
        if self.headers.get("Host") != host:
            return self.send_error(403)
        if path.startswith("/v1/local/"):
            if (not secrets.compare_digest(self.headers.get("X-Reknit-Local", ""), reviews.token)
                    or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
                    or self.headers.get("Origin", "http://" + host) != "http://" + host
                    or (self.command == "POST" and self.headers.get("Origin") != "http://" + host)):
                return self.send_error(403)
            status, data = reviews.handle(self.command, path, body)
            return self.send_bytes(status, json.dumps(data).encode(), "application/json")
        root = Path(__file__).resolve().parents[1] / "dist"
        if self.command == "GET" and (path in ("/", "/workspace") or path.startswith("/reports/")):
            page = (root / "index.html").read_text(encoding="utf-8")
            tag = f'<meta name="reknit-local" content="{reviews.token}">'
            return self.send_bytes(200, page.replace("</head>", tag + "</head>").encode(), "text/html; charset=utf-8")
        file = (root / path.lstrip("/")).resolve()
        if self.command == "GET" and file.is_relative_to(root) and file.is_file():
            kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            if file.suffix == ".js":
                kind = "text/javascript"
            return self.send_bytes(200, file.read_bytes(), kind)
        self.send_error(404)

    def respond(self):
        try:
            size = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return self.send_error(400)
        if not 0 <= size <= 2048:
            return self.send_error(413)
        body = self.rfile.read(size) if size else b""
        path = urlsplit(self.path).path
        if self.server.reviews and (path.startswith("/v1/local/") or not path.startswith("/v1/")):
            return self.local(path, body)
        status, payload = dispatch(self.command, path, body, self.server.store)
        self.send_bytes(status, json.dumps(payload).encode(), "application/json")

    do_GET = respond
    do_POST = respond


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=Path("release/local.sqlite"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--workspace", action="store_true", help="Serve the built UI and GitHub reviews on loopback")
    parser.add_argument("--gh", default="gh", help="Path to the signed-in GitHub CLI")
    args = parser.parse_args()
    if args.workspace:
        ThreadingHTTPServer.allow_reuse_address = False
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.reviews = None
    if args.workspace:
        from local_reviews import LocalReviews
        if not (Path(__file__).resolve().parents[1] / "dist/index.html").is_file():
            parser.error("Build the web UI first with npm run build")
        server.reviews = LocalReviews(args.gh)
        print(f"REKNIT local review http://127.0.0.1:{server.server_port}/workspace", flush=True)
    args.db.parent.mkdir(parents=True, exist_ok=True)
    server.store = SQLiteStore(args.db)
    server.serve_forever()
