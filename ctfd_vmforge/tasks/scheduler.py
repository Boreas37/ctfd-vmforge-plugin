"""APScheduler TTL-enforcement job."""

from __future__ import annotations

import logging
from datetime import datetime

from CTFd.models import db

from ..models import VMInstance
from ..service import teardown_instance

log = logging.getLogger("ctfd_vmforge.scheduler")

_scheduler = None


def start_scheduler(app):
    """Start the background TTL enforcement scheduler (idempotent)."""
    global _scheduler
    if _scheduler is not None:
        return _scheduler
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler(daemon=True)
    scheduler.add_job(
        func=ttl_enforcement_job,
        args=[app],
        trigger="interval",
        seconds=60,
        id="vmforge_ttl",
        replace_existing=True,
    )
    scheduler.start()
    _scheduler = scheduler
    return scheduler


def ttl_enforcement_job(app):
    """Find expired running VMs and tear them down."""
    with app.app_context():
        expired = VMInstance.query.filter(
            VMInstance.expires_at < datetime.utcnow(),
            VMInstance.status == "running",
        ).all()
        for instance in expired:
            try:
                teardown_instance(instance)
            except Exception as e:  # pragma: no cover - defensive
                log.error("TTL teardown failed for instance %s: %s", instance.id, e)
                instance.status = "error"
                instance.error_msg = str(e)
                db.session.commit()
        return len(expired)


def teardown_vm_for_user(user_id: int, challenge_id: int) -> None:
    """Teardown the active VM for a user+challenge (used by the solve hook)."""
    instances = VMInstance.query.filter(
        VMInstance.user_id == user_id,
        VMInstance.challenge_id == challenge_id,
        VMInstance.status.in_(("pending", "running")),
    ).all()
    for instance in instances:
        try:
            teardown_instance(instance)
        except Exception as e:  # pragma: no cover - defensive
            log.error("solve teardown failed for instance %s: %s", instance.id, e)
            instance.status = "error"
            instance.error_msg = str(e)
            db.session.commit()
