"""
Ride lifecycle (Stage 1):
  1. Owner requests a ride token at an origin dock → PENDING ride; the response
     says how it can be unlocked (``unlock_mode``):
       SIMULATED  demo dock + dock simulator + demo policy → owner calls
                  POST /rides/{id}/simulate-unlock (no physical unlock)
       HARDWARE   real dock + HARDWARE_ENABLED (refused in staging/production
                  in this release) → dock hardware calls POST /rides/confirm
     If neither applies, no PENDING ride is created (503 RIDE_UNLOCK_UNAVAILABLE).
  2. Activation (either path, ``_activate_pending_ride``) → ACTIVE; records
     ``activation_source`` in the same UPDATE as status/started_at.
  3. Owner ends at an end dock of the permitted class → COMPLETED, fare debited
     from the ONE fund mapped from ``activation_source`` (no fallback).

Pre-activation terminal states:
  PENDING → CANCELLED  explicit cancel, superseded by a newer token, or no
                       vehicle at activation time
  PENDING → EXPIRED    ride token TTL elapsed without activation

GLOBAL ROW-LOCK ORDER (never upgraded within a transaction):
  dock → ride → vehicle → slot → payment_order → wallet
  * token:       origin dock S (+ destination dock S, ascending id) → insert
                 (the partial unique index serialises per user)
  * activation:  origin dock S → ride U → vehicle U-SKIP → slot U → CAS → mirror
  * end/recover: end dock S → ride U → vehicle U → free slot U-SKIP →
                 wallet U → writes (every read/check before the first write)
  (S = FOR SHARE, U = FOR UPDATE; no-ops on SQLite.)

TRANSACTIONS
  Routes do not catch AppException: errors propagate and get_db() rolls back.
  Activation and end commit explicitly so notifications (irreversible pushes)
  run only after the state is durable. Writes that must survive an error are
  committed explicitly before raising, with a comment (no-vehicle cancel,
  stale-token expiry on simulate-unlock).

REDIS
  The ride-token SETNX is only a fast filter. A RedisError is logged and the
  request continues; the database compare-and-set on
  (id, status='PENDING', ride_token_jti, start_dock_id) is the correctness
  boundary. If anything fails after the key was taken, the key is deleted.

TIMESTAMPS: DB columns hold naive UTC; the API serialises with an explicit Z.
"""

import hashlib
import logging
import secrets
import uuid
from datetime import datetime, timedelta

from jose import JWTError, jwt
from redis.exceptions import RedisError
from sqlalchemy.exc import IntegrityError

from app.audit.repository import AuditLogRepository
from app.config import settings
from app.core.demo_policy import simulation_allowed
from app.core.exceptions import (
    CurrencyMismatchError,
    DockFullError,
    DockMismatchError,
    DockNotFoundError,
    InsufficientBalanceError,
    RideAlreadyActiveError,
    RideDockIsDemoError,
    RideDockNotDemoError,
    RideEndDockClassMismatchError,
    RideForbiddenError,
    RideFundUnresolvedError,
    RideInvalidStateError,
    RideNotFoundError,
    RideRecoveryError,
    RideSimulationForbiddenError,
    RideSimulatorDisabledError,
    RideTokenExpiredError,
    RideTokenInvalidError,
    RideTokenReusedError,
    RideUnlockUnavailableError,
    SameDockReturnNotAllowedError,
    UserNotFoundError,
    VehicleUnavailableError,
    WalletNotFoundError,
)
from app.core.money import paise_to_rupees, to_paise
from app.core.timeutil import naive_utcnow
from app.dock.repository import DockRepository, VehicleRepository
from app.models.ride import Ride
from app.models.user import User
from app.notifications.service import NotificationService
from app.pricing.repository import DockPairFareRepository
from app.pricing.schemas import FareQuoteResponse
from app.pricing.service import PricingService
from app.pricing.strategy import FareResult, PricingContext
from app.ride.repository import RideRepository
from app.ride.schemas import RideListResponse, RideResponse, RideTokenResponse
from app.wallet.funds import FUND_REAL, FUND_SIMULATED
from app.wallet.service import WalletService, fund_balance

logger = logging.getLogger(__name__)

ACTIVATION_HARDWARE = "HARDWARE"
ACTIVATION_SIMULATED = "SIMULATED"
ACTIVATION_LEGACY = "LEGACY"

# Ride activation_source -> the ONLY fund its fare may be debited from.
# No fallback and no default: an unmapped value (including NULL on an
# ACTIVE/COMPLETED ride) raises RideFundUnresolvedError.
RIDE_FUND_BY_ACTIVATION_SOURCE: dict[str, str] = {
    ACTIVATION_SIMULATED: FUND_SIMULATED,
    ACTIVATION_HARDWARE: FUND_REAL,
    ACTIVATION_LEGACY: FUND_SIMULATED,  # pre-Stage-1 credit is unverified, so never REAL
}

