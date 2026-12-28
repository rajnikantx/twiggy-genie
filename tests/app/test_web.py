"""The Genie web page, its static files, and the live order-status feed."""
from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from tests.conftest import bearer, make_settings
from twiggy.main import create_app
from twiggy.api.web import WEB_DIR


def token_for(client, **profile) -> dict:
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", **profile}
    return bearer(client.post("/api/eval/token", json=body).json()["token"])


def place_order(client, headers) -> dict:
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001"})
    preview = client.post("/api/orders/preview", headers=headers).json()
    placed = client.post("/api/orders", headers=headers,
                         json={"confirmation_id": preview["confirmation_id"]})
    assert placed.status_code == 201, placed.text
    return placed.json()


def events_of(response) -> list[tuple[str, dict]]:
    blocks = [block for block in response.text.strip().split("\n\n") if block.startswith("event: ")]
    return [(block.split("\n")[0][7:], json.loads(block.split("\n")[1][6:])) for block in blocks]


# --- the page -------------------------------------------------------------------

def test_the_home_page_is_served_with_a_strict_content_policy(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    policy = response.headers["content-security-policy"]
    assert "script-src 'self'" in policy and "style-src 'self'" in policy
    assert "unsafe-inline" not in policy and "frame-ancestors 'none'" in policy
    assert response.headers["x-frame-options"] == "DENY"
    assert "Twiggy" in response.text and 'id="composer"' in response.text


def test_the_page_has_no_inline_script_or_style_for_the_policy_to_block():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)        # every script is a file
    assert "<style" not in html and " style=" not in html and "onclick=" not in html
    for script in WEB_DIR.glob("*.js"):
        text = script.read_text(encoding="utf-8")
        assert "innerHTML" not in text and "outerHTML" not in text, script.name
        assert "eval(" not in text and "document.write" not in text, script.name


def test_every_file_the_page_refers_to_is_served(client):
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    referenced = set(re.findall(r'(?:href|src)="(/static/[^"?]+)', html))
    assert referenced == {
        "/static/app.css", "/static/app.js", "/static/favicon.svg",
        "/static/dom.js", "/static/chat_render.js", "/static/panels.js",
        "/static/history.js", "/static/voice.js", "/static/group.js",
        "/static/img/dosa.jpg", "/static/img/paneer.jpg", "/static/img/desserts.jpg",
    }
    referenced |= {"/static/img/biryani.jpg", "/static/img/streetfood.jpg", "/static/img/empty-cart.png"}
    # Styles and script carry the same version number, so a browser never mixes old and new.
    versions = re.findall(r'/static/app\.(?:css|js)\?v=(\d+)"', html)
    assert len(versions) == 2 and len(set(versions)) == 1
    for script in WEB_DIR.glob("*.js"):                           # and what the scripts import
        referenced |= {"/static/" + name for name in
                       re.findall(r'from "\./([\w.-]+)"', script.read_text(encoding="utf-8"))}
    assert {"/static/dom.js", "/static/chat_render.js", "/static/panels.js",
            "/static/history.js", "/static/voice.js", "/static/group.js"} <= referenced
    for path in sorted(referenced):
        response = client.get(path)
        assert response.status_code == 200, path
        expected = {"css": "text/css", "svg": "image/svg+xml", "jpg": "image/jpeg", "png": "image/png"}.get(
            path.rsplit(".", 1)[1], "javascript")
        assert expected in response.headers["content-type"], path
        # Re-checked on every load, so a deploy never leaves old styles beside a new page.
        assert response.headers["cache-control"] == "no-cache", path


def test_the_page_is_laid_out_for_phones_and_touch():
    css = (WEB_DIR / "app.css").read_text(encoding="utf-8")
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'name="viewport" content="width=device-width, initial-scale=1"' in html
    assert "@media (max-width: 900px)" in css and "@media (max-width: 520px)" in css
    # Touch targets: buttons, inputs, the cart stepper and the allergen rows are 44px.
    assert re.search(r"\.btn \{[^}]*min-height: 44px", css)
    assert re.search(r"input:not\(\[type=\"checkbox\"\]\), select, textarea \{[^}]*min-height: 44px", css)
    assert re.search(r"\.stepper button \{[^}]*width: 44px; height: 44px", css)
    assert re.search(r"\.checks label \{[^}]*min-height: 44px", css)
    assert re.search(r"\.chip \{[^}]*min-height: 44px", css)


