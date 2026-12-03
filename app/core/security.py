from datetime import datetime, timedelta, timezone
from jose import JWTError
import jwt
from pwdlib import PasswordHash
import os
import hashlib
import secrets
from dotenv import load_dotenv

load_dotenv()

password_hash = PasswordHash.recommended()


def hash_password(password: str):
    return password_hash.hash(password)


def verify_password(plain_password: str, hashed_password: str):

    return password_hash.verify(plain_password, hashed_password)


def create_access_token(user_id: int, owner_id: int | None, role: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))
    )
    payload = {
        "sub": str(user_id),
        "owner_id": owner_id,
        "role": role,
        "type": "access",
        "exp": expire,
    }
    return jwt.encode(
        payload,
        os.environ["JWT_SECRET_KEY"],
        algorithm=os.getenv("JWT_ALGORITHM", "HS256"),
    )


def decode_access_token(token: str) -> dict | None:
    try:
        payload = jwt.decode(
            token, os.getenv("JWT_SECRET_KEY"), algorithms=[os.getenv("JWT_ALGORITHM")]
        )
    except jwt.PyJWTError:
        return None
    return payload if payload.get("type") == "access" else None


def generate_refresh_token() -> tuple[str, str, datetime]:
    """Returns (raw_token, sha256_hash, expires_at). Only the hash is stored."""
    raw = secrets.token_urlsafe(48)
    expires = datetime.now(timezone.utc) + timedelta(
        days=int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "7"))
    )
    return raw, hash_refresh_token(raw), expires


def hash_refresh_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()
