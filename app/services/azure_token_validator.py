import logging

import httpx
from fastapi import HTTPException, status
from jose import JWTError, jwt

from app.core.config import settings

logger = logging.getLogger(__name__)

_JWKS_URL = f"https://login.microsoftonline.com/{settings.AZURE_TENANT_ID}/discovery/v2.0/keys"
_ISSUER = f"https://login.microsoftonline.com/{settings.AZURE_TENANT_ID}/v2.0"
_AUDIENCE = f"api://{settings.AZURE_CLIENT_ID}"


def _fetch_jwks() -> dict:
    response = httpx.get(_JWKS_URL, timeout=10)
    response.raise_for_status()
    return response.json()


def validate_azure_token(token: str) -> dict:
    try:
        jwks = _fetch_jwks()
    except Exception as exc:
        logger.error("Failed to fetch Azure JWKS: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unable to fetch Azure signing keys",
        )

    try:
        payload = jwt.decode(
            token,
            jwks,
            algorithms=["RS256"],
            audience=_AUDIENCE,
            issuer=_ISSUER,
        )
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Azure token validation failed: {exc}",
        )

    oid = payload.get("oid")
    email = payload.get("preferred_username") or payload.get("email") or payload.get("upn")
    if not oid or not email:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Azure token missing required claims (oid, email)",
        )

    return {
        "oid": oid,
        "email": email,
        "name": payload.get("name", ""),
        "roles": payload.get("roles", []),
    }
