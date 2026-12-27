"""Rider-facing pilot endpoints. Operator actions live in ``app.analytics.cli``."""
from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.analytics import service
from app.auth.dependencies import CurrentUser, DbSession
from app.core.response import success_response

router = APIRouter(prefix="/pilot", tags=["pilot"])


class EnrollRequest(BaseModel):
    campus: str = Field(..., max_length=10)
    source: str = Field(..., max_length=20)
    referral_code: str | None = Field(default=None, max_length=8)


def _status(active: bool, rider) -> dict:
    return {
        "pilot_active": active,
        "enrolled": rider is not None,
        "referral_code": rider.referral_code if rider else None,
    }


@router.get("/me")
async def my_status(current_user: CurrentUser, session: DbSession):
    pilot = await service.active_pilot(session)
    rider = await service.get_rider(session, pilot.id, current_user.id) if pilot else None
    return success_response(_status(pilot is not None, rider))


@router.post("/me")
async def enroll(body: EnrollRequest, current_user: CurrentUser, session: DbSession):
    rider = await service.enroll(session, current_user.id, body.campus, body.source, body.referral_code)
    await session.commit()
    return success_response(_status(True, rider), status_code=201)
