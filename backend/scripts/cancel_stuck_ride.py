"""
LEGACY RAW-SQL TOOL — prefer scripts/recover_ride.py.

This script edits tables directly: it does NOT settle the wallet, assign a
destination slot or write an audit entry, so cancelling an ACTIVE ride here
leaves the scooter wherever it was and the fare uncharged. scripts/recover_ride.py
reuses the validated completion flow instead.

OPTIONAL MAINTENANCE / RECOVERY TOOL — not part of normal operation.

Expired PENDING rides are now moved to EXPIRED automatically by the backend
(see RideService.request_ride_token), and a user can always generate a new QR
without running this script.  Use it only to force-clear an ACTIVE ride that is
wedged in development (e.g. hardware never docked), or a PENDING ride you want
cancelled immediately.

Cancel a PENDING/ACTIVE development ride for a user.

Default test user:
    +919876500000

This is a recovery utility. It:
  - finds the newest PENDING or ACTIVE ride
  - releases its vehicle, if one is attached
  - releases the vehicle's dock slot, if it is still assigned
  - clears vehicle.slot_id
  - marks the ride CANCELLED

Run from backend/:
    python scripts/cancel_stuck_ride.py
    python scripts/cancel_stuck_ride.py --phone +919876500000
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import desc, select

from app.database import AsyncSessionFactory
from app.dock.repository import DockRepository  # noqa: E402
from app.models.ride import Ride
from app.models.user import User
from app.models.vehicle import Vehicle
from scripts._dev_only import refuse_outside_development  # noqa: E402

DEFAULT_PHONE = "+919876500000"


async def cancel_stuck_ride(phone: str) -> None:
    refuse_outside_development()
    async with AsyncSessionFactory() as session:
        user_result = await session.execute(
            select(User).where(User.phone_number == phone)
        )
        user = user_result.scalar_one_or_none()

        if user is None:
            raise RuntimeError(f"No user found with phone {phone}")

        ride_result = await session.execute(
            select(Ride)
            .where(
                Ride.user_id == user.id,
                Ride.status.in_(["PENDING", "ACTIVE"]),
            )
            .order_by(desc(Ride.created_at))
            .limit(1)
        )
        ride = ride_result.scalar_one_or_none()

        if ride is None:
            print("No PENDING or ACTIVE ride found.")
            return

        print(f"Found ride: {ride.id}")
        print(f"  Status:     {ride.status}")
        print(f"  Vehicle ID: {ride.vehicle_id}")

        if ride.vehicle_id is not None:
            vehicle = await session.get(Vehicle, ride.vehicle_id)

            if vehicle is not None:
                print(f"  Vehicle:    {vehicle.id}")
                print(f"  Slot ID:    {vehicle.slot_id}")

                # Undock through the slot helper (canonical + mirror).
                if vehicle.slot_id is not None:
                    released = vehicle.slot_id
                    await DockRepository(session).remove_vehicle(vehicle.id)
                    print(f"  Released slot: {released}")

                vehicle.status = "AVAILABLE"
                print("  Vehicle status -> AVAILABLE")
                print("  Vehicle slot   -> None")

        ride.status = "CANCELLED"

        await session.commit()

        print(f"Ride {ride.id} -> CANCELLED")


def main() -> None:
    parser = argparse.ArgumentParser(description="Cancel a stuck Velo ride")
    parser.add_argument("--phone", default=DEFAULT_PHONE)
    args = parser.parse_args()

    try:
        asyncio.run(cancel_stuck_ride(args.phone))
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
