class AppException(Exception):
    """Base for all application exceptions.

    Every subclass must define `code` (the API error code string)
    and `http_status`. The auth router maps these to the standard
    error envelope automatically.
    """

    code: str = "INTERNAL_ERROR"
    http_status: int = 500

    def __init__(self, message: str | None = None):
        self.message = message or self._default_message()
        super().__init__(self.message)

    def _default_message(self) -> str:
        return "An unexpected error occurred."


# ── Auth exceptions ──────────────────────────────────────────────────────────

class InvalidFirebaseTokenError(AppException):
    code = "AUTH_INVALID_FIREBASE_TOKEN"
    http_status = 401

    def _default_message(self) -> str:
        return "Firebase ID token is invalid or expired."


class MissingPhoneNumberError(AppException):
    code = "AUTH_MISSING_PHONE"
    http_status = 400

    def _default_message(self) -> str:
        return "Firebase token does not contain a verified phone number."


class InvalidTokenError(AppException):
    code = "AUTH_INVALID_TOKEN"
    http_status = 401

    def _default_message(self) -> str:
        return "Access token is invalid."


class TokenExpiredError(AppException):
    code = "AUTH_TOKEN_EXPIRED"
    http_status = 401

    def _default_message(self) -> str:
        return "Access token has expired."


class RefreshTokenInvalidError(AppException):
    code = "AUTH_REFRESH_INVALID"
    http_status = 401

    def _default_message(self) -> str:
        return "Refresh token is invalid."


class RefreshTokenExpiredError(AppException):
    code = "AUTH_REFRESH_EXPIRED"
    http_status = 401

    def _default_message(self) -> str:
        return "Refresh token has expired."


class RefreshTokenReuseError(AppException):
    """Presented a previously revoked refresh token — possible replay attack."""

    code = "AUTH_REFRESH_REUSE"
    http_status = 401

    def _default_message(self) -> str:
        return "Refresh token has already been used. All sessions have been revoked."


class UserDeactivatedError(AppException):
    code = "AUTH_USER_DEACTIVATED"
    http_status = 403

    def _default_message(self) -> str:
        return "This account has been deactivated."


class ForbiddenError(AppException):
    code = "AUTH_FORBIDDEN"
    http_status = 403

    def _default_message(self) -> str:
        return "You do not have permission to perform this action."


class UserNotFoundError(AppException):
    code = "AUTH_USER_NOT_FOUND"
    http_status = 404

    def _default_message(self) -> str:
        return "User not found."


# ── Ride exceptions ──────────────────────────────────────────────────────────

class RideTokenGenerationError(AppException):
    """Redis unavailable or jti collision could not be resolved."""

    code = "RIDE_TOKEN_UNAVAILABLE"
    http_status = 503

    def _default_message(self) -> str:
        return "Could not generate ride token. Try again."


class RideTokenInvalidError(AppException):
    code = "RIDE_TOKEN_INVALID"
    http_status = 401

    def _default_message(self) -> str:
        return "Ride token is invalid or malformed."


class RideTokenExpiredError(AppException):
    code = "RIDE_TOKEN_EXPIRED"
    http_status = 401

    def _default_message(self) -> str:
        return "Ride token has expired."


class RideTokenReusedError(AppException):
    code = "RIDE_TOKEN_REUSED"
    http_status = 409

    def _default_message(self) -> str:
        return "Ride token has already been used."


class RideAlreadyActiveError(AppException):
    code = "RIDE_ALREADY_ACTIVE"
    http_status = 409

    def _default_message(self) -> str:
        return "You already have an active ride."


class RideNotFoundError(AppException):
    code = "RIDE_NOT_FOUND"
    http_status = 404

    def _default_message(self) -> str:
        return "Ride not found."


class RideInvalidStateError(AppException):
    code = "RIDE_INVALID_STATE"
    http_status = 409

    def _default_message(self) -> str:
        return "Ride is not in a valid state for this operation."


class RideForbiddenError(AppException):
    code = "RIDE_FORBIDDEN"
    http_status = 403

    def _default_message(self) -> str:
        return "You do not own this ride."


class DockMismatchError(AppException):
    code = "RIDE_DOCK_MISMATCH"
    http_status = 409

    def _default_message(self) -> str:
        return "This ride token was not issued for this dock."


class VehicleUnavailableError(AppException):
    code = "VEHICLE_UNAVAILABLE"
    http_status = 409

    def _default_message(self) -> str:
        return "No vehicle is currently available for assignment."


