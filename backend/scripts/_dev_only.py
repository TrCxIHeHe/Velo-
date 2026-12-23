"""Guard for development-only scripts (seed, manual top-up, ride surgery)."""
import sys


def refuse_outside_development() -> None:
    from app.config import settings

    if settings.ENVIRONMENT not in ("development", "test"):
        print(
            f"REFUSED: this script is development-only and ENVIRONMENT={settings.ENVIRONMENT}. "
            "It writes wallets/rides directly and must never run against staging or production.",
            file=sys.stderr,
        )
        raise SystemExit(2)
