"""Loopback UI transport. No network API for reading arbitrary local paths."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
from urllib.parse import quote

from . import bookmarks, db, ingest, reader, sample, packet

WEB = Path(__file__).resolve().parents[1] / "web"
MIME = {".html": "text/html; charset=utf-8", ".css": "text/css", ".js": "text/javascript",
        ".woff": "font/woff", ".webp": "image/webp", ".svg": "image/svg+xml"}
STATIC = {"/" + file.relative_to(WEB).as_posix(): file for file in WEB.rglob("*") if file.suffix in MIME}
STATIC["/"] = WEB / "index.html"


def _thread(conn, **kwargs):
    result = reader.thread(conn, **kwargs)
    notes = dict(conn.execute("SELECT node,note FROM bookmarks WHERE snapshot=? AND chat=?",
                              (kwargs["snapshot"], kwargs["chat"])))
    for msg in result["items"]:
        msg["bookmark"] = notes.get(msg["id"])
    return result


def _activity(conn, snapshot):
    branches = conn.execute("""
        SELECT sum(branches + EXISTS(SELECT 1 FROM nodes n WHERE n.snapshot=c.snapshot
            AND n.chat=c.id AND n.parent=c.current))
        FROM chats c WHERE snapshot=?
    """, (snapshot,)).fetchone()[0]
    rows = conn.execute("""
        SELECT r.*,c.title FROM review_progress r JOIN chats c ON r.chat=c.id AND r.snapshot=c.snapshot
        WHERE r.snapshot=? ORDER BY r.saved DESC LIMIT 25
    """, (snapshot,))
    counts = conn.execute("""SELECT coalesce(sum(done),0),coalesce(sum(gap<>''),0)
                           FROM review_progress WHERE snapshot=?""", (snapshot,)).fetchone()
    return {"branches": branches or 0, "done": counts[0], "gaps": counts[1],
            "items": [dict(row) for row in rows], "bookmarks": bookmarks.list_bookmarks(conn,snapshot,1)["total"]}


READS = {"snapshots": reader.snapshots, "browse": reader.browse, "search": reader.search,
         "thread": _thread, "models": reader.models, "citation": reader.citation,
         "bookmarks": bookmarks.list_bookmarks, "gallery": reader.gallery, "activity": _activity,
         "asset": ingest.read_asset, "raw": reader.raw_chat, "packet": packet.build}


class Server(ThreadingHTTPServer):
    def __init__(self, port, database=None):
        super().__init__(("127.0.0.1", port), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.token = secrets.token_hex(32)
        self.database = database
        self.temp = tempfile.TemporaryDirectory(prefix="nova-sample-")
        self.sample_path = None
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.state = {"status": "idle"}

    def server_close(self):
        super().server_close()
        if hasattr(self, "temp"):
            self.temp.cleanup()

    def resolve_database(self, demo):
        if not demo:
            return self.database
        with self.lock:
            if not self.sample_path:
                self.sample_path = sample.build(Path(self.temp.name))
            return self.sample_path

    def start_import(self, source, label=""):
        if not isinstance(source, str) or not isinstance(label, str) or len(label) > 120:
            raise ValueError("Choose a backup and a short name.")
        source = source.strip().strip('"')
        if not source or not Path(source).expanduser().is_absolute():
            raise ValueError("Choose a file or enter its full local path.")

        def progress(status):
            if self.cancel.is_set():
                raise ValueError("Import canceled. Your previous archive is unchanged.")
            self.state = {"status": "running", "detail": status}

        def run():
            try:
                with closing(db.connect(self.database)) as conn:
                    info = ingest.import_archive(conn, source, label, progress)
                self.state = {"status": "ready", "snapshot": info["id"]}
            except (ValueError, LookupError, OSError, sqlite3.Error) as exc:
                self.state = {"status": "error", "detail": str(exc)}
            except Exception:
                self.state = {"status": "error", "detail": "Unable to index this export. Check its format."}

        with self.lock:
            if self.state["status"] == "running":
                raise ValueError("An import is already running.")
            self.cancel.clear()
            progress("Opening backup")
            threading.Thread(target=run, daemon=True).start()
        return self.state


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Do not retain archive activity.

    def _host_ok(self):
        return self.headers.get("Host") == self.server.origin[7:]

    def _reply(self, payload, mime="application/json", status=200, download=None):
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=True).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob:; media-src blob:; "
                         "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if download:
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(download, safe=""))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if not self._host_ok():
            return self._reply({}, status=403)
        file = STATIC.get(self.path.split("?")[0])
        if not file:
            return self._reply({}, status=404)
        body = file.read_bytes()
        if file.suffix == ".html":
            body = body.replace(b"__SESSION_TOKEN__", self.server.token.encode())
        return self._reply(body, MIME[file.suffix])

    def do_POST(self):
        if not (self._host_ok() and self.headers.get("Origin") == self.server.origin
                and self.headers.get("X-Archive") == self.server.token
                and self.headers.get_content_type() == "application/json"):
            return self._reply({}, status=403)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 65536:
                raise ValueError("Invalid request size.")
            args = json.loads(self.rfile.read(length))
            if not isinstance(args, dict) or not self.path.startswith("/api/"):
                raise ValueError("Invalid request.")
            name = self.path[5:]
            demo = args.pop("demo", False)
            result = self._dispatch(name, args, demo)
            if name == "asset":
                body, mime, filename = result
                return self._reply(body, mime, download=filename if mime == "application/octet-stream" else None)
            return self._reply(result)
        except (ValueError, LookupError) as exc:
            self._reply({"error": str(exc)}, status=400)
        except (TypeError, OverflowError, RecursionError):
            self._reply({"error": "Invalid request parameters."}, status=400)
        except (sqlite3.Error, OSError):
            self._reply({"error": "Local storage unavailable. If an import is running, retry when it completes."}, status=409)

    def _dispatch(self, name, args, demo):
        if demo and name in ("import", "pick", "cancel", "status"):
            raise ValueError("The sample has no import queue.")
        if name == "pick":
            kind = "folder" if args.get("kind") == "folder" else "file"
            try:
                path = subprocess.check_output([sys.executable, "-m", "archive.picker", kind],
                                               stderr=subprocess.DEVNULL, timeout=300)
            except (subprocess.SubprocessError, OSError):
                raise ValueError("Native picker unavailable. Paste the full path on this computer.") from None
            return {"source": path.decode("utf8")}
        if name == "import":
            return self.server.start_import(**args)
        if name == "cancel":
            self.server.cancel.set()
            return {"ok": True}
        if name == "status":
            return self.server.state
        with closing(db.connect(self.server.resolve_database(demo))) as conn:
            if name == "bookmark":
                return bookmarks.save(conn, **args)
            if name not in READS:
                raise ValueError("Unknown action.")
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            return READS[name](conn, **args)
