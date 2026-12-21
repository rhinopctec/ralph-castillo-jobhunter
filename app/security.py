"""Sign-in, sessions, CSRF, throttling and encryption for a single-owner app."""
import base64
import hashlib
import hmac
import secrets
import time
from datetime import timedelta, timezone
from urllib.parse import urlsplit

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, Form, HTTPException, Request
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from . import config
from .db import get_db
from .models import AuditLog, User, UserSession, now_utc

COOKIE = "__Host-jobhunter"
IDLE, ABSOLUTE = timedelta(hours=12), timedelta(days=7)
MAX_FAILURES, WINDOW = 5, timedelta(minutes=15)
MIN_PASSWORD = 12
hasher = PasswordHasher()
_DUMMY = hasher.hash(secrets.token_hex(16))


def _fernet():
    key = hashlib.sha256(b"jobhunter-encryption:" + config.app_secret().encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(value):
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value):
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken as exc:
        raise RuntimeError("A stored secret cannot be read. APP_SECRET has changed since it was saved.") from exc


def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def client_ip(request):
    return (request.client.host if request.client else "")[:64]


def audit(db, action, request=None, detail=""):
    db.add(AuditLog(action=action, ip=client_ip(request) if request else "", detail=detail[:2000]))
    db.commit()


def throttled(db, request):
    recent = db.query(AuditLog).filter(AuditLog.action.in_(("login_failed", "setup_failed", "password_check_failed")), AuditLog.ip == client_ip(request), AuditLog.at > now_utc() - WINDOW).count()
    return recent >= MAX_FAILURES


def password_ok(user, password):
    try:
        return hasher.verify(user.password_hash if user else _DUMMY, password) and user is not None
    except (VerificationError, InvalidHashError):
        return False


def totp_ok(db, user, code, secret=None):
    """Check a code, and burn its time step so that the same code cannot be used twice."""
    totp = pyotp.TOTP(secret or decrypt(user.totp_secret))
    step = int(time.time()) // 30
    for candidate in (step, step - 1, step + 1):
        if hmac.compare_digest(totp.generate_otp(candidate), code.strip().replace(" ", "")):
            used = db.execute(update(User).where(User.id == user.id, User.totp_last_step < candidate).values(totp_last_step=candidate))
            db.commit()
            return used.rowcount == 1
    return False


def start_session(db, user, response):
    token = secrets.token_urlsafe(32)
    db.execute(delete(UserSession).where(UserSession.created_at < now_utc() - ABSOLUTE))
    db.add(UserSession(token_hash=_sha(token), user_id=user.id, csrf=secrets.token_urlsafe(32)))
    db.commit()
    response.set_cookie(COOKIE, token, max_age=int(ABSOLUTE.total_seconds()), secure=True, httponly=True, samesite="lax", path="/")


def end_sessions(db, user_id, keep=None):
    query = delete(UserSession).where(UserSession.user_id == user_id)
    if keep:
        query = query.where(UserSession.token_hash != keep)
    db.execute(query)
    db.commit()


def _aware(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def find_session(request, db):
    token = request.cookies.get(COOKIE)
    session = db.get(UserSession, _sha(token)) if token else None
    if not session:
        return None
    now = now_utc()
    if now - _aware(session.created_at) > ABSOLUTE or now - _aware(session.last_seen) > IDLE:
        db.delete(session)
        db.commit()
        return None
    if now - _aware(session.last_seen) > timedelta(minutes=5):
        session.last_seen = now
        db.commit()
    return session


def signed_in(request: Request, db: Session = Depends(get_db)):
    """Dependency for every page: sends anyone without a session to sign in."""
    session = find_session(request, db)
    if not session:
        raise HTTPException(303, headers={"Location": "/login"})
    request.state.csrf = session.csrf
    request.state.session_hash = session.token_hash
    return session


def same_origin(request: Request):
    """Reject form posts that come from another site."""
    source = request.headers.get("origin") or request.headers.get("referer") or ""
    if urlsplit(source).netloc != request.headers.get("host"):
        raise HTTPException(403, "This form was sent from another site.")


def form_guard(request: Request, csrf: str = Form(""), session: UserSession = Depends(signed_in)):
    """Dependency for every change: signed in, same site, and carrying this session's token."""
    same_origin(request)
    if not hmac.compare_digest(csrf.encode(), session.csrf.encode()):
        raise HTTPException(403, "This page has expired. Go back, reload it and try again.")
    return session
