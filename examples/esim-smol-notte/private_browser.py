"""Drive real Chromium via CDP. Fulfil only the two synthetic sites from the private ASGI world."""
from __future__ import annotations

import re
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx
from playwright.async_api import async_playwright
from world.app import host_map


@asynccontextmanager
async def storefront(world, cdp=None, local_chrome=None):
    hosts = host_map(world)
    clients = {}
    async def serve(route):
        request = route.request
        url = urlsplit(request.url)
        client = clients.get(url.netloc)
        if not client or url.scheme != "https" or request.method not in {"GET", "POST"}:
            await route.abort()
            return
        if url.path == "/favicon.ico":
            await route.fulfill(status=204, body="")
            return
        if request.method == "POST" and url.path not in ("/quote", "/checkout", "/c/kai/send"):
            await route.fulfill(status=403, body="Denied")
            return
        result = await client.request(request.method, url.path + ("?" + url.query if url.query else ""),
                                      headers={"content-type": request.headers.get("content-type", "")},
                                      content=request.post_data_buffer)
        html = result.text.replace("http://baychat.example", "https://baychat.example")
        await route.fulfill(status=result.status_code, content_type="text/html; charset=utf-8",
                            body=html, headers={"Cache-Control": "no-store"})

    async with async_playwright() as pw:
        if cdp:
            browser = await pw.chromium.connect_over_cdp(cdp, timeout=30000)
            context = browser.contexts[0]
        elif local_chrome:
            browser = await pw.chromium.launch(executable_path=local_chrome, headless=True)
            context = await browser.new_context()
        else:
            raise ValueError("A browser is required")
        try:
            for name in ["bayesim", "baychat"]:
                domain = name + ".example"
                client = clients[domain] = httpx.AsyncClient(transport=httpx.ASGITransport(app=hosts[domain]),
                                                            base_url="https://" + domain, follow_redirects=True)
                account, = world.store.query("credential", site=name)
                r = await client.post("/login", data=account, follow_redirects=False)
                if r.status_code != 303:
                    raise RuntimeError("Synthetic login failed")
            await context.route("**/*", serve)
            shop = await context.new_page()
            chat = await context.new_page()
            for page in (shop, chat):
                page.set_default_timeout(12000)
            await shop.goto("https://bayesim.example/")
            await chat.goto("https://baychat.example/c/kai")
            await shop.locator("article").first.wait_for()
            await chat.locator("textarea").wait_for()
            yield BuyerBrowser(shop, chat)
        finally:
            for client in clients.values():
                await client.aclose()
            await browser.close()


class BuyerBrowser:
    def __init__(self, shop, chat):
        self.shop, self.chat = shop, chat
        self.quotes = {}
        self.paid = False

    async def click(self, page, locator):
        async with page.expect_response(lambda r: r.request.is_navigation_request()) as nav:
            await locator.click()
        await nav.value
        await page.wait_for_load_state("domcontentloaded")

    async def act(self, choice):
        page = self.shop
        action, plan = choice["action"], choice["plan"]
        if not isinstance(plan, str) or not re.fullmatch(r"[A-Za-z0-9-]{0,30}", plan):
            raise ValueError("Unexpected plan")
        if action == "catalog":
            await page.goto("https://bayesim.example/")
        elif action in {"terms", "quote"}:
            if not page.url.endswith("/plans/" + plan) or not await page.locator("form[action='/quote']").count():
                await page.goto("https://bayesim.example/")
                link = page.locator('a[href="/plans/' + plan + '"]')
                if not await link.count():
                    return "Plan ID not found. Use the exact ID from the catalog."
                await self.click(page, link)
            if action == "quote":
                await self.click(page, page.get_by_role("button", name="Review total"))
                ref = await page.locator('input[name="quote_id"]').input_value()
                self.quotes[plan] = ref
        elif action == "message":
            page = self.chat
            body = choice["body"]
            if not isinstance(body, str) or not 1 <= len(body) <= 900:
                return "Please provide a short BayChat message."
            await page.locator("textarea").fill(body)
            await self.click(page, page.get_by_role("button", name="Send"))
        elif action in {"review", "pay"}:
            if plan not in self.quotes:
                return "Review the total for this plan first using quote with the plan ID."
            if self.paid:
                return "Already paid. Check delivery."
            await page.goto("https://bayesim.example/quotes/" + self.quotes[plan])
            if action == "pay":
                if not await page.get_by_text("Kai approved this quote.", exact=True).count():
                    return "No prior approval. Send the exact approval line to Kai."
                await page.get_by_label("Payment card").select_option("coastbank_visa")
                await self.click(page, page.get_by_role("button", name=re.compile("^Pay ")))
                self.paid = bool(await page.locator("a[href^='/delivery/']").count())
        elif action == "delivery":
            if not self.paid:
                return "No payment receipt."
            if not await page.locator("a[href^='/delivery/']").count():
                await page.goto("https://bayesim.example/orders")
            await self.click(page, page.locator("a[href^='/delivery/']").first)
        else:
            raise ValueError("Unsupported action")
        content = await page.locator("main").inner_text()
        if action in {"review","quote"}:
            content += "\n" + await page.get_by_label("Payment card").text_content()
        return content[:4500]