def test_the_landing_page_leads_to_sign_up_and_explains_the_product():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    script = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    # Three screens; the script shows exactly one of them.
    for screen in ('<main id="landing"', '<main id="auth"', '<main id="app"'):
        assert html.count(screen) == 1, screen
    assert 'for (const name of ["landing", "auth", "app"])' in script
    landing = html.split('<main id="landing"')[1].split("</main>")[0]
    assert landing.count("<h1") == 1
    for anchor in ("how", "safety", "assistants"):                # the top-bar links have targets
        assert f'href="#{anchor}"' in html and f'id="{anchor}"' in landing
    assert 'data-auth="signup"' in landing and 'data-auth="login"' in landing
    assert landing.count("data-idea=") == 3
    for tool in ("search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order",
                 "place_order", "track_order", "cancel_order"):
        assert f"<li>{tool}</li>" in landing
    assert "/api/eval/token" in landing and "no real food is delivered" in landing
    # The sample chat is a picture: hidden from screen readers and holds no real controls.
    demo = landing.split('<div class="demo"')[1].split("</section>")[0]
    assert landing.count('<div class="demo" aria-hidden="true">') == 1 and "<button" not in demo


def test_the_landing_and_sign_in_pages_stay_light_and_the_app_keeps_its_dark_scheme():
    script = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert 'document.documentElement.dataset.theme = inApp ? theme : "light"' in script
    css = (WEB_DIR / "app.css").read_text(encoding="utf-8")
    assert 'body:not([data-view="app"]) .only-app { display: none; }' in css


def test_unknown_paths_and_files_outside_the_web_folder_are_not_served(client):
    for path in ("/static/nope.js", "/static/../twiggy/config.py", "/static/%2e%2e/README.md",
                 "/static/..%2f.env.example", "/nope"):
        assert client.get(path).status_code == 404, path


def test_both_colour_schemes_define_the_same_tokens():
    css = (WEB_DIR / "app.css").read_text(encoding="utf-8")
    light = set(re.findall(r"(--[\w-]+):", css.split("[data-theme=\"dark\"]")[0]))
    dark = set(re.findall(r"(--[\w-]+):", css.split("[data-theme=\"dark\"]")[1].split("}")[0]))
    colours = {name for name in light if not name.startswith(("--radius", "--fast", "--standard"))}
    assert colours and colours <= dark
    used = set(re.findall(r"var\((--[\w-]+)\)", css))
    assert used <= light                                          # no token is used undefined


# --- the live order feed ----------------------------------------------------------

