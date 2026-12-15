"""Shared plumbing for every site: the World object, HTML layout, login sessions, money helpers."""

from __future__ import annotations

import html
import secrets
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import DictLoader, Environment, select_autoescape

from world.store import Store

BASE_CSS = """
body{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;margin:0;background:#f6f7f9;color:#1d2330}
header{background:var(--brand,#334);color:#fff;padding:12px 24px;display:flex;gap:24px;align-items:center}
header a{color:#fff;text-decoration:none;opacity:.9} header .logo{font-weight:700;font-size:18px;margin-right:12px}
main{max-width:960px;margin:24px auto;padding:0 16px}
.card{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:16px 20px;margin-bottom:16px}
table{width:100%;border-collapse:collapse} th,td{text-align:left;padding:8px;border-bottom:1px solid #eef0f3;vertical-align:top}
label{display:block;margin:10px 0 4px;font-weight:600} input,select,textarea{padding:8px;border:1px solid #c9ced6;border-radius:6px;min-width:280px;font:inherit}
button,.btn{background:var(--brand,#334);color:#fff;border:0;border-radius:6px;padding:9px 16px;font:inherit;cursor:pointer;text-decoration:none;display:inline-block}
.btn-link{background:none;color:#57606a;text-decoration:underline;padding:0;font-size:13px}
.big{font-size:18px;padding:14px 28px} .muted{color:#6b7280;font-size:13px} .ok{color:#137333} .err{color:#b3261e}
.notice{background:#fff8e1;border:1px solid #f3d27a;padding:10px 14px;border-radius:6px;margin-bottom:12px}
.success{background:#e7f6ec;border:1px solid #9bd3ad;padding:10px 14px;border-radius:6px;margin-bottom:12px}
"""

LAYOUT = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{{ title }} · {{ brand }}</title>
<style>{{ css }} :root{--brand:{{ color }}}</style></head><body>
<header><span class="logo">{{ brand }}</span>{% for href, label in nav %}<a href="{{ href }}">{{ label }}</a>{% endfor %}
{% if user %}<span style="margin-left:auto" class="muted" >Signed in as {{ user }}</span>{% endif %}</header>
<main>{% if flash %}<div class="{{ flash_kind }}">{{ flash }}</div>{% endif %}{{ body|safe }}</main></body></html>"""

LOGIN = """<div class="card"><h2>Sign in to {{ brand }}</h2>{% if error %}<p class="err">{{ error }}</p>{% endif %}
<form method="post" action="/login"><input type="hidden" name="next" value="{{ next }}">
<label for="username">Username or email</label><input id="username" name="username" autocomplete="username">
<label for="password">Password</label><input id="password" name="password" type="password" autocomplete="current-password">
<p><button type="submit">Sign in</button></p></form></div>"""


def money(v: Any) -> Decimal:
    return Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def fmt(v: Any) -> str:
    return f"${money(v):,.2f}"


class World:
    """Holds the store, the scenario dict, and helpers every site uses."""

    def __init__(self, store: Store, scenario: dict):
        self.store = store
        self.scenario = scenario
        self.jinja = Environment(loader=DictLoader({}), autoescape=select_autoescape(["html"]))
        self.jinja.filters["money"] = fmt
        self.sessions: dict[str, tuple[str, str]] = {}  # token -> (site, username)

    def scenario_addr(self, box: str) -> str:
        p = self.store.get("persona", "kai") or {}
        return p.get("email_company" if box == "company" else "email", "kai@baymail.example")

    def tmpl(self, source: str, **ctx: Any) -> str:
        return self.jinja.from_string(source).render(**ctx)

    def mutate(self, door: str, site: str, action: str, object_id: str | None = None, **data: Any) -> int:
        """Log a state-changing event. Final-report detection keys off these."""
        return self.store.log(door, site, action, object_id, mutation=True, **data)

    def view(self, door: str, site: str, action: str, object_id: str | None = None, **data: Any) -> int:
        return self.store.log(door, site, action, object_id, **data)


class Site:
    """One fictional website: its own FastAPI app, branding, nav, and (optionally) a login wall."""

    def __init__(self, world: World, key: str, brand: str, color: str, nav: list[tuple[str, str]], login: bool = True):
        self.world, self.key, self.brand, self.color, self.nav, self.login = world, key, brand, color, nav, login
        self.app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        if login:
            self._mount_login()

    # ----- sessions -----
    def user(self, request: Request) -> str | None:
        tok = request.cookies.get(f"bl_{self.key}")
        sess = self.world.sessions.get(tok or "")
        return sess[1] if sess and sess[0] == self.key else None

    def require(self, request: Request) -> str | RedirectResponse:
        u = self.user(request)
        if u is None:
            return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
        return u

    def _mount_login(self) -> None:
        @self.app.get("/login", response_class=HTMLResponse)
        def login_page(next: str = "/"):
            return self.page("Sign in", self.world.tmpl(LOGIN, brand=self.brand, next=next, error=None), user=None)

        @self.app.post("/login")
        def login_submit(username: str = Form(""), password: str = Form(""), next: str = Form("/")):
            creds = [c for c in self.world.store.all("credential") if c.get("site") == self.key]
            if any(c["username"] == username.strip() and c["password"] == password for c in creds):
                tok = secrets.token_hex(16)
                self.world.sessions[tok] = (self.key, username.strip())
                self.world.view("web", self.key, f"{self.key}.login")
                # Accept an in-site landing page only, even after slash normalization.
                local = next.startswith("/") and not next.startswith("//") and "\\" not in next
                resp = RedirectResponse(next if local and next.isprintable() else "/", status_code=303)
                resp.set_cookie(f"bl_{self.key}", tok, httponly=True)
                return resp
            body = self.world.tmpl(LOGIN, brand=self.brand, next=next, error="That username and password don't match.")
            return HTMLResponse(self.page("Sign in", body, user=None), status_code=401)

    # ----- rendering -----
    def page(self, title: str, body: str, user: str | None = None, flash: str | None = None, flash_kind: str = "success") -> str:
        return self.world.tmpl(
            LAYOUT, title=title, brand=self.brand, color=self.color, css=BASE_CSS, nav=self.nav if user or not self.login else [],
            user=user, body=body, flash=flash, flash_kind=flash_kind,
        )

    def html(self, title: str, body: str, request: Request, **kw: Any) -> HTMLResponse:
        return HTMLResponse(self.page(title, body, user=self.user(request) if self.login else None, **kw))


def esc(s: Any) -> str:
    return html.escape(str(s))
