import asyncio
import json
import os
from pathlib import Path
import unittest
from urllib.parse import urlparse

from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "web"
SNAPSHOTS = Path(__file__).resolve().parent / "snapshots"
AXE = ROOT / "node_modules" / "axe-core" / "axe.min.js"
BASE = "https://swiper.test"


class VisualA11y(unittest.IsolatedAsyncioTestCase):
    VIEWPORT = {"width": 1440, "height": 900}
    COLOR_SCHEME = "light"
    SUFFIX = ""
    SNAPSHOTS = True

    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch()
        self.context = await self.browser.new_context(
            viewport=self.VIEWPORT,
            color_scheme=self.COLOR_SCHEME,
            reduced_motion="reduce",
        )
        self.page = await self.context.new_page()
        self.page.set_default_timeout(5000)
        await self.context.add_init_script("""
          localStorage.clear();
          window.fixtureUser = 'fixture';
          window.addEventListener('message', event => {
            if (event.data?.type === 'SWIPERBOXD_GET_AUTH') window.postMessage({
              type: 'SWIPERBOXD_AUTH_RESULT', ok: false, requestId: event.data.requestId
            }, location.origin);
          });
          const style = document.createElement('style');
          style.textContent = '*,*::before,*::after{animation:none!important;transition:none!important;caret-color:transparent!important}';
          document.addEventListener('DOMContentLoaded', () => document.head.append(style));
        """)
        await self.context.route("**/*", self.route)

    async def asyncTearDown(self):
        await self.context.close()
        await self.browser.close()
        await self.pw.stop()

    async def route(self, route):
        request = route.request
        path = urlparse(request.url).path
        if path == "/" or path.startswith("/web/"):
            file = WEB / ("index.html" if path == "/" else path.removeprefix("/web/"))
            mime = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
            await route.fulfill(path=str(file), content_type=mime.get(file.suffix, "application/octet-stream"))
            return
        if path == "/auth/public-session":
            await route.fulfill(json={"status": "ok", "username": "fixture", "encrypted_session_cookie": "fixture-token", "mode": "public"})
            return
        if path == "/auth/guest-session":
            await route.fulfill(json={"status": "ok", "username": "fixture", "encrypted_session_cookie": "fixture-token", "mode": "guest"})
            return
        if path == "/auth/merge-guest":
            await route.fulfill(json={"status": "ok", "merged_into": "fixture", "watchlist": 0, "diary": 0, "exclusions": 0})
            return
        if path == "/ingest/public-sync":
            await route.fulfill(json={"status": "ok", "user_id": "fixture", "diary_added": 0, "watchlist_added": 0})
            return
        if path == "/lists/catalog":
            await route.fulfill(json={"status": "ok", "query": "", "page": 1, "results": [
                {"list_id": "list-a", "title": "Alpha list", "description": "Fixture", "owner_name": "Fixture", "film_count": 1, "is_ready": True}
            ]})
            return
        if path == "/users/fixture/sync-status":
            await route.fulfill(json={"has_synced": True, "watchlist_count": 1, "diary_count": 0})
            return
        if path.endswith("/deck"):
            await route.fulfill(json={"status": "ok", "results": [
                {"slug": "film-a", "title": "Film A", "poster_url": "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='2' height='3'%3E%3C/svg%3E", "rating": 4.5}
            ]})
            return
        await route.abort()

    async def assert_snapshot(self, name):
        if not self.SNAPSHOTS:
            return
        name += self.SUFFIX
        SNAPSHOTS.mkdir(parents=True, exist_ok=True)
        target = SNAPSHOTS / f"{name}.png"
        screenshot = await self.page.screenshot(full_page=True, animations="disabled")
        if os.getenv("SWIPER_UPDATE_BASELINES") == "1":
            target.write_bytes(screenshot)
        self.assertTrue(target.exists(), f"missing baseline {target}; run with SWIPER_UPDATE_BASELINES=1")
        self.assertEqual(screenshot, target.read_bytes())

    async def assert_a11y(self, label):
        await self.page.add_script_tag(path=str(AXE))
        violations = await self.page.evaluate("""async () => {
          const result = await axe.run(document, { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa'] } });
          return result.violations.map(v => ({ id: v.id, impact: v.impact, nodes: v.nodes.map(n => ({ target: n.target, summary: n.failureSummary })) }));
        }""")
        serious = [item for item in violations if item["impact"] in ("serious", "critical")]
        self.assertEqual(serious, [], f"{label}{self.SUFFIX}: {json.dumps(violations)}")

    async def test_setup_screen_visual_and_a11y(self):
        await self.page.goto(BASE)
        await expect(self.page.locator("#public-login-form")).to_be_visible()
        await self.assert_a11y("setup")
        await self.assert_snapshot("setup")

    async def test_deck_visual_and_a11y(self):
        await self.page.goto(BASE)
        await self.page.fill("#public-username-input", "fixture")
        await self.page.click("#public-connect-btn")
        await expect(self.page.locator(".movie-card")).to_have_attribute("data-slug", "film-a")
        await self.assert_a11y("deck")
        await self.assert_snapshot("deck")


class VisualA11yMobile(VisualA11y):
    VIEWPORT = {"width": 390, "height": 844}
    SUFFIX = "-mobile"


class VisualA11yDark(VisualA11y):
    """The UI has no dark theme yet; check a11y under dark preference only."""

    COLOR_SCHEME = "dark"
    SUFFIX = "-dark"
    SNAPSHOTS = False


if __name__ == "__main__":
    unittest.main(verbosity=2)
