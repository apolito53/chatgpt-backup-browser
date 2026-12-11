"""End-to-end HTTP tests with a private server, on-disk index and synthetic source."""

from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
import unittest

from archive.server import Server


CHAT = "river / road"
OTHER = "alt?1"
IMAGE = b"\x89PNG\r\n\x1a\nsynthetic"


def _conversation():
    def node(parent, role, text, *images):
        return {"parent": parent, "message": {
            "id": "shared-message-id", "author": {"role": role}, "create_time": 42,
            "content": {"content_type": "multimodal_text", "parts": [text, *images]}}}
    return {"id": CHAT, "title": "The river", "current_node": "main", "mapping": {
        "start": node(None, "user", "Where is the river?", {
            "content_type": "image_asset_pointer", "asset_pointer": "sediment://file-image"}),
        "main": node("start", "assistant", "Near a bridge."),
        OTHER: node("start", "assistant", "By the windmill.", {
            "content_type": "image_asset_pointer", "asset_pointer": "sediment://file-other"})}}


class ServerTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.export = self.root / "synthetic export"
        self.export.mkdir()
        self.source = self.export / "conversations.json"
        self.source.write_text(json.dumps([_conversation()]), encoding="utf8")
        (self.export / "file-image.dat").write_bytes(IMAGE)
        (self.export / "file-other.dat").write_bytes(b"unknown type")
        aliases = {"file-image.dat": "image.png", "file-other.dat": "notes and things.bin"}
        (self.export / "conversation_asset_file_names.json").write_text(json.dumps(aliases), encoding="utf8")
        self.database = self.root / "test.sqlite3"
        self.server = Server(0, database=self.database)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)
        html, headers = self.request("GET", "/")
        self.assertNotIn(b"__SESSION_TOKEN__", html)
        token = re.search(rb'<meta name="session" content="([^"]+)">', html)
        self.assertIsNotNone(token)
        self.headers = {"X-Archive": token[1].decode(), "Origin": self.server.origin,
                        "Content-Type": "application/json"}
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])

    def request(self, method, path, body=None, headers=None, expected=200):
        with closing(HTTPConnection(*self.server.server_address, timeout=5)) as conn:
            conn.request(method, path, body, headers or {})
            response = conn.getresponse()
            data = response.read()
            self.assertEqual(response.status, expected, (path, data[:250]))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
            return data, response.headers

    def post(self, name, expected=200, **args):
        data, headers = self.request("POST", "/api/" + name, json.dumps(args), self.headers, expected)
        self.assertEqual(headers.get_content_type(), "application/json")
        return json.loads(data)

    def wait_for_import(self, expected):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = self.post("status")
            if result["status"] != "running":
                self.assertEqual(result["status"], expected, result)
                return result
            time.sleep(0.01)
        self.fail("Import did not reach a terminal state")

    def load(self):
        result = self.post("import", source=str(self.export), label="Synthetic")
        self.assertIn(result["status"], ("running", "ready"))
        return self.wait_for_import("ready")["snapshot"]

    def test_same_origin_session_and_request_validation(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.request("GET", "/", headers={"Host": "wrong.invalid"}, expected=403)
        self.request("GET", "/api/snapshots", expected=404)
        for changes in ({"Host": "wrong.invalid"}, {"Origin": "https://other.invalid"},
                        {"X-Archive": "different"}, {"Content-Type": "text/plain"}):
            with self.subTest(changes=changes):
                self.request("POST", "/api/snapshots", "{}", self.headers | changes, 403)
        self.request("POST", "/api/snapshots", "{}", {}, 403)
        for body in ("[", "[]", "{}" + " " * 65536):
            self.request("POST", "/api/snapshots", body, self.headers, 400)
        self.post("unknown", expected=400)
        self.post("import", source="relative.json", expected=400)
        self.assertEqual(self.post("status"), {"status": "idle"})

    def test_import_search_exact_branch_source_and_bookmarks(self):
        snap = self.load()
        rows = self.post("snapshots")
        self.assertEqual([s["id"] for s in rows], [snap])
        self.assertNotIn("path", rows[0])
        self.assertEqual(rows[0]["label"], "Synthetic")
        self.assertEqual(self.post("search", snapshot=snap, query="windmill")["total"], 0)
        hit, = self.post("search", snapshot=snap, query="windmill", all_branches=True)["items"]
        self.assertEqual((hit["chat"], hit["id"]), (CHAT, OTHER))
        args = {"snapshot": snap, "chat": CHAT, "node": OTHER}
        thread = self.post("thread", **args)
        self.assertEqual([x["id"] for x in thread["items"]], ["start", OTHER])
        self.assertEqual(thread["leaf"], OTHER)
        self.assertIsNone(thread["items"][-1]["bookmark"])
        cited = self.post("citation", **args)
        self.assertEqual(cited["uri"], f"nova-archive://{snap}/river%20%2F%20road/alt%3F1")
        self.assertTrue(cited["source"].endswith(cited["uri"]))
        self.assertIn("assistant", cited["source"])
        self.assertIn("shared-message-id", cited["source"])
        self.assertEqual(cited["message"]["body"], "By the windmill.")
        self.assertEqual(self.post("raw", snapshot=snap, chat=CHAT), _conversation())
        for route in ("citation", "thread", "bookmark"):
            self.post(route, expected=400, **(args | {"snapshot": "missing"}))
        self.post("bookmark", **args, note="First reference")
        self.post("bookmark", **args, note="Edited")
        self.assertEqual(self.post("thread", **args)["items"][-1]["bookmark"], "Edited")
        self.assertEqual(self.post("activity", snapshot=snap)["bookmarks"], 1)
        item, = self.post("bookmarks", snapshot=snap)["items"]
        self.assertEqual((item["chat"], item["node"], item["note"]), (CHAT, OTHER, "Edited"))
        self.post("bookmark", **args, remove=True)
        self.assertEqual(self.post("bookmarks")["total"], 0)

    def test_media_types_and_missing_source(self):
        snap = self.load()
        media = {m["name"]: m for m in self.post("gallery", snapshot=snap)["items"]}
        self.assertEqual(media["image.png"]["node"], "start")
        self.assertEqual(media["notes and things.bin"]["node"], OTHER)

        def fetch(name):
            params = {"snapshot": snap, "asset": media[name]["id"]}
            return self.request("POST", "/api/asset", json.dumps(params), self.headers)

        body, headers = fetch("image.png")
        self.assertEqual(body, IMAGE)
        self.assertEqual(headers.get_content_type(), "image/png")
        self.assertIsNone(headers.get("Content-Disposition"))
        body, headers = fetch("notes and things.bin")
        self.assertEqual(body, b"unknown type")
        self.assertEqual(headers.get_content_type(), "application/octet-stream")
        self.assertEqual(headers.get_content_disposition(), "attachment")
        self.assertEqual(headers.get_filename(), "notes and things.bin")
        (self.export / "file-image.dat").unlink()
        self.post("asset", expected=400, snapshot=snap, asset=media["image.png"]["id"])
        self.post("asset", expected=400, snapshot=snap, asset="not-in-this-archive")
        self.assertEqual(self.post("thread", snapshot=snap, chat=CHAT)["total"], 2)

    def test_failed_replacement_preserves_index_and_notes(self):
        snap = self.load()
        args = {"snapshot": snap, "chat": CHAT, "node": "main"}
        self.post("bookmark", **args, note="Preserve this")
        before = self.post("citation", **args)
        first = _conversation()
        first["title"] = "Partially imported"
        self.source.write_text(json.dumps([first, first]), encoding="utf8")
        self.post("import", source=str(self.export), label="Bad replacement")
        self.assertTrue(self.wait_for_import("error")["detail"])
        self.assertEqual(self.post("citation", **args), before)
        self.assertEqual(self.post("bookmarks")["items"][0]["note"], "Preserve this")
        self.assertEqual(self.post("browse", snapshot=snap, query="Partially")["total"], 0)
        self.assertEqual([s["id"] for s in self.post("snapshots")], [snap])

    def test_cancel_and_overlapping_imports(self):
        snap = self.load()
        # Hold the write lock deliberately. This keeps the import pending
        # without a timing race and allows a concurrent WAL reader to proceed.
        with closing(sqlite3.connect(self.database)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            started = self.post("import", source=str(self.export), label="Canceled")
            self.assertEqual(started["status"], "running")
            self.post("import", source=str(self.export), expected=400)
            self.assertEqual(self.post("thread", snapshot=snap, chat=CHAT)["total"], 2)
            self.post("cancel")
            conn.rollback()
        self.assertIn("cancel", self.wait_for_import("error")["detail"].lower())
        self.assertEqual(self.post("snapshots")[0]["label"], "Synthetic")
        self.assertEqual(self.load(), snap)

    def test_sample_isolation(self):
        for action in ("import", "cancel", "status", "pick"):
            self.post(action, demo=True, expected=400)
        self.assertEqual(self.post("snapshots"), [])
        example, = self.post("snapshots", demo=True)
        self.assertEqual(self.post("snapshots"), [])
        snap = self.load()
        self.assertNotEqual(snap, example["id"])
        pin = self.post("bookmarks", demo=True)["items"][0]
        target = {k: pin[k] for k in ("snapshot", "chat", "node")}
        self.post("bookmark", demo=True, **target, note="Demo only")
        self.assertEqual(self.post("bookmarks")["total"], 0)
        self.assertEqual(self.post("bookmarks", demo=True)["items"][0]["note"], "Demo only")
        self.post("citation", expected=400, **target)
        self.post("thread", expected=400, demo=True, snapshot=snap, chat=CHAT)
        asset = self.post("gallery", demo=True, snapshot=example["id"])["items"][0]
        self.post("asset", expected=400, snapshot=example["id"], asset=asset["id"])
        self.assertEqual([s["id"] for s in self.post("snapshots")], [snap])