OPAQUE_RIDE_TOKEN_PREFIX = "rt2_"
OPAQUE_RIDE_TOKEN_BYTES = 16  # 128 bits of cryptographically secure entropy -> 22 URL-safe chars
_OPEN_RIDE_UNIQUE_MARKERS = ("uq_rides_one_open_per_user", "rides.user_id")

# Naive-UTC "now": the representation stored in the DB columns.
_utcnow = naive_utcnow


def _token_deadline(ride) -> datetime:
    """Naive-UTC instant at which the ride's token is guaranteed to be expired.

    ``ride.created_at`` is written after the token is minted, so
    ``created_at + TTL >= expiry``. A ride is therefore never marked EXPIRED
    while its token is still valid.
    """
    return ride.created_at + timedelta(seconds=settings.RIDE_TOKEN_TTL_SECONDS)


def _is_stale_pending(ride, now: datetime) -> bool:
    return ride.status == "PENDING" and now >= _token_deadline(ride)


def _is_open_ride_conflict(exc: IntegrityError) -> bool:
    return any(marker in str(exc.orig) for marker in _OPEN_RIDE_UNIQUE_MARKERS)


def fund_for_ride(ride) -> str:
    fund = RIDE_FUND_BY_ACTIVATION_SOURCE.get(ride.activation_source)
    if fund is None:
        logger.error("ride %s has unresolvable activation_source=%r", ride.id, ride.activation_source)
        raise RideFundUnresolvedError()
    return fund


def end_dock_class_allowed(ride, *, vehicle_is_demo: bool, end_dock_is_demo: bool) -> bool:
    """Permitted end docks by activation source:
    SIMULATED → demo docks only; HARDWARE → real docks only;
    LEGACY → docks whose class equals the vehicle's is_demo."""
    source = ride.activation_source
    if source == ACTIVATION_SIMULATED:
        return end_dock_is_demo
    if source == ACTIVATION_HARDWARE:
        return not end_dock_is_demo
    if source == ACTIVATION_LEGACY:
        return end_dock_is_demo == vehicle_is_demo
    fund_for_ride(ride)  # raises RideFundUnresolvedError
    return False


