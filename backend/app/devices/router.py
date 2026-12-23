"""Admin API for the dock device registry (HW-H01). ADMIN role required.

Responses carry key ids and lifecycle metadata only; there is no device
secret anywhere on the server to expose.
"""
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import require_role
from app.core.response import success_response
from app.database import get_db
from app.devices.schemas import CredentialCreateRequest, DeviceRegisterRequest
from app.devices.service import DeviceService
from app.models.user import User

router = APIRouter(prefix="/admin/devices", tags=["admin-devices"])

Admin = Annotated[User, Depends(require_role("ADMIN"))]


def get_device_service(session: Annotated[AsyncSession, Depends(get_db)]) -> DeviceService:
    return DeviceService(session)


DeviceServiceDep = Annotated[DeviceService, Depends(get_device_service)]


@router.post("")
async def register_device(body: DeviceRegisterRequest, admin: Admin, service: DeviceServiceDep):
    device = await service.register(
        admin.id, body.dock_id, body.name, body.hardware_serial, body.public_key_pem
    )
    return success_response(device.model_dump(), status_code=201)


@router.get("")
async def list_devices(admin: Admin, service: DeviceServiceDep, dock_id: uuid.UUID | None = None):
    devices = await service.list(dock_id)
    return success_response([d.model_dump() for d in devices])


@router.get("/{device_id}")
async def get_device(device_id: uuid.UUID, admin: Admin, service: DeviceServiceDep):
    return success_response((await service.get(device_id)).model_dump())


@router.post("/{device_id}/activate")
async def activate_device(device_id: uuid.UUID, admin: Admin, service: DeviceServiceDep):
    return success_response((await service.activate(admin.id, device_id)).model_dump())


@router.post("/{device_id}/deactivate")
async def deactivate_device(device_id: uuid.UUID, admin: Admin, service: DeviceServiceDep):
    return success_response((await service.deactivate(admin.id, device_id)).model_dump())


@router.post("/{device_id}/revoke")
async def revoke_device(device_id: uuid.UUID, admin: Admin, service: DeviceServiceDep):
    return success_response((await service.revoke(admin.id, device_id)).model_dump())


@router.post("/{device_id}/credentials")
async def add_credential(
    device_id: uuid.UUID, body: CredentialCreateRequest, admin: Admin, service: DeviceServiceDep
):
    device = await service.add_credential(admin.id, device_id, body.public_key_pem, body.expires_at)
    return success_response(device.model_dump(), status_code=201)


@router.post("/{device_id}/credentials/{credential_id}/revoke")
async def revoke_credential(
    device_id: uuid.UUID, credential_id: uuid.UUID, admin: Admin, service: DeviceServiceDep
):
    device = await service.revoke_credential(admin.id, device_id, credential_id)
    return success_response(device.model_dump())
