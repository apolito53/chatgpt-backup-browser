"""Synthetic archives only. Exercise the same folder, ZIP and file paths as production."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib

from archive import db, ingest


def _node(parent, role, *parts, metadata=None, **fields):
    return {"parent": parent, "message": {
        "id": "repeatable-id", "author": {"role": role}, "create_time": 1000.9,
        "metadata": metadata or {}, "content": {"content_type": "multimodal_text", "parts": list(parts)},
        **fields,
    }}


def _chat(key, text="An ordinary question"):
    return {"conversation_id": key, "title": "Branches", "current_node": "answer",
            "create_time": 999, "update_time": 2000, "mapping": {
                "answer": _node("question", "assistant", "The reply",
                                metadata={"resolved_model_slug": "actual-choice", "model_slug": "default"}),
                "question": _node("root", "user", text),
                "root": {"message": None, "parent": None},
                "sibling": _node("question", "assistant", "Alternate path"),
            }}


def _write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return path


class Ingestion(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.folder = self.root / "export"
        self.folder.mkdir()
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)

    def scalar(self, sql):
        return self.conn.execute(sql).fetchone()[0]

    def load(self, source=None, **kwargs):
        return ingest.import_archive(self.conn, source or self.folder, **kwargs)

    def parts(self):
        names = ["conversations-000.json", "conversations-001.json"]
        files = [_write(self.folder / name, [_chat(f"chat-{i}")]) for i, name in enumerate(names)]
        _write(self.folder / "shared_conversations.json", [{"title": "sharing metadata"}])
        _write(self.folder / "sectioned_conversations.json", [])
        manifest = {
            "logical_files": {"conversations.json": {"files": names, "shard_count": 2}},
            "export_files": [{"path": p.name, "size_bytes": p.stat().st_size} for p in files],
        }
        _write(self.folder / "export_manifest.json", manifest)
        return manifest

    def test_manifest_import_raw_and_branches(self):
        self.parts()
        record = self.load()
        self.assertEqual((record["chats"], record["messages"], record["parts"]), (2, 4, 2))
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM search_index"), 6)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM nodes"), 8)
        self.assertEqual(self.scalar("SELECT SUM(branches) FROM chats"), 4)
        self.assertEqual(self.scalar("SELECT SUM(selected) FROM nodes"), 6)
        self.assertEqual(self.scalar("SELECT model FROM nodes WHERE id='answer'"), "actual-choice")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM nodes n JOIN nodes p "
                                     "ON n.chat=p.chat AND n.parent=p.id WHERE n.ordinal<=p.ordinal"), 0)
        decoded = zlib.decompress(self.scalar("SELECT raw FROM chats WHERE id='chat-1'"))
        self.assertEqual(json.loads(decoded), _chat("chat-1"))

    def test_missing_truncated_ambiguous_and_metadata_only_sources(self):
        self.parts()
        last = self.folder / "conversations-001.json"
        last.write_bytes(b"[]")
        with self.assertRaisesRegex(ValueError, "Size mismatch"):
            self.load()
        last.unlink()
        with self.assertRaisesRegex(ValueError, "Missing transcript"):
            self.load()
        (self.folder / "export_manifest.json").unlink()
        _write(self.folder / "conversations-002.json", [_chat("other")])
        with self.assertRaisesRegex(ValueError, "consecutive"):
            self.load()
        _write(last, [_chat("second")])
        self.assertEqual(self.load()["chats"], 3)
        _write(self.folder / "conversations.json", [_chat("ambiguous")])
        with self.assertRaisesRegex(ValueError, "Both"):
            self.load()
        for f in self.folder.glob("conversations*.json"):
            f.unlink()
        with self.assertRaisesRegex(ValueError, "No conversation"):
            self.load()
        for f in self.folder.glob("*"):
            with self.assertRaises(ValueError):
                self.load(f)

    def test_file_identity_reimport_annotation_and_failed_replacement(self):
        source = _write(self.folder / "conversations.json", [_chat("A")])
        first = self.load(source, label="First copy")
        self.conn.execute("INSERT INTO bookmarks VALUES (?,'A','question','My note',1)", (first["id"],))
        copied = self.root / "copy.json"
        copied.write_bytes(source.read_bytes())
        same = self.load(copied)
        self.assertEqual(first["id"], same["id"])
        self.assertEqual(same["path"], str(copied.resolve()))
        self.assertEqual(same["label"], "First copy")
        self.assertEqual(self.scalar("SELECT note FROM bookmarks"), "My note")
        self.assertEqual(self.scalar("SELECT count(*) FROM search_index"), 3)
        second = self.load(_write(source, [_chat("B")]))
        self.assertNotEqual(first["id"], second["id"])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.load(_write(source, [_chat("B"), _chat("B")]))
        self.assertEqual(self.scalar("SELECT count(*) FROM snapshots"), 2)
        self.assertEqual(self.scalar("SELECT count(*) FROM search_index"), 6)
        self.assertFalse(self.conn.in_transaction)

    def test_cancel_preserves_prior_snapshot_and_search(self):
        self.parts()
        first = self.load()

        def cancel(status):
            if "part 2" in status:
                self.assertEqual(self.scalar("SELECT count(*) FROM nodes"), 4)
                raise InterruptedError("cancel")

        with self.assertRaises(InterruptedError):
            self.load(label="Interrupted", progress=cancel)
        self.assertEqual(self.scalar("SELECT label FROM snapshots"), first["label"])
        self.assertEqual(self.scalar("SELECT count(*) FROM search_index"), 6)
        self.assertFalse(self.conn.in_transaction)

    def test_hidden_nontext_and_tool_directed_records_are_never_indexed(self):
        chat = _chat("A")
        chat["mapping"].update({
            "tool": _node("answer", "tool", "skip this"),
            "system": _node("tool", "system", "skip this"),
            "directed": _node("system", "assistant", "skip this", recipient="tool"),
            "hidden": _node("directed", "user", "skip this",
                            metadata={"is_visually_hidden_from_conversation": True}),
            "reason": _node("hidden", "assistant", content={"content_type": "thoughts", "text": "skip this"}),
            "blank": _node("reason", "assistant", "", metadata={"id": "meaningless metadata"}),
        })
        chat["current_node"] = "blank"
        self.assertEqual(self.load(_write(self.root / "input.json", [chat]))["messages"], 2)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM search_index WHERE search_index MATCH 'skip'"), 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM nodes"), 10)
        chat["mapping"]["question"]["parent"] = "answer"
        with self.assertRaisesRegex(ValueError, "Cycle"):
            self.load(_write(self.root / "cyclic.json", [chat]))

    def test_missing_selected_node_only_inferable_on_a_single_branch(self):
        chat = _chat("A")
        del chat["current_node"]
        source = self.root / "unspecified.json"
        with self.assertRaisesRegex(ValueError, "selected branch"):
            self.load(_write(source, [chat]))
        del chat["mapping"]["sibling"]
        self.load(_write(source, [chat]))
        self.assertEqual(self.scalar("SELECT current FROM chats"), "answer")

    def test_streaming_legacy_html_partial_final_batch_and_trailing_errors(self):
        # Split the marker, escaped punctuation, and multi-byte Unicode between small chunks.
        chat = _chat("A", 'x"\\]}☃' * 500)
        payload = json.dumps([chat], ensure_ascii=False)
        html = self.folder / "chat.html"
        html.write_text("<script> var jsonData = " + payload + ";</script>", encoding="utf-8")
        with patch.object(ingest, "_CHUNK", 13):
            record = self.load()
            self.assertEqual(record["chats"], 1)
            self.assertEqual(json.loads(zlib.decompress(self.scalar("SELECT raw FROM chats"))), chat)
            for bad in (payload[:-1], payload + "!", payload[:-1] + ",]", payload[1:]):
                file = self.root / "broken.json"
                file.write_text(bad, encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.load(file)
        self.assertEqual(self.scalar("SELECT count(*) FROM snapshots"), 1)

    def test_manifest_media_reconnect_magic_type_and_zip64(self):
        media = b"\x89PNG\r\n\x1a\nimage"
        chat = _chat("A")
        chat["mapping"]["question"] = _node("root", "user", {
            "content_type": "image_asset_pointer", "asset_pointer": "sediment://file_a1"},
            metadata={"attachments": [{"id": "file_a1"}]})
        source = _write(self.folder / "conversations-000.json", [chat])
        _write(self.folder / "export_manifest.json", {
            "logical_files": {"conversations.json": {"files": [source.name], "shard_count": 1}},
            "export_files": [{"path": source.name, "size_bytes": source.stat().st_size},
                             {"path": "file_a1.dat", "size_bytes": len(media)}],
        })
        _write(self.folder / "conversation_asset_file_names.json", {"file_a1.dat": "photo.jpg"})
        snapshot = self.load()["id"]
        asset = self.scalar("SELECT id FROM assets")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM node_assets"), 1)
        with self.assertRaises(LookupError):
            ingest.read_asset(self.conn, snapshot, asset)
        (self.folder / "file_a1.dat").write_bytes(media)
        self.assertEqual(ingest.read_asset(self.conn, snapshot, asset), (media, "image/png", "photo.jpg"))
        packed = self.root / "backup.zip"
        with zipfile.ZipFile(packed, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for p in self.folder.iterdir():
                with archive.open("nested/" + p.name, "w", force_zip64=True) as f:
                    f.write(p.read_bytes())
        self.assertEqual(self.load(packed)["id"], snapshot)
        self.assertEqual(self.scalar("SELECT id FROM assets"), asset)
        self.assertEqual(ingest.read_asset(self.conn, snapshot, asset), (media, "image/png", "photo.jpg"))
        with patch.object(ingest, "_ASSET_LIMIT", 4), self.assertRaisesRegex(ValueError, "limit"):
            ingest.read_asset(self.conn, snapshot, asset)
        self.assertEqual(ingest._mime(b"<svg onload=script>"), "application/octet-stream")

    def test_zip_unsafe_member_and_folder_symlink_rejected(self):
        packed = self.root / "bad.zip"
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr("../conversations.json", json.dumps([_chat("X")]))
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            self.load(packed)
        chat = _chat("A")
        chat["mapping"]["question"]["message"]["metadata"]["attachments"] = [{"id": "file-example"}]
        _write(self.folder / "conversations.json", [chat])
        media = self.folder / "file-example-camera.png"
        media.write_bytes(b"image")
        snapshot = self.load()["id"]
        asset = self.scalar("SELECT id FROM assets")
        self.assertTrue(asset)
        outside = self.root / "other-file"
        media.rename(outside)
        try:
            media.symlink_to(outside)
        except OSError:
            self.skipTest("Symlinks unavailable")
        with self.assertRaises(LookupError):
            ingest.read_asset(self.conn, snapshot, asset)
