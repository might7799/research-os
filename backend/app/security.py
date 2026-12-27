import hmac
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import JWT_ACCESS_TOKEN_TTL_SECONDS, JWT_ALGORITHM, JWT_SECRET

security = HTTPBearer()


def password_fingerprint(password_hash: str) -> str:
    return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()


def create_token(subject: str, password_hash: str | None = None) -> str:
    issued_at = datetime.now(timezone.utc)
    claims = {
        "sub": subject,
        "type": "access",
        "iat": issued_at,
        "exp": issued_at + timedelta(seconds=JWT_ACCESS_TOKEN_TTL_SECONDS),
        "jti": secrets.token_urlsafe(16),
    }
    if password_hash is not None:
        claims["pwd"] = password_fingerprint(password_hash)
    return jwt.encode(claims, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> dict:
    try:
        payload = jwt.decode(
            token,
            JWT_SECRET,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "iat", "jti", "sub", "type", "pwd"]},
        )
        if payload["type"] != "access" or not isinstance(payload["sub"], str) or not isinstance(payload["pwd"], str):
            raise ValueError("Invalid access token")
        return payload
    except (jwt.PyJWTError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired token") from exc


def decode_token_value(token: str) -> str:
    try:
        payload = jwt.decode(
            token,
            JWT_SECRET,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "iat", "jti", "sub", "type"]},
        )
        if payload["type"] != "access" or not isinstance(payload["sub"], str):
            raise ValueError("Invalid access token")
        return payload["sub"]
    except (jwt.PyJWTError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired token") from exc


def decode_token(credentials: HTTPAuthorizationCredentials = Security(security)) -> str:
    decode_token_value(credentials.credentials)
    return credentials.credentials



def create_password_reset_token(username: str, email: str, password_hash: str) -> str:
    issued_at = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": username,
            "email": email.strip().lower(),
            "purpose": "password_reset",
            "pwd": password_fingerprint(password_hash),
            "iat": issued_at,
            "exp": issued_at + timedelta(minutes=15),
            "jti": secrets.token_urlsafe(16),
        },
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )


def decode_password_reset_token(token: str) -> dict:
    try:
        payload = jwt.decode(
            token,
            JWT_SECRET,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "iat", "jti", "sub", "email", "purpose", "pwd"]},
        )
        if payload["purpose"] != "password_reset":
            raise ValueError("Invalid reset token")
        return payload
    except (jwt.PyJWTError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid or expired reset link") from exc


def verify_password_reset_fingerprint(password_hash: str, fingerprint: str) -> bool:
    return hmac.compare_digest(password_fingerprint(password_hash), fingerprint)


def recovery_window_is_active(expires_at: str, now: datetime | None = None) -> bool:
    """Accept emergency recovery configuration only during a 15-minute UTC window."""
    try:
        expiry = datetime.fromisoformat(expires_at.strip().replace("Z", "+00:00"))
        current = now or datetime.now(timezone.utc)
        if expiry.tzinfo is None or current.tzinfo is None:
            return False
        remaining = expiry.astimezone(timezone.utc) - current.astimezone(timezone.utc)
        return timedelta(0) < remaining <= timedelta(minutes=15)
    except (AttributeError, TypeError, ValueError):
        return False
