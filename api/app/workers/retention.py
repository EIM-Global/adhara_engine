"""ARQ cron: apply every site's release retention policy (hourly)."""

import asyncio
import logging

from app.core.database import SessionLocal
from app.services import retention

logger = logging.getLogger(__name__)


async def cleanup_releases(ctx: dict):
    db = SessionLocal()
    try:
        report = await asyncio.to_thread(retention.apply_all, db)
        if report["releases_cleaned"]:
            logger.info(
                "Retention: cleaned %d release(s), freed ~%d MB, registry GC: %s",
                report["releases_cleaned"], report["bytes_freed"] // 1_000_000, report["registry_gc"],
            )
        return {k: v for k, v in report.items() if k != "sites"}
    except Exception:
        logger.exception("Retention cleanup failed")
    finally:
        db.close()
