import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.repository import AuditLogRepository
from app.auth.dependencies import CurrentUser
from app.core.exceptions import AppException
from app.core.firebase import FirebaseService, get_firebase_service
from app.core.hardware_gate import require_hardware_enabled
from app.core.rate_limit import limiter
from app.core.redis import get_redis_client
from app.core.response import error_response, success_response
from app.database import get_db
from app.dock.repository import DockRepository, VehicleRepository
from app.notifications.repository import NotificationRepository, UserDeviceRepository
from app.notifications.service import NotificationService
from app.pricing.repository import DockPairFareRepository
from app.pricing.service import PricingService
from app.ride.repository import RideRepository
from app.ride.schemas import (
    AcceptFareQuoteRequest, ConfirmRideRequest, EndRideRequest,
    PreRideFareQuoteRequest, RequestRideTokenRequest,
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
    try:
        result = await service.request_ride_token(current_user.id, body.dock_id, body.destination_dock_id)
        return success_response(result.model_dump(), status_code=201)
    except AppException as exc:
        return error_response(exc.code, exc.message, exc.http_status)


@router.post("/confirm", dependencies=[Depends(require_hardware_enabled)])
async def confirm_ride(body: ConfirmRideRequest, service: RideServiceDep):
    """Called by dock hardware. No user auth required — the ride token IS the auth."""
    try:
        ride = await service.confirm_ride(body.ride_token, body.dock_id)
        return success_response(ride.model_dump())
    except AppException as exc:
        return error_response(exc.code, exc.message, exc.http_status)


@router.get("/{ride_id}/fare-estimate")
async def fare_estimate(
    ride_id: uuid.UUID, destination_dock_id: uuid.UUID, current_user: CurrentUser, service: RideServiceDep
):
    """Server-calculated fare quote for ending ``ride_id`` at ``destination_dock_id``.

    Read-only: does not reserve a slot, mutate the ride or touch the wallet.
    The origin dock is derived from the stored ride, never from the client.
    """
    try:
        quote = await service.quote_fare(current_user.id, ride_id, destination_dock_id)
        return success_response(quote.model_dump(mode="json"))
    except AppException as exc:
        return error_response(exc.code, exc.message, exc.http_status)


@router.get("/fare-quote")
async def pre_ride_fare_quote(
    origin_dock_id: uuid.UUID, destination_dock_id: uuid.UUID,
    current_user: CurrentUser, service: RideServiceDep,
):
    """Quote a planned trip before a ride/token exists."""
    try:
        quote = await service.quote_pre_ride(current_user.id, origin_dock_id, destination_dock_id)
        return success_response(quote.model_dump(mode="json"))
    except AppException as exc:
        return error_response(exc.code, exc.message, exc.http_status)


@router.post("/quote")
async def pre_ride_fare_quote_post(
    body: PreRideFareQuoteRequest, current_user: CurrentUser, service: RideServiceDep,
):
    try:
        quote = await service.quote_pre_ride(
            current_user.id, body.origin_dock_id, body.destination_dock_id
        )
        return success_response(quote.model_dump(mode="json"))
    except AppException as exc:
        return error_response(exc.code, exc.message, exc.http_status)


@router.post("/{ride_id}/end")
async def end_ride(ride_id: uuid.UUID, body: EndRideRequest, current_user: CurrentUser, service: RideServiceDep):
    try:
        ride = await service.end_ride(current_user.id, ride_id, body.dock_id)
        return success_response(ride.model_dump())
    except AppException as exc:
        return error_response(exc.code, exc.message, exc.http_status)


@router.post("/{ride_id}/quote")
async def accept_fare_quote(
    ride_id: uuid.UUID,
    body: AcceptFareQuoteRequest,
    current_user: CurrentUser,
    service: RideServiceDep,
):
    """Accept a replacement destination/fare before ending an active ride."""
    try:
        quote = await service.accept_fare_quote(
            current_user.id, ride_id, body.destination_dock_id
        )
        return success_response(quote.model_dump(mode="json"))
    except AppException as exc:
        return error_response(exc.code, exc.message, exc.http_status)


@router.post("/{ride_id}/cancel")
async def cancel_ride(ride_id: uuid.UUID, current_user: CurrentUser, service: RideServiceDep):
    """Cancel a PENDING ride (e.g. the user closed the QR screen)."""
    try:
        ride = await service.cancel_pending_ride(current_user.id, ride_id)
        return success_response(ride.model_dump())
    except AppException as exc:
        return error_response(exc.code, exc.message, exc.http_status)


@router.get("/active")
async def get_active_ride(current_user: CurrentUser, service: RideServiceDep):
    ride = await service.get_active_ride(current_user.id)
    if ride is None:
        return success_response(None)
    return success_response(ride.model_dump())


@router.get("")
async def list_rides(
    current_user: CurrentUser, service: RideServiceDep, skip: int = 0, limit: int = 20
):
    result = await service.list_rides(current_user.id, skip, limit)
    return success_response(result.model_dump())


@router.get("/{ride_id}")
async def get_ride(ride_id: uuid.UUID, current_user: CurrentUser, service: RideServiceDep):
    try:
        ride = await service.get_ride(current_user.id, ride_id)
        return success_response(ride.model_dump())
    except AppException as exc:
        return error_response(exc.code, exc.message, exc.http_status)
