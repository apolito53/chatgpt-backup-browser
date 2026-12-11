"""No private exports or live Nova Memory credentials are needed."""

from contextlib import closing
import asyncio
import json
from pathlib import Path
import random
import sys
from tempfile import TemporaryDirectory
import unittest

from archive import bookmarks, db, ingest, review

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ModuleNotFoundError as exc:
    if exc.name != "mcp":
        raise
    ClientSession = None


CHAT = "a/chat"
FORK = "alt ?%/é"
LONG = "🙂" * 12001 + " full circle"


def turn(role, text, parent=None):
    # Shared IDs make a global message-id lookup return the wrong evidence.
    return {"parent": parent, "message": {
        "author": {"role": role}, "id": "shared-id", "create_time": 172800,
        "content": {"content_type": "text", "parts": [text]},
        "metadata": {"model_slug": "test-model"} if role == "assistant" else {},
    }}


class LocalReview(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "private.sqlite3"
        self.file = Path(work.name) / "conversations.json"
        rows = [{"id": CHAT, "title": "A day outside", "current_node": "main", "mapping": {
            "hidden": turn("system", "invisible"),
            "root": turn("user", "Take a walk", "hidden"),
            "main": turn("assistant", LONG, "root"),
            FORK: turn("assistant", "Walk beneath the pines", "root"),
        }}, {"id": "b", "title": "An interior selection", "current_node": "1", "mapping": {
            "1": turn("user", "Another day"), "2": turn("assistant", "New reply", "1"),
        }}, {"id": "c", "title": "Only hidden", "current_node": "hidden",
             "mapping": {"hidden": turn("system", "invisible")}}]
        self.file.write_text(json.dumps(rows), encoding="utf-8")
        with closing(db.connect(self.path)) as conn:
            self.snapshot = ingest.import_archive(conn, str(self.file))["id"]
            bookmarks.save(conn, self.snapshot, CHAT, FORK, "Read the alternative")

    def test_progress_survives_reimport_and_restart(self):
        with closing(db.connect(self.path)) as conn:
            page = review.pending(conn, self.snapshot, 1, False)
            self.assertEqual(page["leaf"], "main")
            self.assertEqual(page["thread"]["items"][0]["id"], "root")
            self.assertEqual(page, review.pending(conn, self.snapshot, 1, False))
            review.acknowledge(conn, self.snapshot, page["token"], "")
            with self.assertRaisesRegex(ValueError, "Stale"):
                review.acknowledge(conn, self.snapshot, page["token"], "")
            ingest.import_archive(conn, str(self.file))
        with closing(db.connect(self.path)) as conn:
            seen = []
            for _ in range(9):
                page = review.pending(conn, self.snapshot, 6, False)
                if page["status"] == "complete":
                    break
                seen.append((page["leaf"], [i["id"] for i in page["thread"]["items"]]))
                review.acknowledge(conn, self.snapshot, page["token"], "")
            self.assertEqual(page["status"], "complete")
            self.assertEqual(page["completed_branches"], 5)
            self.assertEqual(seen, [("main", ["main"]), (FORK, [FORK]), ("1", ["1"]),
                                    ("2", ["2"]), ("hidden", [])])
            with self.assertRaises(LookupError):
                review.pending(conn, "missing", 6, False)

    def test_forks_cover_every_visible_node_once(self):
        rng = random.Random(4626)
        rows, expected, actual = [], [], []
        for chat in ("a", "b", "c", "d"):
            nodes = {}
            for index in range(24):
                role = rng.choice(["user", "assistant", "system"])
                parent = str(rng.randrange(index)) if index else None
                nodes[str(index)] = turn(role, "remark", parent)
                if role != "system":
                    expected.append((chat, str(index)))
            rows.append(dict(id=chat, current_node=rng.choice(list(nodes)), mapping=nodes))
        self.file.write_text(json.dumps(rows), encoding="utf-8")
        with closing(db.connect(self.path)) as conn:
            snapshot = ingest.import_archive(conn, str(self.file))["id"]
            for _ in range(200):
                batch = review.pending(conn, snapshot, rng.randrange(1, 9), False)
                if batch["status"] == "complete":
                    break
                actual.extend((batch["chat"], item["id"]) for item in batch["thread"]["items"])
                review.acknowledge(conn, snapshot, batch["token"], "")
            self.assertEqual(batch["status"], "complete")
            self.assertCountEqual(expected, actual)
            self.assertEqual(review.pending(conn, self.snapshot, 1, False)["completed_branches"], 0)

    @unittest.skipIf(ClientSession is None, "Install requirements-mcp.txt to test the stdio server")
    def test_stdio(self):
        asyncio.run(asyncio.wait_for(self._exercise(), timeout=30))

    async def _exercise(self):
        config = StdioServerParameters(
            command=sys.executable, args=["-m", "archive.mcp_server"],
            env={"NOVA_ARCHIVE_DB": str(self.path)},
            cwd=str(Path(__file__).resolve().parents[1]),
        )
        async with stdio_client(config) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            self.assertEqual([t.name for t in tools if not t.annotations.readOnlyHint],
                             ["archive_checkpoint"])

            async def call(name, error=False, **args):
                result = await client.call_tool(name, args)
                self.assertEqual(result.isError, error, result.content)
                return result.structuredContent

            scope = {"snapshot": self.snapshot}
            ref = {**scope, "chat": CHAT, "node": FORK}
            listing = await call("archive_snapshots")
            self.assertNotIn("path", listing["items"][0])
            self.assertEqual(listing["items"][0]["id"], self.snapshot)
            self.assertEqual((await call("list_bookmarks"))["items"][0]["node"], FORK)
            query = {**scope, "query": '"beneath the pines"', "role": "assistant"}
            self.assertEqual((await call("archive_search", **query))["total"], 0)
            hits = await call("archive_search", **query, all_branches=True)
            self.assertEqual(hits["items"][0]["id"], FORK)
            self.assertEqual((await call("archive_search", **scope, scope="chats"))["total"], 3)
            await call("archive_search", **scope, limit=26, error=True)
            thread = await call("archive_thread", **ref)
            self.assertEqual([n["id"] for n in thread["items"]], ["root", FORK])
            evidence = await call("archive_cite", **ref)
            self.assertIn("message shared-id", evidence["source"])
            self.assertEqual(evidence, await call("archive_resolve", uri=evidence["uri"]))
            await call("archive_resolve", uri=evidence["uri"] + "#wrong", error=True)
            await call("archive_cite", **scope, chat=CHAT, node="hidden", error=True)
            big = await call("archive_cite", **scope, chat=CHAT, node="main")
            tail = await call("archive_resolve", uri=big["uri"], start=big["message"]["next_start"])
            self.assertEqual(big["message"]["body"] + tail["message"]["body"], LONG)
            self.assertIsNone(tail["message"]["next_start"])

            args = {**ref, "key": "pine-walk", "kind": "moment", "title": "Pines",
                    "body": "The assistant suggested a walk.", "basis": "stated",
                    "evidence": "beneath the pines", "link_to": "walks", "relation": "inspired",
                    "link_basis": "inferred", "aliases": ["trees"]}
            draft = await call("archive_propose", **args)
            self.assertEqual(draft["remember"]["source"], evidence["source"])
            self.assertEqual(draft["connect"]["source"], evidence["source"])
            self.assertNotIn("occurred_on", draft["remember"])
            self.assertEqual(draft["connect"]["from"], "pine-walk")
            self.assertEqual(draft["status"], "draft")
            for invalid in ({"node": "main"}, {"key": "Pines"}, {"title": "🙂"*71},
                            {"kind": "two words"}, {"occurred_on": "2023-02-29"},
                            {"link_to": "pine-walk"}, {"relation": None}, {"body": " "}):
                await call("archive_propose", error=True, **{**args, **invalid})

            page = await call("archive_review", **scope, limit=1)
            token = page["token"]
            await call("archive_checkpoint", **scope, token=token, outcome="defer", error=True)
            await call("archive_checkpoint", **scope, token=token, outcome="defer", gap="check later")
            following = await call("archive_review", **scope)
            self.assertEqual(following["leaf"], FORK)
            self.assertEqual(following["deferred_branches"], 1)
            gap = await call("archive_review", **scope, gaps_only=True, limit=1)
            self.assertEqual(gap["gap"], "check later")
            self.assertEqual(gap["thread"]["offset"], 0)
            await call("archive_checkpoint", **scope, token=gap["token"], outcome="reviewed")
            await call("archive_checkpoint", **scope, token=gap["token"], outcome="reviewed", error=True)
            self.assertEqual((await call("archive_review", **scope))["thread"]["offset"], 1)
