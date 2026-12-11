"""Regression cases where an ambiguous source could point at the wrong event."""
import json
import unittest
import zlib

from archive import db, reader


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        for snapshot, imported in (("early", 1), ("late", 2)):
            self.conn.execute("INSERT INTO snapshots(id,imported_at,path) VALUES (?,?,?)",
                              (snapshot, imported, "private/path"))
        self.chat("early", "a", "Early title", 1, "fork", 1)
        self.node("early", "a", "fork", None, "Before", 1)
        self.chat("late", "a", "Celestial atlas", 8, "tip", 3, 2)
        self.node("late", "a", "root", None, "hidden", 1, visible=False)
        self.node("late", "a", "question", "root", "Remember the blue garden?", 2)
        self.node("late", "a", "answer", "question", "Yes, blue garden! 💜", 3, model="v2")
        self.node("late", "a", "fork", "question", "The café by the park", 4, selected=False)
        self.node("late", "a", "end", "fork", "Let's go", 5, selected=False, model="v3")
        self.node("late", "a", "tool", "end", "hidden", 6, selected=False, visible=False)
        self.node("late", "a", "tip", "answer", "Blue and green garden", 7)
        self.chat("late", "b", "Observatory", 10, "fork", 1)
        self.node("late", "b", "fork", None, "I found the garden.", 1)
        self.conn.execute("INSERT INTO assets VALUES('late','dat','image.png','file.dat',123)")
        self.conn.executemany("INSERT INTO node_assets VALUES('late','a',?,'dat')",
                              [("answer",), ("end",)])

    def chat(self, snapshot, chat, title, updated, current, count, branches=1):
        raw = zlib.compress(json.dumps({"snapshot": snapshot, "chat": chat}).encode())
        self.conn.execute("INSERT INTO chats VALUES(?,?,?,?,?,?,?,?,?,?)",
                          (snapshot, chat, title, 0, updated, current, count, branches, "intro", raw))

    def node(self, snapshot, chat, key, parent, body, ordinal, selected=True,
             visible=True, model=""):
        self.conn.execute("""
            INSERT INTO nodes(snapshot,chat,id,parent,message_id,role,model,created,
                              body,selected,visible,ordinal) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
        """, (snapshot, chat, key, parent, "same-id", "assistant" if model else "user", model,
              86400 - 3 + ordinal, body, selected, visible, ordinal))

    def test_snapshots_raw_and_exact_identity(self):
        all_rows = reader.snapshots(self.conn)
        self.assertEqual([r["id"] for r in all_rows], ["late", "early"])
        self.assertNotIn("path", all_rows[0])
        self.assertEqual(reader.raw_chat(self.conn, "late", "a"), {"snapshot": "late", "chat": "a"})
        sources = []
        for snapshot, chat, expected in (("early", "a", "Before"), ("late", "a", "The café"),
                                         ("late", "b", "I found")):
            cite = reader.citation(self.conn, snapshot, chat, "fork")
            self.assertTrue(cite["message"]["body"].startswith(expected))
            self.assertIn("same-id", cite["source"])
            self.assertIn("user", cite["source"])
            self.assertIn("1970-01-", cite["source"])
            self.assertIn(cite["uri"], cite["source"])
            sources.append(cite["uri"])
        self.assertEqual(len(set(sources)), 3)

    def test_quote_uri_and_keep_locator_for_unicode_titles(self):
        self.chat("late", "a?b/#", "⭐🌌" * 500, 3, "α/ β", 1)
        self.node("late", "a?b/#", "α/ β", None, "test", 0)
        cite = reader.citation(self.conn, "late", "a?b/#", "α/ β")
        self.assertEqual(cite["uri"], "nova-archive://late/a%3Fb%2F%23/%CE%B1%2F%20%CE%B2")
        self.assertTrue(cite["source"].endswith(cite["uri"]))
        self.assertLessEqual(len(cite["source"].encode("utf-16-le")), 480 * 2)

    def test_browse_group_before_paginating(self):
        conn = self.conn
        self.assertEqual(reader.browse(conn, "late")["items"][0]["match"], "")
        hit = reader.browse(conn, "late", "garden", offset=1, limit=1)
        self.assertEqual(hit["total"], 2)
        self.assertEqual(hit["items"][0]["id"], "a")
        self.assertIn("garden", hit["items"][0]["preview"])
        self.assertNotIn("rid", hit["items"][0])
        self.assertEqual(reader.browse(conn, "late", "garden", offset=2), {"total": 2, "items": []})
        self.assertEqual(reader.browse(conn, "late", "celestial")["total"], 1)
        self.assertEqual(reader.search(conn, "late", "celestial")["total"], 0)
        self.assertEqual(reader.browse(conn, "late", model="v2")["items"][0]["match"], "answer")

    def test_search_title_operators_phrases_and_unicode(self):
        def hits(query, **filters):
            return reader.search(self.conn, "late", query, **filters)["total"]
        self.assertEqual(hits("garden blue"), 3)
        self.assertEqual(hits('"blue garden"'), 2)
        self.assertEqual(hits("blue OR garden"), 0)
        self.assertEqual(hits('blue" OR 1=1 --'), 0)
        self.assertEqual(hits("💜"), 1)
        self.assertEqual(hits("💜 garden"), 1)
        self.assertEqual(hits("cafe"), 0)
        self.assertEqual(hits("cafe", all_branches=True), 1)
        self.assertEqual(hits("hidden", all_branches=True), 0)
        self.assertEqual(hits("garden", role="assistant"), 1)
        self.assertEqual(hits("garden", model="v2"), 1)
        self.assertEqual(hits("garden", before="1970-01-01"), 2)
        self.assertEqual(hits("garden", after="1970-01-02", before="1970-01-02"), 2)
        self.assertEqual(reader.models(self.conn, "late"), ["v2", "v3"])

    def test_thread_branch_selection_and_pagination(self):
        conn = self.conn
        branch = reader.thread(conn, "late", "a", node="fork")
        self.assertEqual(branch["leaf"], "tool")
        self.assertEqual([r["id"] for r in branch["items"]], ["question", "fork", "end"])
        self.assertEqual(branch["leaves"][1]["preview"], "Let's go")
        self.assertEqual(branch["leaves"][0]["id"], "tip")
        focused = reader.thread(conn, "late", "a", node="answer", limit=1, offset=77)
        self.assertEqual(focused["offset"], 1)
        self.assertEqual(focused["items"][0]["id"], "answer")
        self.assertEqual(focused["items"][0]["assets"], [{"id": "dat", "name": "image.png", "size": 123}])
        page = reader.thread(conn, "late", "a", leaf="tool", offset=2, limit=1)
        self.assertEqual(page["total"], 3)
        self.assertEqual(page["items"][0]["id"], "end")
        self.assertEqual(reader.thread(conn, "late", "a", node="question")["leaf"], "tip")

    def test_deep_path_and_selected_interior_node(self):
        self.chat("late", "deep", "Nested", 30, "1200", 1201)
        for i in range(1205):
            self.node("late", "deep", str(i), str(i - 1) if i else None,
                      "text" if i != 1202 else "x" * 600 + "🌠", i, selected=i <= 1200)
        current = reader.thread(self.conn, "late", "deep", node="1199", limit=3)
        self.assertEqual([r["id"] for r in current["leaves"]], ["1200", "1204"])
        self.assertEqual(current["total"], 1201)
        self.assertEqual(current["offset"], 1198)
        self.assertEqual(current["leaf"], "1200")
        hit = reader.browse(self.conn, "late", "🌠", all_branches=True)["items"][0]
        self.assertIn("🌠", hit["preview"])
        alternate = reader.thread(self.conn, "late", hit["id"], node=hit["match"])
        self.assertEqual(alternate["total"], 1205)
        self.assertEqual(alternate["leaf"], "1204")

    def test_no_silent_replacement(self):
        conn = self.conn
        for snapshot, chat, key in (("missing", "a", "fork"), ("early", "b", "fork"),
                                    ("late", "a", "root"), ("early", "a", "tip")):
            with self.assertRaises(LookupError):
                reader.thread(conn, snapshot, chat, node=key)
            with self.assertRaises(LookupError):
                reader.citation(conn, snapshot, chat, key)
        with self.assertRaises(ValueError):
            reader.thread(conn, "late", "a", node="fork", leaf="tip")
        with self.assertRaises(LookupError):
            reader.thread(conn, "late", "a", leaf="question")
        with self.assertRaises(LookupError):
            reader.browse(conn, "gone")
        with self.assertRaises(LookupError):
            reader.search(conn, "gone")

    def test_validation(self):
        for bad in ({"limit": 201}, {"offset": -1}, {"after": "2026-02-29"},
                    {"after": "2026-12-11", "before": "2026-12-10"}, {"role": "system"},
                    {"all_branches": "false"}, {"query": '""'}, {"query": "a" * 513}):
            with self.assertRaises(ValueError):
                reader.search(self.conn, "late", **bad)

    def test_gallery_groups_references_and_prefers_selected(self):
        result = reader.gallery(self.conn, "late")
        self.assertEqual(result, {"items": [{"id": "dat", "name": "image.png", "size": 123,
                                             "chat": "a", "node": "answer"}], "total": 1})
        self.assertEqual(reader.gallery(self.conn, "early"), {"total": 0, "items": []})
