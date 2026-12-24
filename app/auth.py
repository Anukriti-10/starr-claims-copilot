"""Officer login: PBKDF2 password hashes, HMAC-signed session cookie (no extra libraries)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.models import User

COOKIE = "starr_session"
TTL_S = 12 * 3600


def hash_password(pw: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000)
    return base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def check_password(pw: str, stored: str) -> bool:
    salt_b64, _ = stored.split("$", 1)
    return hmac.compare_digest(hash_password(pw, base64.b64decode(salt_b64)), stored)


def make_token(username: str) -> str:
    exp = str(int(time.time()) + TTL_S)
    sig = hmac.new(settings.secret_key.encode(), f"{username}|{exp}".encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{username}|{exp}|{sig}".encode()).decode()


def read_token(token: str) -> str | None:
    try:
        username, exp, sig = base64.urlsafe_b64decode(token.encode()).decode().split("|")
    except Exception:
        return None
    good = hmac.new(settings.secret_key.encode(), f"{username}|{exp}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, sig) or int(exp) < time.time():
        return None
    return username


def db() -> Session:
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def current_user(request: Request, s: Session = Depends(db)) -> User:
    token = request.cookies.get(COOKIE) or request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    username = read_token(token) if token else None
    user = s.get(User, username) if username else None
    if user is None:
        raise HTTPException(401, "login required")
    return user


def seed_users(s: Session) -> None:
    for username, name, role, pw in (("officer", "Priya Sharma (Claims Officer)", "officer", settings.officer_password),
                                      ("supervisor", "Rahul Verma (Claims Supervisor)", "supervisor", settings.supervisor_password)):
        u = s.get(User, username)
        if u is None:
            s.add(User(username=username, name=name, role=role, password_hash=hash_password(pw)))
        elif not check_password(pw, u.password_hash):
            u.password_hash = hash_password(pw)
    s.commit()
