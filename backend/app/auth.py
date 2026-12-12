"""Socket-peer trust, signed owner sessions and database-backed guest credentials."""
import hashlib
import hmac
import secrets
from datetime import timedelta
from ipaddress import IPv4Address, ip_address, ip_network

from fastapi import HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import GuestTokenRow, utcnow
from app.domain import (
    AuthMeOut,
    AuthRole,
    GuestQuotaOut,
    GuestTokenCreatedOut,
    GuestTokenView,
    LoginOut,
)

TAILNET = ip_network("100.64.0.0/10")
OWNER_TTL = timedelta(days=7)


def is_local_trusted(request: Request, settings: Settings) -> bool:
    if not settings.auth_trust_local or request.client is None:
        return False
    try:
        peer = ip_address(request.client.host)
        if peer in settings.auth_trusted_proxies:
            forwarded = request.headers.getlist("x-forwarded-for")
            real = request.headers.getlist("x-real-ip")
            if len(real) > 1:
                return False
            chain = ",".join(forwarded).split(",") if forwarded else real
            for hop in reversed(chain):
                if peer not in settings.auth_trusted_proxies:
                    break
                peer = ip_address(hop.strip())
            if forwarded and real and ip_address(real[0].strip()) != peer:
                return False
    except ValueError:
        return False
    return peer.is_loopback or (isinstance(peer, IPv4Address) and peer in TAILNET)


def _owner_token(settings: Settings, expires: int) -> str:
    body = f"owner.{expires}"
    signature = hmac.digest(settings.auth_session_secret.encode(), body.encode(), "sha256")
    return f"{body}.{signature.hex()}"


async def _guest(session: AsyncSession, token: str) -> GuestTokenRow | None:
    return await session.scalar(select(GuestTokenRow).where(
        GuestTokenRow.token_hash == hashlib.sha256(token.encode()).hexdigest(),
        GuestTokenRow.revoked_at.is_(None), GuestTokenRow.expires_at > utcnow(),
    ))


def request_credential(request: Request, cfg: Settings) -> tuple[str, bool]:
    scheme, _, bearer = request.headers.get("authorization", "").partition(" ")
    explicit = scheme.lower() == "bearer"
    token = bearer.strip() if explicit else request.cookies.get(cfg.auth_cookie_name, "")
    return token, explicit


async def resolve_auth(request: Request, session: AsyncSession, cfg: Settings) -> AuthMeOut:
    local = is_local_trusted(request, cfg)
    token, explicit = request_credential(request, cfg)
    role = AuthRole.OWNER if local and not explicit else AuthRole.ANONYMOUS
    guest_quota = None
    if token:
        role = AuthRole.ANONYMOUS
        parts = token.split(".")
        if (len(parts) == 3 and parts[0] == "owner" and len(parts[1]) <= 12
                and parts[1].isascii() and parts[1].isdecimal()
                and int(parts[1]) > utcnow().timestamp()
                and hmac.compare_digest(token.encode(), _owner_token(cfg, int(parts[1])).encode())):
            role = AuthRole.OWNER
        elif guest := await _guest(session, token):
            request.state.guest_token_id = guest.id
            role = AuthRole.GUEST
            guest_quota = GuestQuotaOut(used=guest.llm_calls_used, limit=guest.llm_calls_limit)
    return AuthMeOut(
        authenticated=role != AuthRole.ANONYMOUS, role=role, local_trusted=local,
        guest_quota=guest_quota,
    )


def set_session_cookie(request: Request, response: Response, cfg: Settings,
                       token: str = "", max_age: int = 0) -> None:
    response.set_cookie(cfg.auth_cookie_name, token, max_age=max_age, httponly=True,
                        secure=cfg.auth_cookie_secure or request.url.scheme == "https",
                        samesite="lax", path="/")


async def login(request: Request, response: Response, session: AsyncSession,
                cfg: Settings, credential: str) -> LoginOut:
    password = cfg.auth_owner_password
    if password and hmac.compare_digest(credential.encode(), password.encode()):
        age = int(OWNER_TTL.total_seconds())
        token, role = _owner_token(cfg, int(utcnow().timestamp()) + age), AuthRole.OWNER
    elif guest := await _guest(session, credential):
        token, role = credential, AuthRole.GUEST
        age = int((guest.expires_at - utcnow()).total_seconds())
    else:
        raise HTTPException(401, "密码或访客口令无效")
    set_session_cookie(request, response, cfg, token, age)
    return LoginOut(role=role, token=token)


async def create_guest_token(
    session: AsyncSession, label: str, ttl_minutes: int, llm_calls_limit: int = 60
) -> GuestTokenCreatedOut:
    token = f"zhg_{secrets.token_urlsafe(24)}"
    row = GuestTokenRow(label=label, token_hash=hashlib.sha256(token.encode()).hexdigest(),
                        expires_at=utcnow() + timedelta(minutes=ttl_minutes),
                        llm_calls_limit=llm_calls_limit)
    session.add(row)
    await session.commit()
    return GuestTokenCreatedOut(**GuestTokenView.model_validate(row).model_dump(), token=token)
