"""模拟保留旧资源缓存后升级页面，核对浏览器收到的资源地址和响应头。"""

from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi import FastAPI
import httpx

from app.api.assets import WorkbenchFiles


class AssetLinks(HTMLParser):
    def __init__(self, document):
        super().__init__()
        self.links = {}
        self.feed(document)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"script", "link"}:
            self.links[tag] = attrs.get("src") or attrs["href"]


class AssetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        (self.directory / "assets").mkdir()
        (self.directory / "index.html").write_text(
            '<link rel="stylesheet" href="/assets/index-abc.css">'
            '<script type="module" src="/assets/index-abc.js"></script>', encoding="utf-8")
        (self.directory / "assets" / "index-abc.js").write_text('document.body.textContent = "第一版"', encoding="utf-8")
        (self.directory / "assets" / "index-abc.css").write_text("body { color: black }", encoding="utf-8")
        app = FastAPI()
        app.mount("/", WorkbenchFiles(directory=self.directory, html=True))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")
        self.addAsyncCleanup(self.client.aclose)

    async def test_page_upgrade_changes_script_address_without_clearing_browser_cache(self):
        before = AssetLinks((await self.client.get("/")).text).links
        (self.directory / "assets" / "index-abc.js").write_text(
            'document.body.textContent = "第二版"', encoding="utf-8")
        after = AssetLinks((await self.client.get("/")).text).links
        self.assertNotEqual(before["script"], after["script"])
        self.assertEqual(before["link"], after["link"])
        self.assertEqual((await self.client.get(after["script"])).text, 'document.body.textContent = "第二版"')
        (self.directory / "assets" / "index-abc.css").write_text("body { color: blue }", encoding="utf-8")
        final = AssetLinks((await self.client.get("/")).text).links
        self.assertEqual(final["script"], after["script"])
        self.assertNotEqual(final["link"], after["link"])
        self.assertEqual((await self.client.get(final["link"])).text, "body { color: blue }")

    async def test_entry_points_and_cached_responses_require_revalidation(self):
        root = await self.client.get("/")
        direct = await self.client.get("/index.html")
        self.assertEqual((root.status_code, direct.status_code), (200, 200))
        self.assertEqual(root.text, direct.text)
        for url in ("/", "/index.html", *AssetLinks(root.text).links.values()):
            response = await self.client.get(url)
            self.assertEqual(response.headers["cache-control"], "no-cache")
            if etag := response.headers.get("etag"):
                cached = await self.client.get(url, headers={"If-None-Match": etag})
                self.assertEqual(cached.status_code, 304)
                self.assertEqual(cached.headers["cache-control"], "no-cache")
        self.assertEqual((await self.client.post("/")).status_code, 405)

    async def test_missing_build_returns_actionable_message(self):
        empty = Path(self.enterContext(TemporaryDirectory()))
        app = FastAPI()
        app.mount("/", WorkbenchFiles(directory=empty, html=True))
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")
        self.addAsyncCleanup(client.aclose)
        response = await client.get("/")
        self.assertEqual(response.status_code, 503)
        self.assertIn("npm run build", response.text)
