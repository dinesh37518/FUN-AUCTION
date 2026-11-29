from dataclasses import dataclass
from functools import lru_cache

from fastapi import Depends, Header, HTTPException, status
import jwt
from jwt import PyJWKClient

from app.config import Settings, get_settings


@dataclass(frozen=True)
class AuthenticatedUser:
    """Verified caller identity extracted from Supabase JWT (or isolated local dev header)."""

    user_id: str
    email: str | None = None
    auth_method: str = "supabase_jwt"
    token_exp: float | None = None
    app_role: str | None = None


@lru_cache(maxsize=4)
def _get_jwks_client(jwks_url: str) -> PyJWKClient:
    return PyJWKClient(jwks_url, timeout=5.0)


def is_production_like(settings: Settings) -> bool:
    return settings.environment.strip().lower() in {"production", "prod", "staging"}


def validate_production_security_settings(settings: Settings) -> None:
    """Fail startup if critical production/staging authentication or CORS settings are unsafe."""
    if not is_production_like(settings):
        return
    if settings.dev_allow_header_auth:
        raise RuntimeError("DEV_ALLOW_HEADER_AUTH cannot be enabled in production/staging environments.")
    if not is_jwt_verifier_configured(settings):
        raise RuntimeError("Supabase JWT authentication verifier must be configured in production/staging.")
    origins = [o.strip() for o in settings.cors_origins if o.strip()]
    if not origins or "*" in origins:
        raise RuntimeError("CORS_ORIGINS must specify explicit non-wildcard origins in production/staging.")


def _resolve_jwks_url(settings: Settings) -> str | None:
    if settings.supabase_jwks_url and settings.supabase_jwks_url.strip():
        return settings.supabase_jwks_url.strip()
    if settings.supabase_url and settings.supabase_url.strip():
        return f"{settings.supabase_url.strip().rstrip('/')}/auth/v1/.well-known/jwks.json"
    return None


def _resolve_issuer(settings: Settings) -> str | None:
    if settings.supabase_jwt_issuer and settings.supabase_jwt_issuer.strip():
        return settings.supabase_jwt_issuer.strip()
    if settings.supabase_url and settings.supabase_url.strip():
        return f"{settings.supabase_url.strip().rstrip('/')}/auth/v1"
    return None


def is_jwt_verifier_configured(settings: Settings) -> bool:
    return bool(
        (settings.supabase_jwt_secret and settings.supabase_jwt_secret.strip())
        or (settings.supabase_jwt_public_key_pem and settings.supabase_jwt_public_key_pem.strip())
        or _resolve_jwks_url(settings)
    )


