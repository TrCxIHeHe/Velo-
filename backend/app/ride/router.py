"""Ride routes. Errors are not caught here: an AppException propagates,
get_db() rolls back, and the global handler returns the standard envelope."""
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.repository import AuditLogRepository
from app.auth.dependencies import CurrentUser
from app.core.exceptions import DeviceDockMismatchError
from app.core.firebase import FirebaseService, get_firebase_service
from app.core.hardware_gate import require_hardware_enabled
from app.core.rate_limit import limiter
from app.core.redis import get_redis_client
from app.core.response import success_response
from app.database import get_db
from app.devices.auth import (
    authenticate_device_request,
    enforce_device_rate_limit,
    mark_device_seen,
    verify_body_digest,
)
from app.devices.body import read_bounded_body
from app.dock.repository import DockRepository, VehicleRepository
from app.notifications.repository import NotificationRepository, UserDeviceRepository
from app.notifications.service import NotificationService
from app.pricing.repository import DockPairFareRepository
from app.pricing.service import PricingService
from app.ride.repository import RideRepository
from app.ride.schemas import (
    AcceptFareQuoteRequest,
    ConfirmRideRequest,
    EndRideRequest,
    PreRideFareQuoteRequest,
    RequestRideTokenRequest,
)
from app.ride.service import RideService
from app.wallet.repository import WalletRepository
from app.wallet.service import WalletService

router = APIRouter(prefix="/rides", tags=["rides"])


async def get_ride_service(
    session: Annotated[AsyncSession, Depends(get_db)],
    firebase: Annotated[FirebaseService, Depends(get_firebase_service)],
    redis_client=Depends(get_redis_client),
) -> RideService:
    return RideService(
        RideRepository(session),
        DockRepository(session),
        VehicleRepository(session),
        WalletService(WalletRepository(session), AuditLogRepository(session)),
        AuditLogRepository(session),
        NotificationService(NotificationRepository(session), UserDeviceRepository(session), firebase),
        redis_client=redis_client,
        pricing_service=PricingService(DockPairFareRepository(session), DockRepository(session)),
    )


RideServiceDep = Annotated[RideService, Depends(get_ride_service)]


@router.post("/token")
@limiter.limit("3/minute")
async def request_ride_token(
    request: Request, body: RequestRideTokenRequest, current_user: CurrentUser, service: RideServiceDep
):
    result = await service.request_ride_token(current_user, body.dock_id, body.destination_dock_id)
    return success_response(result.model_dump(), status_code=201)


CONFIRM_MAX_BODY_BYTES = 4096


@router.post(
    "/confirm",
    dependencies=[Depends(require_hardware_enabled)],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": ConfirmRideRequest.model_json_schema()}},
        }
    },
)
async def confirm_ride(
    request: Request,
    service: RideServiceDep,
    session: Annotated[AsyncSession, Depends(get_db)],
    redis_client: Annotated[object, Depends(get_redis_client)],
):
    """Called by a registered dock device (HARDWARE activation), signed with
    its device key (docs/hardware/device-identity-and-auth.md). No user auth:
    the ride token is the user's credential, the signature is the dock's.

    Disabled (503 HARDWARE_DISABLED, before the body is read) unless
    HARDWARE_ENABLED. The device is authenticated from headers before the
    (4 KiB-bounded) body is read; ``dock_id`` in the body must equal the
    authenticated device's registered dock."""
    auth = await authenticate_device_request(request, session, redis_client)
    await enforce_device_rate_limit(redis_client, auth, "confirm")
    raw = await read_bounded_body(request, CONFIRM_MAX_BODY_BYTES)
    verify_body_digest(raw, auth)
    try:
        body = ConfirmRideRequest.model_validate_json(raw)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from None
    if body.dock_id != auth.dock_id:
        raise DeviceDockMismatchError()
    mark_device_seen(auth)
    ride = await service.confirm_ride(body.ride_token, auth.dock_id)
    return success_response(ride.model_dump())


@router.post("/{ride_id}/simulate-unlock")
@limiter.limit("10/minute")
async def simulate_unlock(request: Request, ride_id: uuid.UUID, current_user: CurrentUser, service: RideServiceDep):
    """Owner-only SIMULATED activation of a PENDING ride at a demo dock.

    Gated by DOCK_SIMULATOR_ENABLED and the demo policy (production
    allowlist). Never claims a physical unlock: the ride is marked
    activation_source=SIMULATED and its fare is paid from demo credit only.
    """
    ride = await service.simulate_unlock(current_user, ride_id)
    return success_response(ride.model_dump())


@router.get("/{ride_id}/fare-estimate")
async def fare_estimate(
    ride_id: uuid.UUID, destination_dock_id: uuid.UUID, current_user: CurrentUser, service: RideServiceDep
):
    """Server-calculated fare quote for ending ``ride_id`` at ``destination_dock_id``.

    Read-only: does not reserve a slot, mutate the ride or touch the wallet.
    The origin dock is derived from the stored ride, never from the client.
    """
    quote = await service.quote_fare(current_user.id, ride_id, destination_dock_id)
    return success_response(quote.model_dump(mode="json"))


@router.get("/fare-quote")
async def pre_ride_fare_quote(
    origin_dock_id: uuid.UUID, destination_dock_id: uuid.UUID,
    current_user: CurrentUser, service: RideServiceDep,
):
    """Quote a planned trip before a ride/token exists."""
    quote = await service.quote_pre_ride(current_user.id, origin_dock_id, destination_dock_id)
    return success_response(quote.model_dump(mode="json"))


@router.post("/quote")
async def pre_ride_fare_quote_post(
    body: PreRideFareQuoteRequest, current_user: CurrentUser, service: RideServiceDep,
):
    quote = await service.quote_pre_ride(
        current_user.id, body.origin_dock_id, body.destination_dock_id
    )
    return success_response(quote.model_dump(mode="json"))


@router.post("/{ride_id}/end")
async def end_ride(ride_id: uuid.UUID, body: EndRideRequest, current_user: CurrentUser, service: RideServiceDep):
    ride = await service.end_ride(current_user.id, ride_id, body.dock_id)
    return success_response(ride.model_dump())


@router.post("/{ride_id}/quote")
async def accept_fare_quote(
    ride_id: uuid.UUID,
    body: AcceptFareQuoteRequest,
    current_user: CurrentUser,
    service: RideServiceDep,
):
    """Accept a replacement destination/fare before ending an active ride."""
    quote = await service.accept_fare_quote(
        current_user.id, ride_id, body.destination_dock_id
    )
    return success_response(quote.model_dump(mode="json"))


@router.post("/{ride_id}/cancel")
async def cancel_ride(ride_id: uuid.UUID, current_user: CurrentUser, service: RideServiceDep):
    """Cancel a PENDING ride (e.g. the user closed the QR screen)."""
    ride = await service.cancel_pending_ride(current_user.id, ride_id)
    return success_response(ride.model_dump())


@router.get("/active")
async def get_active_ride(current_user: CurrentUser, service: RideServiceDep):
    ride = await service.get_active_ride(current_user.id)
    if ride is None:
        return success_response(None)
    return success_response(ride.model_dump())


@router.get("")
async def list_rides(
    current_user: CurrentUser,
    service: RideServiceDep,
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    result = await service.list_rides(current_user.id, skip, limit)
    return success_response(result.model_dump())


@router.get("/{ride_id}")
async def get_ride(ride_id: uuid.UUID, current_user: CurrentUser, service: RideServiceDep):
    ride = await service.get_ride(current_user.id, ride_id)
    return success_response(ride.model_dump())