class FareNotConfiguredError(AppException):
    """No active fare exists for the requested origin → destination dock pair."""

    code = "FARE_NOT_CONFIGURED"
    http_status = 409

    def _default_message(self) -> str:
        return (
            "No active fare is configured for this origin and destination dock. "
            "An administrator must configure it (POST /api/v1/admin/dock-fares)."
        )


class SameDockReturnNotAllowedError(AppException):
    code = "RIDE_SAME_DOCK_NOT_ALLOWED"
    http_status = 400

    def _default_message(self) -> str:
        return "A ride cannot be ended at the dock it started from. Choose another dock."


class CurrencyMismatchError(AppException):
    code = "CURRENCY_MISMATCH"
    http_status = 409

    def _default_message(self) -> str:
        return "The fare currency does not match the wallet currency."


class RideRecoveryError(AppException):
    """A stuck ride cannot be recovered safely because its records disagree."""

    code = "RIDE_RECOVERY_FAILED"
    http_status = 409

    def _default_message(self) -> str:
        return "The ride could not be recovered safely."


class DockPairFareAlreadyExistsError(AppException):
    code = "FARE_ALREADY_EXISTS"
    http_status = 409

    def _default_message(self) -> str:
        return "A fare already exists for this origin and destination dock. Update it instead."


class DockPairFareNotFoundError(AppException):
    code = "FARE_NOT_FOUND"
    http_status = 404

    def _default_message(self) -> str:
        return "Dock-pair fare not found."


class InvalidFarePairError(AppException):
    code = "FARE_INVALID_PAIR"
    http_status = 400

    def _default_message(self) -> str:
        return "Origin and destination docks must be different."


# ── Wallet exceptions (Track B) ──────────────────────────────────────────────

class WalletNotFoundError(AppException):
    code = "WALLET_NOT_FOUND"
    http_status = 404

    def _default_message(self) -> str:
        return "Wallet not found."


class InsufficientBalanceError(AppException):
    code = "WALLET_INSUFFICIENT_BALANCE"
    http_status = 400

    def _default_message(self) -> str:
        return "Wallet balance is insufficient for this operation."


class InvalidTransactionAmountError(AppException):
    code = "WALLET_INVALID_AMOUNT"
    http_status = 400

    def _default_message(self) -> str:
        return "Transaction amount must be greater than zero."


class DuplicateReferenceError(AppException):
    code = "WALLET_DUPLICATE_REFERENCE"
    http_status = 409

    def _default_message(self) -> str:
        return "A transaction with this reference_id already exists."


# ── Dock exceptions (Track B) ────────────────────────────────────────────────

class DockNotFoundError(AppException):
    code = "DOCK_NOT_FOUND"
    http_status = 404

    def _default_message(self) -> str:
        return "Dock not found."


class DockFullError(AppException):
    code = "DOCK_FULL"
    http_status = 400

    def _default_message(self) -> str:
        return "This dock has no available slots."


class SlotOccupiedError(AppException):
    code = "DOCK_SLOT_OCCUPIED"
    http_status = 400

    def _default_message(self) -> str:
        return "This dock slot is already occupied."


class SlotNotFoundError(AppException):
    code = "DOCK_SLOT_NOT_FOUND"
    http_status = 404

    def _default_message(self) -> str:
        return "Dock slot not found."


# ── Payments ──────────────────────────────────────────────────────────────────

class PaymentGatewayNotConfiguredError(AppException):
    code = "PAYMENT_GATEWAY_NOT_CONFIGURED"
    http_status = 503

    def _default_message(self) -> str:
        return "Payment gateway is not configured on this server."


class InvalidWebhookSignatureError(AppException):
    code = "PAYMENT_INVALID_WEBHOOK_SIGNATURE"
    http_status = 400

    def _default_message(self) -> str:
        return "Webhook signature verification failed."


# ── Stage 1: capability gates, simulation, funds, inventory ───────────────────

class HardwareDisabledError(AppException):
    code = "HARDWARE_DISABLED"
    http_status = 503

    def _default_message(self) -> str:
        return "Physical dock operations are disabled on this server."


class PaymentsProviderDisabledError(AppException):
    code = "PAYMENTS_PROVIDER_DISABLED"
    http_status = 503

    def _default_message(self) -> str:
        return "Real payments are not enabled on this server."


class PaymentsSimulationDisabledError(AppException):
    code = "PAYMENTS_SIMULATION_DISABLED"
    http_status = 503

    def _default_message(self) -> str:
        return "Simulated payments are not enabled on this server."


class PaymentsSimulationForbiddenError(AppException):
    code = "PAYMENTS_SIMULATION_FORBIDDEN"
    http_status = 403

    def _default_message(self) -> str:
        return "This account is not permitted to use simulated payments."


