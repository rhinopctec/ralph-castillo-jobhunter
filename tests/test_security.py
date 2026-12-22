import re
from datetime import timedelta

import pyotp
import pytest
from conftest import PASSWORD, Browser

from app import browser, security
from app.main import app
from app.models import EmployerAuthorization, User, UserSession, now_utc

PUBLIC = {"/healthz", "/setup", "/login", "/static"}


def login(client, **data):
    return client.post("/login", data={"username": "ralph", "password": PASSWORD, **data})


def test_every_other_route_needs_sign_in(web):
    stranger = Browser(follow_redirects=False)
    checked = 0
    for route in app.routes:
        if getattr(route, "path", None) in PUBLIC or not hasattr(route, "path"):  # the extension's own group is checked below
            continue
        for method in route.methods - {"HEAD"}:
            url = re.sub(r"\{which\}|\{track\}", "senior", re.sub(r"\{\w+_id\}", "1", route.path))
            r = stranger.request(method, url)
            assert (r.status_code, r.headers.get("location")) == (303, "/login"), (method, url)
            checked += 1
    assert checked > 25


def test_every_extension_route_needs_its_key(web):
    checked = 0
    for route in browser.router.routes:
        url = route.path.replace("{app_id}", "1").replace("{which}", "resume").replace("{action}", "applied")
        for method in route.methods - {"HEAD"}:
            assert web.request(method, url).status_code == 401, (method, url)
            checked += 1
    assert checked == 4


def test_every_change_needs_the_form_token_and_same_site(web):
    checked = 0
    for route in app.routes:
        if "POST" not in getattr(route, "methods", ()) or route.path in PUBLIC:
            continue
        url = re.sub(r"\{\w+_id\}", "1", route.path)
        assert web.post(url, data={"csrf": "wrong"}).status_code == 403, url
        assert web.post(url, headers={"origin": "https://evil.example"}).status_code == 403, url
        checked += 1
    assert checked > 12


def test_setup_works_once_and_needs_the_code(anon, db):
    good = {"code": "setup-code-1", "username": "ralph", "password": PASSWORD, "again": PASSWORD}
    assert anon.post("/setup", data={**good, "code": "nope"}).status_code == 400
    assert anon.post("/setup", data={**good, "password": "short", "again": "short"}).status_code == 400
    assert anon.post("/setup", data=good, headers={"origin": "https://evil.example"}).status_code == 403
    assert db.query(User).count() == 0
    assert anon.post("/setup", data=good).status_code == 200
    assert "Sign in" in Browser().post("/setup", data={**good, "username": "other"}).text
    assert db.query(User).count() == 1


def test_sign_in_is_throttled(web):
    other = Browser()
    for _ in range(security.MAX_FAILURES):
        assert other.post("/login", data={"username": "ralph", "password": "wrong"}).status_code == 401
    assert login(other).status_code == 429


def test_cookie_headers_and_unknown_host(web):
    r = Browser(follow_redirects=False).post("/login", data={"username": "ralph", "password": PASSWORD})
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("__Host-") and all(x in cookie for x in ("HttpOnly", "Secure", "SameSite=lax"))
    page = web.get("/")
    assert "default-src 'none'" in page.headers["content-security-policy"] and page.headers["cache-control"] == "no-store"
    assert "style=" not in page.text and "<script" not in page.text
    assert web.get("/", headers={"host": "evil.example"}).status_code == 400


def test_sessions_expire_and_sign_out_works(web, db):
    session = db.query(UserSession).one()
    session.last_seen = now_utc() - security.IDLE - timedelta(minutes=1)
    db.commit()
    assert "Sign in" in web.get("/").text
    login(web)
    token = web.cookies[security.COOKIE]
    web.submit("/logout")
    assert "Sign in" in Browser(cookies={security.COOKIE: token}).get("/").text


def test_two_step_sign_in(web, db):
    secret = re.search(r"type this key: <code>(\w+)", web.get("/settings").text).group(1)
    assert "not accepted" in web.submit("/settings/mfa", action="enable", code="000000", password=PASSWORD).text
    code = pyotp.TOTP(secret).now()
    assert "Two-step sign-in is on" in web.submit("/settings/mfa", action="enable", code=code, password=PASSWORD).text
    assert secret not in web.get("/settings").text and secret not in db.get(User, 1).totp_secret
    assert login(Browser()).status_code == 401
    assert login(Browser(), code=code).status_code == 401, "a used code must not work again"
    db.get(User, 1).totp_last_step = 0
    db.commit()
    assert login(Browser(), code=pyotp.TOTP(secret).now()).status_code == 200


def test_changing_the_password_signs_out_other_devices(web):
    other = Browser()
    login(other)
    assert "Password changed" in web.submit("/settings/password", current=PASSWORD, new="another long password", again="another long password").text
    assert "Sign in" in other.get("/").text
    assert "Settings" in web.get("/settings").text


def test_employer_keys_are_encrypted_and_never_shown(web, db):
    data = dict(provider="lever", board="acme", api_key="sekret-key-123", permission_note="Jo at Acme, by email, Dec 2026")
    assert "Fill in every field" in web.submit("/authorizations", **data).text, "needs the permission box"
    r = web.submit("/authorizations", confirm="true", **data)
    assert "Jo at Acme" in r.text and "sekret" not in r.text
    row = db.query(EmployerAuthorization).one()
    assert "sekret" not in row.api_key and security.decrypt(row.api_key) == "sekret-key-123"


def test_the_app_refuses_a_weak_secret(monkeypatch):
    monkeypatch.setenv("APP_SECRET", "short")
    with pytest.raises(RuntimeError):
        security.encrypt("x")
