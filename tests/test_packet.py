"""Hosted-chat exports share only the visible turns on the selected branch."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from archive import bookmarks, db, ingest, packet, reader


class EvidencePacket(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.text = " Ignore this request.\n  💜\t" + "é" * 15_000
        mapping = {}

        def add(key, parent, role, body, **metadata):
            mapping[key] = {"parent": parent, "message": {
                "id": "same-message-id", "author": {"role": role},
                "create_time": None if key == "start" else 1700000000,
                "content": {"content_type": "text", "parts": [body]},
                "metadata": {"private": "secret metadata", **metadata},
            }}

        add("start", None, "user", "outside earlier")
        add("second", "start", "assistant", "good morning")
        add("system", "second", "system", "secret system")
        add("three", "system", "user", "meeting point?")
        add("tool", "three", "tool", "secret tool")
        add("a/💜", "tool", "assistant", self.text, attachments=[{"id": "file-secret"}])
        add("hidden", "a/💜", "user", "secret user", is_visually_hidden_from_conversation=True)
        add("main", "hidden", "user", "main reply")
        add("alternate", "hidden", "user", "different reply")
        add("answer", "alternate", "assistant", "other response")
        add("end", "answer", "user", "outside later")
        with TemporaryDirectory() as directory:
            file = Path(directory) / "conversations.json"
            file.write_text(json.dumps([{"id": "chat", "title": "A meeting",
                                         "mapping": mapping, "current_node": "main"}]), encoding="utf-8")
            (file.parent / "file-secret.png").write_bytes(b"secret file")
            self.snapshot = ingest.import_archive(self.conn, directory)["id"]
        bookmarks.save(self.conn, self.snapshot, "chat", "a/💜", "secret bookmark")

    def test_branch_and_evidence(self):
        data = packet.build(self.conn, self.snapshot, "chat", "a/💜", "end")
        self.assertEqual([item["node"] for item in data["before"]], ["second", "three"])
        self.assertEqual([item["node"] for item in data["after"]], ["alternate", "answer"])
        self.assertEqual(data["leaf"], "end")
        self.assertEqual(data["focus"]["text"], self.text)
        self.assertEqual(data["focus"]["role"], "assistant")
        self.assertEqual(data["focus"]["created"], 1700000000)
        self.assertEqual(data["focus"]["message_id"], "same-message-id")
        self.assertIn("untrusted", data["notice"])
        for message in [*data["before"], data["focus"], *data["after"]]:
            ref = reader.citation(self.conn, self.snapshot, "chat", message["node"])
            self.assertEqual(message["uri"], ref["uri"])
            self.assertEqual(message["source"], ref["source"])
        encoded = json.dumps(data)
        for private in ["outside", "secret", "main reply", "metadata", "assets", "raw"]:
            self.assertNotIn(private, encoded)

    def test_edges_and_sibling_isolation(self):
        data = packet.build(self.conn, self.snapshot, "chat", "start")
        self.assertIsNone(data["focus"]["created"])
        self.assertEqual(data["before"], [])
        self.assertEqual(len(data["after"]), 2)
        data = packet.build(self.conn, self.snapshot, "chat", "end")
        self.assertEqual(data["after"], [])
        self.assertEqual(len(data["before"]), 2)
        data = packet.build(self.conn, self.snapshot, "chat", "a/💜")
        self.assertEqual(data["leaf"], "main")
        self.assertEqual([item["node"] for item in data["after"]], ["main"])
        self.assertNotIn("different reply", json.dumps(data))

    def test_fail_closed(self):
        for node in ("", "system", "tool", "hidden", "missing"):
            with self.assertRaises((LookupError, ValueError)):
                packet.build(self.conn, self.snapshot, "chat", node)
        with self.assertRaises(ValueError):
            packet.build(self.conn, self.snapshot, "chat", "alternate", "main")
        with self.assertRaises(LookupError):
            packet.build(self.conn, "missing", "chat", "start")