class PaymentAmountInvalidError(AppException):
    code = "PAYMENT_AMOUNT_INVALID"
    http_status = 400

    def _default_message(self) -> str:
        return "Payment amount is outside the permitted range."


class PaymentDailyLimitExceededError(AppException):
    code = "PAYMENT_DAILY_LIMIT_EXCEEDED"
    http_status = 409

    def _default_message(self) -> str:
        return "The daily simulated credit limit has been reached."


class PaymentOrderNotFoundError(AppException):
    code = "PAYMENT_ORDER_NOT_FOUND"
    http_status = 404

    def _default_message(self) -> str:
        return "Payment order not found."


class PaymentOrderExpiredError(AppException):
    code = "PAYMENT_ORDER_EXPIRED"
    http_status = 409

    def _default_message(self) -> str:
        return "This payment order has expired. Create a new one."


class PaymentOrderInvalidStateError(AppException):
    code = "PAYMENT_ORDER_INVALID_STATE"
    http_status = 409

    def _default_message(self) -> str:
        return "This payment order cannot be confirmed."


class WalletTopUpDisabledError(AppException):
    code = "WALLET_TOPUP_DISABLED"
    http_status = 410

    def _default_message(self) -> str:
        return "Direct top-up is disabled. Use /api/v1/payments/simulated/orders."


class WalletRealFundsDisabledError(AppException):
    code = "WALLET_REAL_FUNDS_DISABLED"
    http_status = 409

    def _default_message(self) -> str:
        return "Real-money wallet funds cannot be credited until verified payment settlement is enabled."


class WalletFundMismatchError(AppException):
    code = "WALLET_FUND_MISMATCH"
    http_status = 409

    def _default_message(self) -> str:
        return "This transaction source cannot use the requested fund."


class RideSimulatorDisabledError(AppException):
    code = "RIDE_SIMULATOR_DISABLED"
    http_status = 503

    def _default_message(self) -> str:
        return "Simulated ride unlock is not enabled on this server."


class RideSimulationForbiddenError(AppException):
    code = "RIDE_SIMULATION_FORBIDDEN"
    http_status = 403

    def _default_message(self) -> str:
        return "This account is not permitted to start simulated rides."


class RideUnlockUnavailableError(AppException):
    code = "RIDE_UNLOCK_UNAVAILABLE"
    http_status = 503

    def _default_message(self) -> str:
        return "Rides cannot be started from this dock right now."


class RideDockNotDemoError(AppException):
    code = "RIDE_DOCK_NOT_DEMO"
    http_status = 409

    def _default_message(self) -> str:
        return "Simulated rides are only available at demo docks."


class RideDockIsDemoError(AppException):
    code = "RIDE_DOCK_IS_DEMO"
    http_status = 409

    def _default_message(self) -> str:
        return "Demo docks cannot be unlocked by physical hardware."


class RideEndDockClassMismatchError(AppException):
    code = "RIDE_END_DOCK_CLASS_MISMATCH"
    http_status = 409

    def _default_message(self) -> str:
        return "This ride cannot be ended at that dock (demo/real inventory mismatch)."


class RideFundUnresolvedError(AppException):
    code = "RIDE_FUND_UNRESOLVED"
    http_status = 500

    def _default_message(self) -> str:
        return "The ride's funding source could not be determined."


class InventoryClassMismatchError(AppException):
    code = "INVENTORY_CLASS_MISMATCH"
    http_status = 409

    def _default_message(self) -> str:
        return "Demo vehicles and real docks (or vice versa) cannot be combined."


class DockReclassifyConflictError(AppException):
    code = "DOCK_RECLASSIFY_CONFLICT"
    http_status = 409

    def _default_message(self) -> str:
        return "Demo status can only change while the dock holds no vehicles and no open rides."


class VehicleReclassifyConflictError(AppException):
    code = "VEHICLE_RECLASSIFY_CONFLICT"
    http_status = 409

    def _default_message(self) -> str:
        return "Demo status can only change while the vehicle is undocked and not in a ride."


# ── Stage 2: device identity and authentication (HW-H01 / HW-H03) ─────────────
# Authentication failures deliberately share one code and message
# (DEVICE_AUTH_INVALID): the caller learns nothing about whether a key id
# exists, is revoked, or which check failed. The reason is logged server-side.

class DeviceAuthInvalidError(AppException):
    code = "DEVICE_AUTH_INVALID"
    http_status = 401

    def _default_message(self) -> str:
        return "Device authentication failed."


class DeviceAuthTimestampError(AppException):
    """Timestamp outside the accepted window: the device clock needs NTP resync."""

    code = "DEVICE_AUTH_TIMESTAMP_INVALID"
    http_status = 401

    def _default_message(self) -> str:
        return "Request timestamp is outside the accepted window."


