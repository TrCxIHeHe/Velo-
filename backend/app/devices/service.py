"""Device registry lifecycle (HW-H01): registration, activation, deactivation,
revocation and credential rotation. Admin-only; every change is audited.

Rotation without downtime::

    1. device: `rotate begin`  -> prints the NEW public key (old key still in use)
    2. admin:  POST /admin/devices/{id}/credentials      (now 2 ACTIVE keys)
    3. device: `rotate commit` -> signs with the new key
    4. admin:  POST /admin/devices/{id}/credentials/{old}/revoke
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.repository import AuditLogRepository
from app.core.exceptions import (
    DeviceCredentialExistsError,
    DeviceCredentialLimitError,
    DeviceCredentialNotFoundError,
    DeviceDockTakenError,
    DeviceInvalidStateError,
    DeviceNotFoundError,
    DeviceSerialTakenError,
    DockNotFoundError,
)
from app.devices.keys import canonical_pem, key_id_for, load_device_public_key
from app.devices.schemas import CredentialResponse, DeviceResponse
from app.models.device import DeviceCredential, DockDevice
from app.models.dock import Dock

MAX_ACTIVE_CREDENTIALS = 2


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DeviceService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.audit = AuditLogRepository(session)

    # ── Queries ──────────────────────────────────────────────────────────────
    async def _device(self, device_id: uuid.UUID, *, lock: bool = False) -> DockDevice:
        stmt = select(DockDevice).where(DockDevice.id == device_id)
        if lock:
            stmt = stmt.with_for_update()
        device = (await self.session.execute(stmt)).scalar_one_or_none()
        if device is None:
            raise DeviceNotFoundError()
        return device

    async def _credentials(self, device_id: uuid.UUID) -> list[DeviceCredential]:
        rows = await self.session.execute(
            select(DeviceCredential)
            .where(DeviceCredential.device_id == device_id)
            .order_by(DeviceCredential.created_at, DeviceCredential.id)
        )
        return list(rows.scalars())

    async def _response(self, device: DockDevice) -> DeviceResponse:
        creds = await self._credentials(device.id)
        response = DeviceResponse.model_validate(device)
        response.credentials = [CredentialResponse.model_validate(c) for c in creds]
        return response

    async def get(self, device_id: uuid.UUID) -> DeviceResponse:
        return await self._response(await self._device(device_id))

    async def list(self, dock_id: uuid.UUID | None = None) -> list[DeviceResponse]:
        stmt = select(DockDevice).order_by(DockDevice.created_at, DockDevice.id)
        if dock_id is not None:
            stmt = stmt.where(DockDevice.dock_id == dock_id)
        devices = (await self.session.execute(stmt)).scalars().all()
        return [await self._response(d) for d in devices]

    # ── Registration ─────────────────────────────────────────────────────────
    async def register(
        self,
        admin_id: uuid.UUID,
        dock_id: uuid.UUID,
        name: str,
        hardware_serial: str | None,
        public_key_pem: str | None,
    ) -> DeviceResponse:
        if await self.session.get(Dock, dock_id) is None:
            raise DockNotFoundError()
        live = await self.session.execute(
            select(DockDevice.id).where(DockDevice.dock_id == dock_id, DockDevice.status != "REVOKED")
        )
        if live.first() is not None:
            raise DeviceDockTakenError()
        if hardware_serial is not None:
            taken = await self.session.execute(
                select(DockDevice.id).where(DockDevice.hardware_serial == hardware_serial)
            )
            if taken.first() is not None:
                raise DeviceSerialTakenError()
        # Validate the key before writing anything.
        key = load_device_public_key(public_key_pem) if public_key_pem is not None else None

        device = DockDevice(
            id=uuid.uuid4(), dock_id=dock_id, name=name, hardware_serial=hardware_serial,
            status="PENDING",
        )
        try:
            async with self.session.begin_nested():
                self.session.add(device)
                await self.session.flush()
        except IntegrityError:
            # Concurrent registration for the same dock or serial.
            raise DeviceDockTakenError() from None
        await self.audit.log(
            admin_id, "DEVICE_REGISTERED", "dock_device", str(device.id), meta=f"dock={dock_id}"
        )
        if key is not None:
            await self._insert_credential(admin_id, device, key, None)
        return await self._response(device)

    # ── Credentials ──────────────────────────────────────────────────────────
    async def _insert_credential(
        self, admin_id: uuid.UUID, device: DockDevice, key, expires_at: datetime | None
    ) -> DeviceCredential:
        key_id = key_id_for(key)
        existing = await self.session.execute(
            select(DeviceCredential.id).where(DeviceCredential.key_id == key_id)
        )
        if existing.first() is not None:
            raise DeviceCredentialExistsError()
        credential = DeviceCredential(
            id=uuid.uuid4(), device_id=device.id, key_id=key_id, public_key_pem=canonical_pem(key),
            algorithm="ECDSA_P256_SHA256", status="ACTIVE", expires_at=expires_at,
        )
        try:
            async with self.session.begin_nested():
                self.session.add(credential)
                await self.session.flush()
        except IntegrityError:
            raise DeviceCredentialExistsError() from None
        await self.audit.log(
            admin_id, "DEVICE_CREDENTIAL_ADDED", "dock_device", str(device.id),
            meta=f"key_id={key_id}",
        )
        return credential

    async def add_credential(
        self,
        admin_id: uuid.UUID,
        device_id: uuid.UUID,
        public_key_pem: str,
        expires_at: datetime | None,
    ) -> DeviceResponse:
        key = load_device_public_key(public_key_pem)
        device = await self._device(device_id, lock=True)
        if device.status == "REVOKED":
            raise DeviceInvalidStateError("A revoked device cannot receive new credentials.")
        if expires_at is not None and expires_at <= _utcnow():
            raise DeviceInvalidStateError("expires_at must be in the future.")
        active = await self.session.scalar(
            select(func.count()).select_from(DeviceCredential).where(
                DeviceCredential.device_id == device.id, DeviceCredential.status == "ACTIVE"
            )
        )
        if active >= MAX_ACTIVE_CREDENTIALS:
            raise DeviceCredentialLimitError()
        await self._insert_credential(admin_id, device, key, expires_at)
        return await self._response(device)

    async def revoke_credential(
        self, admin_id: uuid.UUID, device_id: uuid.UUID, credential_id: uuid.UUID
    ) -> DeviceResponse:
        device = await self._device(device_id, lock=True)
        credential = await self.session.get(DeviceCredential, credential_id)
        if credential is None or credential.device_id != device.id:
            raise DeviceCredentialNotFoundError()
        if credential.status != "REVOKED":
            credential.status = "REVOKED"
            credential.revoked_at = _utcnow()
            await self.session.flush()
            await self.audit.log(
                admin_id, "DEVICE_CREDENTIAL_REVOKED", "dock_device", str(device.id),
                meta=f"key_id={credential.key_id}",
            )
        return await self._response(device)

    # ── Device status ────────────────────────────────────────────────────────
    async def activate(self, admin_id: uuid.UUID, device_id: uuid.UUID) -> DeviceResponse:
        device = await self._device(device_id, lock=True)
        if device.status == "REVOKED":
            raise DeviceInvalidStateError("A revoked device cannot be reactivated.")
        if device.status != "ACTIVE":
            active = await self.session.scalar(
                select(func.count()).select_from(DeviceCredential).where(
                    DeviceCredential.device_id == device.id, DeviceCredential.status == "ACTIVE"
                )
            )
            if not active:
                raise DeviceInvalidStateError("Add an active credential before activating.")
            device.status = "ACTIVE"
            device.activated_at = _utcnow()
            await self.session.flush()
            await self.audit.log(admin_id, "DEVICE_ACTIVATED", "dock_device", str(device.id))
        return await self._response(device)

    async def deactivate(self, admin_id: uuid.UUID, device_id: uuid.UUID) -> DeviceResponse:
        device = await self._device(device_id, lock=True)
        if device.status == "REVOKED":
            raise DeviceInvalidStateError("A revoked device cannot change state.")
        if device.status != "INACTIVE":
            device.status = "INACTIVE"
            device.deactivated_at = _utcnow()
            await self.session.flush()
            await self.audit.log(admin_id, "DEVICE_DEACTIVATED", "dock_device", str(device.id))
        return await self._response(device)

    async def revoke(self, admin_id: uuid.UUID, device_id: uuid.UUID) -> DeviceResponse:
        """Terminal. Revokes every credential and frees the dock for a replacement device."""
        device = await self._device(device_id, lock=True)
        if device.status != "REVOKED":
            now = _utcnow()
            for credential in await self._credentials(device.id):
                if credential.status != "REVOKED":
                    credential.status = "REVOKED"
                    credential.revoked_at = now
            device.status = "REVOKED"
            device.revoked_at = now
            await self.session.flush()
            await self.audit.log(admin_id, "DEVICE_REVOKED", "dock_device", str(device.id))
        return await self._response(device)