def verify_supabase_jwt(token: str, settings: Settings) -> AuthenticatedUser:
    """Cryptographically verify a Supabase-issued JWT and validate exp, aud, iss, and sub."""
    if not is_jwt_verifier_configured(settings):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured (fail-closed).",
        )

    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed authentication token.",
        ) from exc

    alg = str(header.get("alg") or "").upper()
    if not alg or alg == "NONE":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unsupported JWT signing algorithm.",
        )

    signing_key: object
    allowed_algs: list[str]
    if alg.startswith("HS"):
        if not settings.supabase_jwt_secret:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Symmetric JWT signing secret is not configured.",
            )
        signing_key = settings.supabase_jwt_secret
        allowed_algs = ["HS256", "HS384", "HS512"]
    elif alg in {"RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "EDDSA"}:
        if settings.supabase_jwt_public_key_pem:
            signing_key = settings.supabase_jwt_public_key_pem
        else:
            jwks_url = _resolve_jwks_url(settings)
            if not jwks_url:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Supabase JWKS URL is not configured (fail-closed).",
                )
            try:
                signing_key = _get_jwks_client(jwks_url).get_signing_key_from_jwt(token).key
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Unable to verify JWT signing key from JWKS.",
                ) from exc
        allowed_algs = [alg]
    else:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Unsupported JWT algorithm '{alg}'.",
        )

    expected_issuer = _resolve_issuer(settings)
    options = {"require": ["exp", "sub"], "verify_aud": bool(settings.supabase_jwt_audience)}
    try:
        claims = jwt.decode(
            token,
            key=signing_key,  # type: ignore[arg-type]
            algorithms=allowed_algs,
            audience=settings.supabase_jwt_audience if settings.supabase_jwt_audience else None,
            issuer=expected_issuer,
            options=options,
        )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token has expired.",
        ) from exc
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
        ) from exc

    subject = str(claims.get("sub") or "").strip()
    if not subject:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token is missing subject claim.",
        )
    email_raw = claims.get("email")
    exp_raw = claims.get("exp")
    token_exp = float(exp_raw) if isinstance(exp_raw, (int, float)) else None
    app_role: str | None = None
    app_meta = claims.get("app_metadata")
    if isinstance(app_meta, dict) and app_meta.get("role"):
        app_role = str(app_meta["role"]).strip().lower()
    elif str(claims.get("role") or "").strip().lower() == "service_role":
        app_role = "service_role"

    return AuthenticatedUser(
        user_id=subject,
        email=str(email_raw) if email_raw else None,
        auth_method="supabase_jwt",
        token_exp=token_exp,
        app_role=app_role,
    )


def _extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header format; expected Bearer token.",
        )
    return parts[1].strip()


def get_current_user(
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_dev_actor_id: str | None = Header(default=None, alias="X-Dev-Actor-Id"),
    settings: Settings = Depends(get_settings),
) -> AuthenticatedUser:
    """Require server-verified Supabase JWT authentication (never falls back outside local dev)."""
    is_dev_env = settings.environment.strip().lower() == "development"
    if not is_dev_env and not is_jwt_verifier_configured(settings):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication verifier is missing in non-development environment.",
        )

    token = _extract_bearer_token(authorization)
    if token is not None:
        return verify_supabase_jwt(token, settings)

    # Strictly isolated opt-in dev fallback: forbidden outside local development.
    if is_dev_env and settings.dev_allow_header_auth and x_dev_actor_id and x_dev_actor_id.strip():
        return AuthenticatedUser(user_id=x_dev_actor_id.strip(), auth_method="dev_header")

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required: provide a valid Bearer token.",
    )


def get_optional_user(
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_dev_actor_id: str | None = Header(default=None, alias="X-Dev-Actor-Id"),
    settings: Settings = Depends(get_settings),
) -> AuthenticatedUser | None:
    """Verify Bearer token when supplied cleanly; return None only when unauthenticated."""
    is_dev_env = settings.environment.strip().lower() == "development"
    if not is_dev_env and not is_jwt_verifier_configured(settings):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication verifier is missing in non-development environment.",
        )

    token = _extract_bearer_token(authorization)
    if token is not None:
        return verify_supabase_jwt(token, settings)

    if is_dev_env and settings.dev_allow_header_auth and x_dev_actor_id and x_dev_actor_id.strip():
        return AuthenticatedUser(user_id=x_dev_actor_id.strip(), auth_method="dev_header")
    return None


def is_rules_admin_or_controller(user: AuthenticatedUser, settings: Settings) -> bool:
    """Verify server-signed controller/admin JWT role claim or configured RULES_ADMIN_USER_IDS."""
    if user.app_role in {"admin", "controller", "service_role"}:
        return True
    allowed_admins = {uid.strip() for uid in settings.rules_admin_user_ids if uid.strip()}
    return user.user_id.strip() in allowed_admins


def require_rules_admin_or_controller(
    current_user: AuthenticatedUser = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> AuthenticatedUser:
    """FastAPI dependency restricting global rule profile publication to admins/controllers."""
    if not is_rules_admin_or_controller(current_user, settings):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only authorized admins or controllers may create or publish simulation rule profiles.",
        )
    return current_user