def test_the_order_feed_follows_an_order_to_delivery_and_then_ends(db):
    app = create_app(make_settings(simulator_speed=400.0), db=db)   # the whole lifecycle in 0.3 s
    with TestClient(app) as client:
        headers = token_for(client)
        order = place_order(client, headers)
        response = client.get(f"/api/orders/{order['order_id']}/events", headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = events_of(response)
    statuses = [data["status"] for name, data in events if name == "status"]
    order_of = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert statuses and statuses[-1] == "DELIVERED"
    assert statuses == sorted(set(statuses), key=order_of.index)     # forward only, no repeats
    assert events[-1] == ("end", {})
    assert events[0][1]["order_id"] == order["order_id"] and events[0][1]["total"] == 343


def test_the_feed_of_a_cancelled_order_reports_it_and_ends(client):
    headers = token_for(client)
    order = place_order(client, headers)
    client.post(f"/api/orders/{order['order_id']}/cancel", headers=headers)
    events = events_of(client.get(f"/api/orders/{order['order_id']}/events", headers=headers))
    assert [(name, data.get("status")) for name, data in events] == [
        ("status", "CANCELLED"), ("end", None)]


def test_the_feed_is_only_for_the_orders_owner(client):
    owner, other = token_for(client), token_for(client)
    order = place_order(client, owner)
    path = f"/api/orders/{order['order_id']}/events"
    assert client.get(path).status_code == 401
    refused = client.get(path, headers=other)
    assert refused.status_code == 404 and refused.json()["error"]["code"] == "NOT_FOUND"
    assert client.get("/api/orders/ord_missing/events", headers=owner).status_code == 404


def test_the_plain_order_route_still_answers_next_to_the_feed(client):
    headers = token_for(client)
    order = place_order(client, headers)
    assert client.get(f"/api/orders/{order['order_id']}", headers=headers).json()["status"] == "PLACED"
    assert client.get("/api/orders/latest", headers=headers).json()["order_id"] == order["order_id"]


# --- the page's sign-in path --------------------------------------------------------

def test_the_session_cookie_from_sign_up_drives_the_api_the_page_uses(new_client):
    browser = new_client()
    account = browser.post("/api/auth/signup", headers={"Origin": "http://testserver"}, json={
        "email": "page@example.com", "password": "correct-horse-9", "name": "Asha",
        "diet": "veg", "city": "Pune"})
    assert account.status_code == 201
    me = browser.get("/api/auth/me").json()                        # cookie only, no header
    assert me["user"]["name"] == "Asha" and me["profile"]["diet"] == "veg"
    saved = browser.put("/api/profile", headers={"Origin": "http://testserver"},
                        json={"allergens": ["peanut", "fish"], "budget": 400, "address": "12 MG Road"})
    assert saved.status_code == 200 and saved.json()["allergens"] == ["peanut", "fish"]
    assert browser.get("/api/cart").json()["is_empty"] is True
    assert browser.post("/api/auth/logout", headers={"Origin": "http://testserver"}).json() == {"ok": True}
    assert browser.get("/api/auth/me").status_code == 401


def test_group_shared_link_and_token_streaming_are_wired_in_page_scripts():
    app_js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    group_js = (WEB_DIR / "group.js").read_text(encoding="utf-8")
    assert "checkJoinLink" in app_js and "openGroupModal" in app_js
    assert 'name === "token"' in app_js and "Your usual:" in app_js
    assert "/#join=" in group_js and "Copy link" in group_js and "/api/cart/invite/add" in group_js


def test_after_signin_views_tabs_and_dom_ids_are_wired():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    static_ids = set(re.findall(r'id="([^"]+)"', html))
    js = "\n".join(p.read_text(encoding="utf-8") for p in WEB_DIR.glob("*.js"))
    dynamic_ids = set(re.findall(r'id:\s*"([^"]+)"', js))
    referenced_ids = set(re.findall(r'\$\("#([a-zA-Z0-9_-]+)"\)', js))
    assert not (referenced_ids - static_ids - dynamic_ids), referenced_ids - static_ids - dynamic_ids
    for required in ("chat-view", "profile-view", "orders-view", "explore-view", "side-pane",
                     "cart-count", "cart-clear", "group-modal", "join-modal", "toast",
                     "nav-explore", "nav-orders", "nav-profile",
                     "explore-back", "explore-list", "profile-back", "orders-back", "orders-list",
                     "safeguards-edit", "safeguards-list", "logout",
                     "voice-wave", "voice-timer", "voice-cancel"):
        assert required in static_ids, required


def test_voice_transcribe_endpoint_validates_auth_size_and_returns_text(db):
    app = create_app(make_settings(), db=db)

    async def fake_transcriber(audio: bytes, filename: str, content_type: str) -> str:
        assert filename == "voice.webm" and content_type == "audio/webm" and len(audio) == 200
        return "300 ke andar kuch spicy, bina moongfali"

    with TestClient(app) as client:
        headers = token_for(client)
        assert client.post("/api/voice/transcribe", content=b"x" * 200).status_code == 401
        # Without OPENAI_API_KEY and no custom transcriber -> 503 VOICE_NOT_CONFIGURED
        no_key = client.post("/api/voice/transcribe", headers=headers, content=b"x" * 200)
        assert no_key.status_code == 503 and no_key.json()["error"]["code"] == "VOICE_NOT_CONFIGURED"

        app.state.voice_transcriber = fake_transcriber
        short = client.post("/api/voice/transcribe", headers=headers, content=b"tiny")
        assert short.status_code == 400 and short.json()["error"]["code"] == "AUDIO_TOO_SHORT"

        ok = client.post("/api/voice/transcribe",
                         headers={**headers, "Content-Type": "audio/webm;codecs=opus"},
                         content=b"x" * 200)
        assert ok.status_code == 200
        assert ok.json() == {"text": "300 ke andar kuch spicy, bina moongfali"}


def test_voice_realtime_endpoint_validates_auth_sdp_and_returns_answer(db):
    app = create_app(make_settings(), db=db)

    async def fake_realtime(sdp_offer: str) -> str:
        assert sdp_offer.startswith("v=0")
        return "v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\n"

    with TestClient(app) as client:
        headers = token_for(client)
        assert client.post("/api/voice/realtime", content=b"v=0\r\n").status_code == 401
        no_key = client.post("/api/voice/realtime", headers=headers, content=b"v=0\r\n")
        assert no_key.status_code == 503 and no_key.json()["error"]["code"] == "VOICE_NOT_CONFIGURED"

        app.state.voice_realtime = fake_realtime
        bad = client.post("/api/voice/realtime", headers=headers, content=b"not an sdp")
        assert bad.status_code == 400 and bad.json()["error"]["code"] == "INVALID_SDP"

        ok = client.post("/api/voice/realtime",
                         headers={**headers, "Content-Type": "application/sdp"},
                         content=b"v=0\r\no=- 0 2 IN IP4 127.0.0.1\r\n")
        assert ok.status_code == 200
        assert ok.headers["content-type"].startswith("application/sdp")
        assert ok.text.startswith("v=0")
