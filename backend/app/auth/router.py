from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request

from app.auth.dependencies import CurrentUser, get_auth_service
from app.auth.schemas import (
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    UpdateProfileRequest,
)
from app.auth.service import AuthService
from app.core.rate_limit import limiter
from app.core.response import success_response

router = APIRouter(prefix="/auth", tags=["auth"])

AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


# ── POST /auth/login ──────────────────────────────────────────────────────────

@router.post("/login")
@limiter.limit("5/minute")
async def login(
    request: Request,
    body: LoginRequest,
    service: AuthServiceDep,
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
):
    """Exchange a Firebase ID token for an access + refresh token pair.

    The phone number is extracted from the Firebase token server-side.
    The client must never send the phone number directly.

    Rate limited to 5/min per IP — this is the endpoint an attacker would
    hammer to brute-force OTP/Firebase tokens or enumerate accounts.

    `X-Device-Id` (optional) binds the issued refresh token to the
    requesting device — see AuthService.refresh for enforcement.
    """
    session = await service.login(body.firebase_id_token, device_id=x_device_id)
    return success_response(session.model_dump(), status_code=200)


# ── POST /auth/refresh ────────────────────────────────────────────────────────

@router.post("/refresh")
async def refresh(
    body: RefreshRequest,
    service: AuthServiceDep,
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
):
    """Rotate the refresh token and return a new access + refresh token pair.

    Both tokens are replaced. The client must store the new refresh token
    immediately and discard the old one.

    Rotation is atomic: a token rotates at most once. Replays and device
    mismatches return AUTH_REFRESH_REUSE and revoke the whole family, except a
    same-device replay within REFRESH_REUSE_GRACE_SECONDS of a successful
    rotation (a client's own concurrent refresh), which is refused without
    revocation. A bound token presented without X-Device-Id is refused with
    AUTH_REFRESH_INVALID. See docs/api/common.md.
    """
    pair = await service.refresh(body.refresh_token, device_id=x_device_id)
    return success_response(pair.model_dump())


# ── POST /auth/logout ─────────────────────────────────────────────────────────

@router.post("/logout")
async def logout(body: LogoutRequest, service: AuthServiceDep):
    """Revoke the current refresh token.

    Idempotent — always returns 200 so the client can treat logout as
    unconditionally successful regardless of token state.
    """
    await service.logout(body.refresh_token)
    return success_response({"message": "Logged out successfully."})


# ── GET /auth/me ──────────────────────────────────────────────────────────────

@router.get("/me")
async def get_me(current_user: CurrentUser, service: AuthServiceDep):
    """Return the authenticated user's profile."""
    profile = await service.get_me(current_user.id)
    return success_response(profile.model_dump())


# ── PATCH /auth/me ────────────────────────────────────────────────────────────

@router.patch("/me")
async def update_me(
    body: UpdateProfileRequest,
    current_user: CurrentUser,
    service: AuthServiceDep,
):
    """Update the authenticated user's display name."""
    profile = await service.update_name(current_user.id, body.name)
    return success_response(profile.model_dump())