class RideService:
    def __init__(
        self,
        ride_repo: RideRepository,
        dock_repo: DockRepository,
        vehicle_repo: VehicleRepository,
        wallet_service: WalletService,
        audit_repo: AuditLogRepository,
        notification_service: NotificationService | None = None,
        redis_client=None,
        pricing_service: PricingService | None = None,
    ) -> None:
        self.ride_repo = ride_repo
        self.dock_repo = dock_repo
        self.vehicle_repo = vehicle_repo
        self.wallet_service = wallet_service
        self.audit_repo = audit_repo
        self.notification_service = notification_service
        self.redis = redis_client
        # Defaults to the configured strategy over the same DB session.
        self.pricing = pricing_service or PricingService(
            DockPairFareRepository(ride_repo.session), dock_repo
        )

    @property
    def session(self):
        return self.ride_repo.session

    # ── helpers ──────────────────────────────────────────────────────────
    async def _user(self, user) -> User:
        if isinstance(user, uuid.UUID):
            found = await self.session.get(User, user)
            if found is None:
                raise UserNotFoundError()
            return found
        return user

    async def _notify(self, user_id: uuid.UUID, type_: str, title: str, body: str) -> None:
        if self.notification_service is not None:
            await self.notification_service.notify(user_id, type_, title, body)

    async def _notify_best_effort(self, user_id: uuid.UUID, type_: str, title: str, body: str) -> None:
        """After a commit: a notification failure must never undo the ride."""
        try:
            await self._notify(user_id, type_, title, body)
        except Exception:  # best effort by design (logged)
            logger.exception("Notification %s failed for user %s", type_, user_id)
            await self.session.rollback()

    async def _expire_ride(self, ride):
        # Compare-and-set: never overwrite a ride a concurrent activation just won.
        expired = await self.ride_repo.transition(ride.id, "PENDING", status="EXPIRED")
        ride = await self.ride_repo.refresh(ride.id)
        if expired:
            await self.audit_repo.log(ride.user_id, "RIDE_TOKEN_EXPIRED", "ride", str(ride.id))
        return ride

    async def _expire_stale_pending(self, user_id: uuid.UUID) -> None:
        """Move every PENDING ride of this user whose token has expired to EXPIRED."""
        now = _utcnow()
        for ride in await self.ride_repo.list_open_for_user(user_id):
            if _is_stale_pending(ride, now):
                await self._expire_ride(ride)

    async def _share_docks(self, *dock_ids: uuid.UUID | None) -> dict:
        """FOR SHARE the given docks in ascending id order (lock protocol)."""
        docks = {}
        for dock_id in sorted({d for d in dock_ids if d is not None}, key=str):
            docks[dock_id] = await self.dock_repo.find_by_id_for_share(dock_id)
        return docks

    @staticmethod
    def _unlock_mode(dock, user) -> str:
        if dock.is_demo:
            if not settings.DOCK_SIMULATOR_ENABLED:
                raise RideUnlockUnavailableError()
            if not simulation_allowed(user):
                raise RideSimulationForbiddenError()
            return ACTIVATION_SIMULATED
        if settings.HARDWARE_ENABLED:
            return ACTIVATION_HARDWARE
        raise RideUnlockUnavailableError()

    # ── ride token ───────────────────────────────────────────────────────
    async def request_ride_token(
        self, user, dock_id: uuid.UUID, destination_dock_id: uuid.UUID | None = None,
    ) -> RideTokenResponse:
        user = await self._user(user)
        user_id = user.id
        # 1. Expired PENDING rides can never complete; retire them so they
        #    cannot block a new token.
        await self._expire_stale_pending(user_id)

        # 2. Only a genuinely ACTIVE ride blocks a new token.
        open_rides = await self.ride_repo.list_open_for_user(user_id)
        if any(r.status == "ACTIVE" for r in open_rides):
            raise RideAlreadyActiveError()
        still_pending = [r for r in open_rides if r.status == "PENDING"]

        # 3. Origin (+ destination) dock FOR SHARE: a concurrent
        #    reclassification waits until this transaction ends.
        docks = await self._share_docks(dock_id, destination_dock_id)
        dock = docks[dock_id]
        if not dock or not dock.is_active:
            raise DockNotFoundError()
        unlock_mode = self._unlock_mode(dock, user)
        if destination_dock_id is not None:
            destination = docks[destination_dock_id]
            if destination is not None and destination.is_demo != dock.is_demo:
                raise RideEndDockClassMismatchError()

        vehicle = await self.vehicle_repo.find_available_in_dock(dock_id, is_demo=dock.is_demo, lock=False)
        if not vehicle:
            raise VehicleUnavailableError()

        # 4. Affordability against the ONE fund this ride would be paid from
        #    (read only: the end-of-ride debit re-checks under the wallet lock).
        fund = FUND_SIMULATED if unlock_mode == ACTIVATION_SIMULATED else FUND_REAL
        if not await self.wallet_service.check_sufficient_for_ride(user_id, fund):
            raise InsufficientBalanceError()

        accepted = None
        if destination_dock_id is not None:
            accepted = await self._quote_destination(
                user_id, dock_id, destination_dock_id, ride_id=uuid.uuid4()
            )

        # 5. Supersede a still-valid QR only after every validation passed.
        for old in still_pending:
            if await self.ride_repo.transition(old.id, "PENDING", status="CANCELLED"):
                await self.audit_repo.log(user_id, "RIDE_TOKEN_SUPERSEDED", "ride", str(old.id))

        # A compact opaque credential keeps the QR sparse enough for a small camera.
        # Store only its SHA-256 digest in the existing 64-character JTI column.
        ride_token = OPAQUE_RIDE_TOKEN_PREFIX + secrets.token_urlsafe(OPAQUE_RIDE_TOKEN_BYTES)
        jti = hashlib.sha256(ride_token.encode("utf-8")).hexdigest()
        try:
            ride = await self.ride_repo.create(
                user_id, dock_id, jti,
                planned_end_dock_id=destination_dock_id,
                accepted_fare_amount=accepted.amount if accepted else None,
                accepted_fare_currency=accepted.currency if accepted else None,
                accepted_pricing_strategy=accepted.strategy if accepted else None,
                accepted_pricing_reference_id=accepted.reference_id if accepted else None,
            )
        except IntegrityError as exc:
            # Only the one-open-ride-per-user index means "already active";
            # any other integrity failure is a real error.
            if _is_open_ride_conflict(exc):
                raise RideAlreadyActiveError() from exc
            raise
        await self.audit_repo.log(
            user_id, "RIDE_TOKEN_ISSUED", "ride", str(ride.id), meta=f"unlock_mode={unlock_mode}"
        )
        return RideTokenResponse(
            ride_token=ride_token,
            ride_id=ride.id,
            expires_in_seconds=settings.RIDE_TOKEN_TTL_SECONDS,
            unlock_mode=unlock_mode,
        )

    # ── activation ───────────────────────────────────────────────────────
    async def _activate_pending_ride(
        self, ride_id: uuid.UUID, dock_id: uuid.UUID, *, source: str,
        extra_where: tuple = (), bad_status,
    ) -> RideResponse:
        """Shared activation. Lock order: dock S → ride U → vehicle U-SKIP → slot U.
        Commits on success, then notifies."""
        dock = await self.dock_repo.find_by_id_for_share(dock_id)
        if not dock or not dock.is_active:
            raise DockNotFoundError()
        if source == ACTIVATION_HARDWARE and dock.is_demo:
            raise RideDockIsDemoError()
        if source == ACTIVATION_SIMULATED and not dock.is_demo:
            raise RideDockNotDemoError()

        ride = await self.ride_repo.find_by_id_for_update(ride_id)
        if ride is None:
            raise RideTokenInvalidError()
        if ride.status != "PENDING":
            raise bad_status(ride.status)

        vehicle = await self.vehicle_repo.find_available_in_dock(dock.id, is_demo=dock.is_demo)
        if not vehicle:
            if await self.ride_repo.transition(ride.id, "PENDING", status="CANCELLED"):
                await self.audit_repo.log(ride.user_id, "RIDE_CANCELLED_NO_VEHICLE", "ride", str(ride.id))
            # Explicit commit: the request fails with 409, but the ride must
            # not stay PENDING (its token can never be honoured now).
            await self.session.commit()
            raise VehicleUnavailableError()
        slot_id = vehicle.slot_id
        await self.dock_repo.lock_slot(slot_id)  # slot U

        # One UPDATE sets status, started_at and activation_source together
        # (the activation-state CHECK requires them to agree).
        activated = await self.ride_repo.transition(
            ride.id, "PENDING", extra_where=extra_where,
            status="ACTIVE", vehicle_id=vehicle.id, started_at=_utcnow(), activation_source=source,
        )
        if not activated:
            current = await self.ride_repo.refresh(ride.id)
            raise bad_status(current.status if current else None)

        await self.dock_repo.remove_locked(vehicle, slot_id)  # canonical, then mirror
        await self.vehicle_repo.set_status(vehicle.id, "IN_RIDE")

        ride = await self.ride_repo.refresh(ride.id)
        await self.audit_repo.log(ride.user_id, "RIDE_STARTED", "ride", str(ride.id), meta=f"source={source}")
        await self.session.commit()  # durable before the notification

        if source == ACTIVATION_SIMULATED:
            await self._notify_best_effort(
                ride.user_id, "RIDE_START", "Demo ride started",
                "Demo ride started — simulated, no physical unlock.",
            )
        else:
            await self._notify_best_effort(
                ride.user_id, "RIDE_START", "Ride started", "Your ride has started. Have a safe trip!"
            )
        return RideResponse.model_validate(ride)

    @staticmethod
    def _hardware_bad_status(status: str | None):
        if status == "EXPIRED":
            return RideTokenExpiredError()
        if status in ("CANCELLED", None):
            return RideTokenInvalidError()  # cancelled / superseded: revoked token
        return RideTokenReusedError()

    async def confirm_ride(self, ride_token: str, dock_id: uuid.UUID) -> RideResponse:
        """Physical dock confirms a QR scan (HARDWARE activation).

        Disabled in this release outside development/test (HARDWARE_ENABLED),
        and refused at demo docks (409 RIDE_DOCK_IS_DEMO).
        """
        if ride_token.startswith(OPAQUE_RIDE_TOKEN_PREFIX):
            # Lookup uses a digest, never the bearer secret itself.
            jti = hashlib.sha256(ride_token.encode("utf-8")).hexdigest()
            preliminary = await self.ride_repo.find_by_jti(jti)
            if not preliminary:
                raise RideTokenInvalidError()
            if str(dock_id) != str(preliminary.start_dock_id):
                raise DockMismatchError()
            if preliminary.status == "EXPIRED" or _is_stale_pending(preliminary, _utcnow()):
                raise RideTokenExpiredError()
        else:
            # Backward compatibility: unexpired JWTs issued before the opaque format.
            try:
                payload = jwt.decode(
                    ride_token,
                    settings.RIDE_TOKEN_SECRET.get_secret_value(),
                    algorithms=["HS256"],  # pinned; never taken from the token header
                )
                if payload.get("type") != "ride":
                    raise RideTokenInvalidError()
            except JWTError as exc:
                if "expired" in str(exc).lower():
                    raise RideTokenExpiredError() from exc
                raise RideTokenInvalidError() from exc
            if str(dock_id) != payload.get("dock_id"):
                raise DockMismatchError()
            jti = payload.get("jti")
            if not isinstance(jti, str) or not jti:
                raise RideTokenInvalidError()
            preliminary = await self.ride_repo.find_by_jti(jti)
            if not preliminary:
                raise RideTokenInvalidError()

        lock_key = await self._acquire_token_key(jti)
        succeeded = False
        try:
            response = await self._activate_pending_ride(
                preliminary.id, dock_id, source=ACTIVATION_HARDWARE,
                extra_where=(Ride.ride_token_jti == jti, Ride.start_dock_id == dock_id),
                bad_status=self._hardware_bad_status,
            )
            succeeded = True
            return response
        finally:
            if lock_key is not None and not succeeded:
                await self._release_token_key(lock_key)

    async def _acquire_token_key(self, jti: str) -> str | None:
        """Fast replay filter. Returns the key when taken by this request,
        None when Redis is absent or unavailable (the DB CAS still decides)."""
        if self.redis is None:
            return None
        key = f"ride_token_used:{jti}"
        try:
            acquired = await self.redis.set(key, "1", nx=True, ex=settings.RIDE_TOKEN_TTL_SECONDS + 5)
        except RedisError:
            logger.warning("Redis unavailable for the ride-token replay filter; relying on the DB CAS")
            return None
        if not acquired:
            raise RideTokenReusedError()
        return key

    async def _release_token_key(self, key: str) -> None:
        try:
            await self.redis.delete(key)
        except RedisError:
            logger.warning("Could not release ride-token key %s (Redis unavailable)", key)

    async def simulate_unlock(self, user, ride_id: uuid.UUID) -> RideResponse:
        """Owner-only SIMULATED activation at a demo dock. Never a physical unlock."""
        if not settings.DOCK_SIMULATOR_ENABLED:
            raise RideSimulatorDisabledError()
        user = await self._user(user)
        if not simulation_allowed(user):
            raise RideSimulationForbiddenError()
        ride = await self.ride_repo.find_by_id(ride_id)
        if not ride:
            raise RideNotFoundError()
        if ride.user_id != user.id:
            raise RideForbiddenError()
        if _is_stale_pending(ride, _utcnow()):
            await self._expire_ride(ride)
            # Explicit commit: the expiry is real even though this call fails.
            await self.session.commit()
            raise RideInvalidStateError("This ride's QR has expired; request a new one.")
        return await self._activate_pending_ride(
            ride.id, ride.start_dock_id, source=ACTIVATION_SIMULATED,
            bad_status=lambda status: RideInvalidStateError(),
        )

    # ── fare estimate ────────────────────────────────────────────────────
    async def _quote_response(self, *, user_id, ride_id, origin_dock_id, destination_dock_id, fare, fund):
        wallet = await self.wallet_service.wallet_repo.find_by_user_id(user_id)
        fare_paise = to_paise(fare.amount)
        if wallet is None:
            aggregate = fund_paise = sufficient = None
        else:
            aggregate = paise_to_rupees(wallet.real_balance_paise + wallet.simulated_balance_paise)
            fund_paise = fund_balance(wallet, fund)
            sufficient = fund_paise >= fare_paise and wallet.currency.upper() == fare.currency.upper()
        return FareQuoteResponse(
            ride_id=ride_id,
            origin_dock_id=origin_dock_id,
            destination_dock_id=destination_dock_id,
            fare_amount=fare.amount,
            fare_paise=fare_paise,
            currency=fare.currency,
            pricing_strategy=fare.strategy,
            pricing_reference_id=fare.reference_id,
            wallet_balance=aggregate,
            funding_fund_type=fund,
            wallet_balance_paise=fund_paise,
            sufficient_balance=sufficient,
        )

    async def _check_end_class(self, ride, end_dock, vehicle=None) -> None:
        if vehicle is None and ride.vehicle_id is not None:
            vehicle = await self.vehicle_repo.find_by_id(ride.vehicle_id)
        vehicle_is_demo = bool(vehicle.is_demo) if vehicle is not None else False
        if not end_dock_class_allowed(ride, vehicle_is_demo=vehicle_is_demo, end_dock_is_demo=end_dock.is_demo):
            raise RideEndDockClassMismatchError()

    async def quote_fare(
        self, user_id: uuid.UUID, ride_id: uuid.UUID, destination_dock_id: uuid.UUID
    ) -> FareQuoteResponse:
        """Estimate the fare for ending ``ride_id`` at ``destination_dock_id``.

        Read-only: no mutation and no row locks. The origin comes from the
        stored ride, never from the client; the final fare and slot are
        re-checked when the ride is actually ended.
        """
        ride = await self.ride_repo.find_by_id(ride_id)
        if not ride:
            raise RideNotFoundError()
        if ride.user_id != user_id:
            raise RideForbiddenError()
        if ride.status != "ACTIVE":
            raise RideInvalidStateError()
        dock = await self.dock_repo.find_by_id(destination_dock_id)
        if not dock or not dock.is_active:
            raise DockNotFoundError()
        if dock.id == ride.start_dock_id:
            raise SameDockReturnNotAllowedError()
        fund = fund_for_ride(ride)
        await self._check_end_class(ride, dock)
        if await self.dock_repo.count_available_slots(destination_dock_id) < 1:
            raise DockFullError()
        fare = await self._quote_destination(
            user_id, ride.start_dock_id, destination_dock_id, ride_id=ride.id, ride=ride
        )
        return await self._quote_response(
            user_id=user_id, ride_id=ride.id, origin_dock_id=ride.start_dock_id,
            destination_dock_id=destination_dock_id, fare=fare, fund=fund,
        )

    async def quote_pre_ride(
        self, user_id: uuid.UUID, origin_dock_id: uuid.UUID, destination_dock_id: uuid.UUID
    ) -> FareQuoteResponse:
        origin = await self.dock_repo.find_by_id(origin_dock_id)
        destination = await self.dock_repo.find_by_id(destination_dock_id)
        if origin is not None and destination is not None and origin.is_demo != destination.is_demo:
            raise RideEndDockClassMismatchError()
        fare = await self._quote_destination(user_id, origin_dock_id, destination_dock_id, ride_id=None)
        fund = FUND_SIMULATED if origin.is_demo else FUND_REAL
        return await self._quote_response(
            user_id=user_id, ride_id=None, origin_dock_id=origin_dock_id,
            destination_dock_id=destination_dock_id, fare=fare, fund=fund,
        )

    async def accept_fare_quote(
        self, user_id: uuid.UUID, ride_id: uuid.UUID, destination_dock_id: uuid.UUID
    ) -> FareQuoteResponse:
        """Persist a replacement destination and fare after user confirmation.
        Lock order: destination dock S → ride U."""
        destination = await self.dock_repo.find_by_id_for_share(destination_dock_id)
        ride = await self.ride_repo.find_by_id_for_update(ride_id)
        if not ride:
            raise RideNotFoundError()
        if ride.user_id != user_id:
            raise RideForbiddenError()
        if ride.status != "ACTIVE":
            raise RideInvalidStateError()
        if destination is not None:
            await self._check_end_class(ride, destination)

        fare = await self._quote_destination(
            user_id, ride.start_dock_id, destination_dock_id, ride_id=ride.id, ride=ride,
        )
        ride.planned_end_dock_id = destination_dock_id
        ride.accepted_fare_amount = fare.amount
        ride.accepted_fare_currency = fare.currency
        ride.accepted_pricing_strategy = fare.strategy
        ride.accepted_pricing_reference_id = fare.reference_id
        await self.session.flush()
        return FareQuoteResponse(
            ride_id=ride.id,
            origin_dock_id=ride.start_dock_id,
            destination_dock_id=destination_dock_id,
            fare_amount=fare.amount,
            fare_paise=to_paise(fare.amount),
            currency=fare.currency,
            pricing_strategy=fare.strategy,
            pricing_reference_id=fare.reference_id,
            funding_fund_type=fund_for_ride(ride),
        )

    async def _quote_destination(self, user_id, origin_dock_id, destination_dock_id, *, ride_id, ride=None):
        origin = await self.dock_repo.find_by_id(origin_dock_id)
        destination = await self.dock_repo.find_by_id(destination_dock_id)
        if not origin or not origin.is_active or not destination or not destination.is_active:
            raise DockNotFoundError()
        if origin.id == destination.id:
            raise SameDockReturnNotAllowedError()
        if await self.dock_repo.count_available_slots(destination_dock_id) < 1:
            raise DockFullError()
        if ride is None:
            class QuoteRide:
                pass
            ride = QuoteRide()
            ride.id, ride.user_id, ride.start_dock_id, ride.started_at = ride_id, user_id, origin_dock_id, None
        return await self.pricing.calculate(self._pricing_context(ride, destination_dock_id))

    @staticmethod
    def _pricing_context(ride, destination_dock_id, ended_at=None, duration_seconds=None) -> PricingContext:
        return PricingContext(
            ride_id=ride.id,
            user_id=ride.user_id,
            origin_dock_id=ride.start_dock_id,
            destination_dock_id=destination_dock_id,
            started_at=ride.started_at,
            ended_at=ended_at,
            duration_seconds=duration_seconds,
        )

    # ── ending a ride ────────────────────────────────────────────────────
    async def end_ride(self, user_id: uuid.UUID, ride_id: uuid.UUID, end_dock_id: uuid.UUID) -> RideResponse:
        """End an ACTIVE ride at ``end_dock_id``: price, settle, park, complete.

        All-or-nothing: every read, class check and fund check happens before
        the first write; any failure rolls the session back. Insufficient
        funds leave the ride ACTIVE. Notifications run only after COMMIT.
        Idempotent: repeating a request for a ride already completed at the
        same dock returns it and never charges or parks twice.
        """
        try:
            end_dock = await self.dock_repo.find_by_id_for_share(end_dock_id)  # dock S first
            ride = await self.ride_repo.find_by_id_for_update(ride_id)
            if not ride:
                raise RideNotFoundError()
            if ride.user_id != user_id:
                raise RideForbiddenError()
            if ride.status == "COMPLETED" and ride.end_dock_id == end_dock_id:
                return RideResponse.model_validate(ride)  # safe replay
            if ride.status != "ACTIVE":
                raise RideInvalidStateError()

            response, fare, fund = await self._complete_active_ride(ride, end_dock, actor_id=user_id)
            await self.session.commit()  # durable before any external side effect
        except Exception:
            await self.session.rollback()
            raise

        await self._after_completion(user_id, fare, fund)
        return response

    async def _complete_active_ride(
        self, ride, end_dock, *, actor_id: uuid.UUID, audit_note: str = ""
    ) -> tuple[RideResponse, FareResult, str]:
        """Validated completion shared by the user flow and admin recovery.

        Caller holds end dock S and ride U and owns commit/rollback.
        The lock order continues: vehicle U → free slot U-SKIP → wallet U.
        """
        if not end_dock or not end_dock.is_active:
            raise DockNotFoundError()
        if end_dock.id == ride.start_dock_id:
            raise SameDockReturnNotAllowedError()
        fund = fund_for_ride(ride)
        vehicle = (
            await self.vehicle_repo.find_by_id_for_update(ride.vehicle_id) if ride.vehicle_id else None
        )
        await self._check_end_class(ride, end_dock, vehicle)
        if ride.planned_end_dock_id is not None and ride.planned_end_dock_id != end_dock.id:
            raise RideInvalidStateError("This ride has a different planned destination.")

        now = _utcnow()
        started_at = ride.started_at or now
        duration_seconds = max(int((now - started_at).total_seconds()), 0)
        if ride.accepted_fare_amount is not None:
            fare = FareResult(
                amount=ride.accepted_fare_amount, currency=ride.accepted_fare_currency,
                strategy=ride.accepted_pricing_strategy,
                reference_id=ride.accepted_pricing_reference_id,
            )
        else:
            fare = await self.pricing.calculate(
                self._pricing_context(ride, end_dock.id, ended_at=now, duration_seconds=duration_seconds)
            )
        amount_paise = to_paise(fare.amount)

        # Authoritative slot re-check (the quote may be stale): a canonically
        # free slot, locked FOR UPDATE SKIP LOCKED.
        slot = await self.dock_repo.find_free_slot(end_dock.id)
        if not slot:
            raise DockFullError()

        # Fund check under the wallet lock, still before any write.
        wallet = await self.wallet_service.wallet_repo.find_by_user_id_for_update(ride.user_id)
        if wallet is None:
            raise WalletNotFoundError()
        if wallet.currency.upper() != fare.currency.upper():
            raise CurrencyMismatchError()
        if fund_balance(wallet, fund) < amount_paise:
            raise InsufficientBalanceError()

        # ── writes ──
        completed = await self.ride_repo.transition(
            ride.id, "ACTIVE",
            status="COMPLETED", end_dock_id=end_dock.id, ended_at=now,
            duration_seconds=duration_seconds, fare_paise=amount_paise,
            fare_currency=fare.currency, pricing_strategy=fare.strategy,
            pricing_reference_id=fare.reference_id,
        )
        if not completed:
            raise RideInvalidStateError()
        if vehicle is not None:
            # Canonical placement (+ class check), then the mirror.
            await self.dock_repo.place_locked(vehicle, slot, end_dock)
            await self.vehicle_repo.set_status(vehicle.id, "AVAILABLE")
        await self.wallet_service.debit_for_ride(
            ride.user_id, amount_paise, ride.id, fund=fund, currency=fare.currency
        )
        await self.audit_repo.log(
            actor_id, "RIDE_ENDED", "ride", str(ride.id),
            meta=f"fare_paise={amount_paise} {fare.currency} fund={fund} strategy={fare.strategy} "
                 f"ref={fare.reference_id} end_dock={end_dock.id}{audit_note}",
        )
        ride = await self.ride_repo.refresh(ride.id)
        return RideResponse.model_validate(ride), fare, fund

    async def _after_completion(self, user_id: uuid.UUID, fare: FareResult, fund: str) -> None:
        """Post-commit notifications. Failures must never undo a completed ride."""
        label = "demo credit" if fund == FUND_SIMULATED else "wallet balance"
        await self._notify_best_effort(
            user_id, "RIDE_END", "Ride completed",
            f"Your ride has ended. Fare charged to {label}: {fare.currency} {fare.amount:.2f}.",
        )
        try:
            wallet = await self.wallet_service.wallet_repo.find_by_user_id(user_id)
            remaining = fund_balance(wallet, fund) if wallet is not None else 0
            if remaining < to_paise(settings.WALLET_MIN_RIDE_BALANCE):
                await self._notify(
                    user_id, "LOW_BALANCE", "Low balance",
                    f"Your {label} is {wallet.currency if wallet else 'INR'} "
                    f"{paise_to_rupees(remaining)}. Top up to keep riding.",
                )
        except Exception:  # best effort by design (logged)
            logger.exception("Low-balance notification failed for user %s", user_id)
            await self.session.rollback()

    # ── admin recovery ───────────────────────────────────────────────────
    async def recover_ride(
        self, actor_id: uuid.UUID, ride_id: uuid.UUID, action: str,
        dock_id: uuid.UUID | None, reason: str,
    ) -> RideResponse:
        """Admin recovery of a stuck ride, without bypassing any invariant.

        * PENDING + ``cancel_pending``  → CANCELLED.
        * ACTIVE  + ``complete``        → the *same* validated completion as a
          normal end (lock order, class rule, fund, free slot, configured
          fare, debit). Inconsistent vehicle/slot records are refused with the
          exact findings instead of guessed at.
        Every recovery is audit-logged with the actor and reason.
        """
        fare = fund = None
        try:
            end_dock = await self.dock_repo.find_by_id_for_share(dock_id) if dock_id else None  # dock S
            ride = await self.ride_repo.find_by_id_for_update(ride_id)
            if not ride:
                raise RideNotFoundError()
            note = f" recovery_by={actor_id} reason={reason!r}"

            if ride.status == "PENDING":
                if action != "cancel_pending":
                    raise RideRecoveryError(
                        "Ride is PENDING; the only recovery action is 'cancel_pending'."
                    )
                if not await self.ride_repo.transition(ride.id, "PENDING", status="CANCELLED"):
                    raise RideInvalidStateError()
                await self.audit_repo.log(actor_id, "RIDE_RECOVERED_CANCELLED", "ride", str(ride.id), meta=note)
                response = RideResponse.model_validate(await self.ride_repo.refresh(ride.id))
            elif ride.status == "ACTIVE":
                if action != "complete" or dock_id is None:
                    raise RideRecoveryError(
                        "An ACTIVE ride is recovered only with action='complete' and an explicit "
                        "destination dock_id; it is never just marked cancelled."
                    )
                await self._assert_recoverable(ride)
                response, fare, fund = await self._complete_active_ride(
                    ride, end_dock, actor_id=actor_id, audit_note=note
                )
                await self.audit_repo.log(actor_id, "RIDE_RECOVERED_COMPLETED", "ride", str(ride.id), meta=note)
            else:
                raise RideInvalidStateError(f"Ride is {ride.status}; nothing to recover.")
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        if fare is not None:
            await self._after_completion(ride.user_id, fare, fund)
        return response

    async def _assert_recoverable(self, ride) -> None:
        """Refuse recovery when vehicle/slot records disagree (see docs for manual steps)."""
        problems: list[str] = []
        if ride.vehicle_id is None:
            problems.append("ride has no vehicle_id")
        else:
            vehicle = await self.vehicle_repo.find_by_id(ride.vehicle_id)
            if vehicle is None:
                problems.append(f"vehicle {ride.vehicle_id} does not exist")
            else:
                if vehicle.status != "IN_RIDE":
                    problems.append(f"vehicle status is {vehicle.status}, expected IN_RIDE")
                if vehicle.slot_id is not None:
                    problems.append(f"vehicle still references slot {vehicle.slot_id}, expected none")
        if problems:
            raise RideRecoveryError(
                "Inconsistent state, nothing was changed: " + "; ".join(problems)
                + ". Follow 'Manual diagnostics' in docs/pricing-and-ride-lifecycle.md."
            )

    # ── reads / cancel ───────────────────────────────────────────────────
    async def get_ride(self, user_id: uuid.UUID, ride_id: uuid.UUID) -> RideResponse:
        ride = await self.ride_repo.find_by_id(ride_id)
        if not ride:
            raise RideNotFoundError()
        if ride.user_id != user_id:
            raise RideForbiddenError()
        if _is_stale_pending(ride, _utcnow()):
            ride = await self._expire_ride(ride)
        return RideResponse.model_validate(ride)

    async def cancel_pending_ride(self, user_id: uuid.UUID, ride_id: uuid.UUID) -> RideResponse:
        """Explicitly cancel a PENDING ride (e.g. user left the QR screen).

        Idempotent for rides that already ended up CANCELLED/EXPIRED.
        ACTIVE/COMPLETED rides cannot be cancelled here.
        """
        ride = await self.ride_repo.find_by_id(ride_id)
        if not ride:
            raise RideNotFoundError()
        if ride.user_id != user_id:
            raise RideForbiddenError()
        if _is_stale_pending(ride, _utcnow()):
            ride = await self._expire_ride(ride)
        if ride.status == "PENDING":
            # Compare-and-set: an activation a moment ago must win.
            cancelled = await self.ride_repo.transition(ride.id, "PENDING", status="CANCELLED")
            ride = await self.ride_repo.refresh(ride.id)
            if cancelled:
                await self.audit_repo.log(user_id, "RIDE_CANCELLED", "ride", str(ride.id))
        if ride.status not in ("CANCELLED", "EXPIRED"):
            raise RideInvalidStateError()
        return RideResponse.model_validate(ride)

    async def get_active_ride(self, user_id: uuid.UUID) -> RideResponse | None:
        await self._expire_stale_pending(user_id)
        ride = await self.ride_repo.find_active_for_user(user_id)
        if not ride:
            return None
        return RideResponse.model_validate(ride)

    async def list_rides(self, user_id: uuid.UUID, skip: int = 0, limit: int = 20) -> RideListResponse:
        await self._expire_stale_pending(user_id)
        rides, total = await self.ride_repo.list_for_user(user_id, skip, limit)
        return RideListResponse(
            items=[RideResponse.model_validate(r) for r in rides],
            total=total,
        )
