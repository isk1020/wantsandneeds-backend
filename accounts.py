from datetime import timedelta
from hashlib import sha256
import re
from secrets import token_urlsafe
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import HTTPException

PASSWORDS = PasswordHasher()
DUMMY_HASH = PASSWORDS.hash(token_urlsafe(32))


def credentials(payload, *, register=False):
    email = payload.get("email")
    password = payload.get("password")
    if not isinstance(email, str) or not isinstance(password, str):
        raise ValueError("メールアドレスとパスワードを入力してください。")
    email = email.strip().lower()
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise ValueError("メールアドレスを確認してください。")
    if not (12 if register else 1) <= len(password) <= 128:
        raise ValueError("パスワードは12〜128文字で登録してください。")
    return email, password


def token_hash(token):
    return sha256(token.encode("utf-8")).hexdigest()


def register(store, payload):
    email, password = credentials(payload, register=True)
    hashed = PASSWORDS.hash(password)
    with store.connect() as db:
        account = db.execute(
            """INSERT INTO accounts (id, email, password_hash) VALUES (%s, %s, %s)
               ON CONFLICT (email) DO NOTHING RETURNING id, email""",
            (uuid4().hex, email, hashed),
        ).fetchone()
    if account is None:
        raise HTTPException(409, "このメールアドレスは登録済みです。")
    return account


def login(store, payload):
    email, password = credentials(payload)
    with store.connect() as db:
        account = db.execute(
            "SELECT id, email, password_hash FROM accounts WHERE email = %s", (email,),
        ).fetchone()
    try:
        PASSWORDS.verify(account["password_hash"] if account else DUMMY_HASH, password)
    except VerifyMismatchError:
        raise HTTPException(401, "メールアドレスまたはパスワードが違います。") from None
    if not account:
        raise HTTPException(401, "メールアドレスまたはパスワードが違います。")
    token = token_urlsafe(32)
    with store.connect() as db:
        db.execute("DELETE FROM sessions WHERE account_id = %s AND expires_at <= CURRENT_TIMESTAMP", (account["id"],))
        db.execute(
            """INSERT INTO sessions (token_hash, account_id, expires_at)
               VALUES (%s, %s, CURRENT_TIMESTAMP + %s)""",
            (token_hash(token), account["id"], timedelta(hours=12)),
        )
    return {"token": token, "account": {"id": account["id"], "email": account["email"]}}


def session_account(store, token):
    if not token or len(token) > 128:
        raise HTTPException(401, "ログインしてください。")
    with store.connect() as db:
        account = db.execute(
            """SELECT accounts.id, accounts.email FROM sessions
               JOIN accounts ON accounts.id = sessions.account_id
               WHERE sessions.token_hash = %s AND sessions.expires_at > CURRENT_TIMESTAMP""",
            (token_hash(token),),
        ).fetchone()
    if account is None:
        raise HTTPException(401, "ログインしてください。")
    return account


def logout(store, token):
    if token and len(token) <= 128:
        with store.connect() as db:
            db.execute("DELETE FROM sessions WHERE token_hash = %s", (token_hash(token),))