class DeviceAuthReplayError(AppException):
    """Only raised after the signature verified: reveals nothing to non-holders."""

    code = "DEVICE_AUTH_REPLAY"
    http_status = 401

    def _default_message(self) -> str:
        return "Request nonce was already used."


class DeviceAuthUnavailableError(AppException):
    """Replay/rate-limit store unavailable: device requests fail closed."""

    code = "DEVICE_AUTH_UNAVAILABLE"
    http_status = 503

    def _default_message(self) -> str:
        return "Device authentication is temporarily unavailable."


class DeviceHttpsRequiredError(AppException):
    code = "DEVICE_HTTPS_REQUIRED"
    http_status = 403

    def _default_message(self) -> str:
        return "Device requests must use HTTPS."


class DeviceInactiveError(AppException):
    """Only raised after the signature verified."""

    code = "DEVICE_INACTIVE"
    http_status = 403

    def _default_message(self) -> str:
        return "This device is not active."


class DeviceDockMismatchError(AppException):
    code = "DEVICE_DOCK_MISMATCH"
    http_status = 403

    def _default_message(self) -> str:
        return "This device is not registered to the requested dock."


class DeviceRateLimitedError(AppException):
    code = "DEVICE_RATE_LIMITED"
    http_status = 429

    def __init__(self, retry_after_seconds: int):
        super().__init__()
        self.headers = {"Retry-After": str(max(1, int(retry_after_seconds)))}

    def _default_message(self) -> str:
        return "Too many requests from this device. Try again shortly."


class RequestLengthRequiredError(AppException):
    code = "REQUEST_LENGTH_REQUIRED"
    http_status = 411

    def _default_message(self) -> str:
        return "A valid Content-Length header is required."


class RequestBodyIncompleteError(AppException):
    code = "REQUEST_BODY_INCOMPLETE"
    http_status = 400

    def _default_message(self) -> str:
        return "The request body did not match its Content-Length."


class RequestBodyTooLargeError(AppException):
    code = "REQUEST_BODY_TOO_LARGE"
    http_status = 413

    def _default_message(self) -> str:
        return "The request body is too large."


class DockScanImageTooLargeError(RequestBodyTooLargeError):
    code = "DOCK_SCAN_IMAGE_TOO_LARGE"


class DockScanInvalidImageError(AppException):
    code = "DOCK_SCAN_INVALID_IMAGE"
    http_status = 422

    def _default_message(self) -> str:
        return "The image is not a supported JPEG."


class DockScanImageTooSmallError(AppException):
    code = "DOCK_SCAN_IMAGE_TOO_SMALL"
    http_status = 422

    def _default_message(self) -> str:
        return "Image too small to be a real camera frame."


class DockScanInvalidDimensionsError(AppException):
    code = "DOCK_SCAN_INVALID_DIMENSIONS"
    http_status = 422

    def _default_message(self) -> str:
        return "The image dimensions are outside the supported range."


# Admin-side device management.

class DeviceNotFoundError(AppException):
    code = "DEVICE_NOT_FOUND"
    http_status = 404

    def _default_message(self) -> str:
        return "Device not found."


class DeviceCredentialNotFoundError(AppException):
    code = "DEVICE_CREDENTIAL_NOT_FOUND"
    http_status = 404

    def _default_message(self) -> str:
        return "Device credential not found."


class DeviceInvalidStateError(AppException):
    code = "DEVICE_INVALID_STATE"
    http_status = 409

    def _default_message(self) -> str:
        return "The device is not in a state that allows this operation."


class DeviceDockTakenError(AppException):
    code = "DEVICE_DOCK_TAKEN"
    http_status = 409

    def _default_message(self) -> str:
        return "This dock already has a registered (non-revoked) device."


class DeviceSerialTakenError(AppException):
    code = "DEVICE_SERIAL_TAKEN"
    http_status = 409

    def _default_message(self) -> str:
        return "A device with this hardware serial is already registered."


class DevicePublicKeyInvalidError(AppException):
    code = "DEVICE_PUBLIC_KEY_INVALID"
    http_status = 400

    def _default_message(self) -> str:
        return "The public key must be a PEM-encoded ECDSA P-256 public key."


class DeviceCredentialExistsError(AppException):
    code = "DEVICE_CREDENTIAL_EXISTS"
    http_status = 409

    def _default_message(self) -> str:
        return "This public key is already registered."


class DeviceCredentialLimitError(AppException):
    code = "DEVICE_CREDENTIAL_LIMIT"
    http_status = 409

    def _default_message(self) -> str:
        return "The device already has the maximum number of active credentials. Revoke one first."
