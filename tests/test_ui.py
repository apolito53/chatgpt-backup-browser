"""Optional end-to-end checks with a real browser, a temporary index, and no private inputs."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

from archive.server import Server
from archive import ingest, db
from contextlib import closing

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright and os.getenv("ARCHIVE_CHROMIUM"), "Set ARCHIVE_CHROMIUM and install Playwright")
class Browser(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.server = server = Server(0, self.path / "test.db")
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.url = server.origin + "/"
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(executable_path=os.environ["ARCHIVE_CHROMIUM"])
        self.addCleanup(browser.close)
        self.page = page = browser.new_page(viewport={"width": 1280, "height": 820})
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(self.assertEqual, errors, [])
        page.goto(self.url)
        page.wait_for_selector("#start")

    def test_trace_and_filter(self):
        p = self.page
        p.click("#example")
        p.wait_for_selector("#branch")
        p.select_option("#branch", "1")
        p.wait_for_selector("article:has-text('Above the tree line')")
        p.click("article:last-child [data-do=save]")
        p.fill("#detail textarea", "High ground")
        p.click("#save")
        p.wait_for_selector(".note:has-text('High ground')")
        p.click("article:last-child [data-do=cite]")
        source = p.inner_text("#detail .source")
        with p.expect_download() as exported:
            p.click("#packet")
        packet = json.loads(exported.value.path().read_text(encoding="utf-8"))
        self.assertEqual(packet["focus"]["source"], source)
        self.assertEqual(packet["focus"]["node"], "alt")
        self.assertEqual(packet["after"], [])
        p.keyboard.press("Escape")
        p.click("[data-tab=saved]")
        p.click(".row:has-text('High ground')")
        p.wait_for_selector(".target:has-text('Above the tree line')")
        p.click("[data-tab=memory]")
        p.fill("#resolve input", source)
        p.click("#resolve button")
        p.wait_for_selector(".target:has-text('Above the tree line')")
        link = p.url
        p.fill("#query", "greenhouse")
        p.wait_for_selector("#list .row:only-child:has-text('greenhouse')")
        self.assertEqual(p.url, link)
        p.reload()
        p.wait_for_selector(".target:has-text('Above the tree line')")
        p.fill("#query", "retractable")
        p.wait_for_selector("#list .empty")
        p.click("#filter")
        p.check("[name=all_branches]")
        p.click("#choices .primary")
        p.wait_for_selector("#list .row:only-child")
        p.select_option("#scope", "messages")
        p.wait_for_selector("#list .row:has-text('Alternate')")
        p.click("#list .row")
        p.wait_for_selector(".target:has-text('Above the tree line')")
        p.click("[data-tab=media]")
        p.click(".grid .asset img")
        p.wait_for_selector(".preview img")
        p.click("footer button:has-text('Go to message')")
        p.wait_for_selector("article.target img[alt='file-horizon.webp']")

    def test_import_and_restore_mobile(self):
        p = self.page
        p.set_viewport_size({"width": 390, "height": 844})
        data = [{"id": "one", "title": "Lunar oak", "current_node": "0",
                 "mapping": {"0": {"parent": None, "message": {"author": {"role": "user"},
                              "content": {"parts": ["An oak tree"]}}}}}]
        file = self.path / "conversations.json"
        file.write_text(json.dumps(data))
        p.click("#start [data-import]")
        p.fill("#load [name=source]", str(file))
        p.click("#load .primary")
        p.wait_for_selector("#list .row:has-text('Lunar oak')")
        p.click("#list .row")
        p.wait_for_selector(".prose:has-text('An oak tree')")
        link = p.url
        p.click("#back")
        p.wait_for_selector("#list .row")
        p.go_back()
        p.wait_for_selector(".prose:has-text('An oak tree')")
        self.assertEqual(link, p.url)
        p.goto(self.url + "#s=missing&chat=one")
        p.wait_for_selector("#restart")
        self.assertFalse(p.is_visible("#turns"))


    def test_switch_and_background_import_preserve_identity(self):
        def source(title):
            fixture = self.path / (title + ".json")
            fixture.write_text(json.dumps([{"id": "same-chat", "title": title, "current_node": "root",
                "mapping": {"root": {"parent": None, "message": {"author": {"role": "user"},
                "content": {"parts": [title]}}}}}]))
            return fixture

        p = self.page
        with closing(db.connect(self.server.database)) as conn:
            a = ingest.import_archive(conn, source("Early"))["id"]
            b = ingest.import_archive(conn, source("Late"))["id"]
            p.goto(self.url + "#s=" + a)
            p.wait_for_selector(".row:has-text('Early')")
            pauses = []
            p.route("**/api/browse", lambda req: pauses.append(req))
            with p.expect_request("**/api/browse"):
                p.select_option("#snap", b)
            p.wait_for_selector("#snapName:has-text('Late')")
            self.assertFalse(p.is_visible(".row:has-text('Early')"))
            p.wait_for_timeout(50)
            pauses.pop().continue_()
            p.unroute("**/api/browse")
            p.wait_for_selector(".row:has-text('Late')")
            p.wait_for_selector(".prose:has-text('Late')")
            conn.execute("BEGIN IMMEDIATE")
            p.click("header [data-import]")
            p.fill("#load [name=source]", str(source("Newest")))
            p.click("#load .primary")
            p.wait_for_selector("#progress")
            p.keyboard.press("Escape")
            p.click(".row:has-text('Late')")
            p.wait_for_selector(".prose:has-text('Late')")
            selected = p.url
            conn.rollback()
            p.wait_for_selector("#toast:has-text('Import complete')")
            self.assertEqual(p.url, selected)
            self.assertEqual(p.inner_text(".prose"), "Late")
            self.assertEqual(p.locator("#snap option").count(), 3)
