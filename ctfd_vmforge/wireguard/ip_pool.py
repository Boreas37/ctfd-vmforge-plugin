"""Thread-safe WireGuard client-IP allocation backed by the database.

The pool is stored in ``vmforge_wg_ip_allocations``.  Allocation uses
``SELECT ... FOR UPDATE`` (``with_for_update``) so concurrent ``allocate`` calls
never hand out the same IP.
"""

from __future__ import annotations

import ipaddress
import threading
from datetime import datetime

from CTFd.models import db

from ..models import WGIPAllocation

# Number of low host addresses reserved for infrastructure (server, gateway...).
RESERVED_HOSTS = 10

# In-process lock guards against double-allocation on backends that don't
# support SELECT ... FOR UPDATE (e.g. SQLite).  On Postgres/MySQL the
# with_for_update row lock is the real cross-process guarantee; this lock is a
# harmless additional safety net within a single worker process.
_alloc_lock = threading.Lock()


class PoolExhausted(Exception):
    """Raised when no free IP remains in the pool."""


class IPPool:
    def __init__(self, subnet: str, model=WGIPAllocation):
        self.subnet = subnet
        self.network = ipaddress.ip_network(subnet, strict=False)
        self.model = model

    # -- pool population -------------------------------------------------
    def candidate_ips(self, limit: int = 4096):
        """Yield assignable host IPs, skipping network/broadcast/reserved."""
        hosts = self.network.hosts()
        out = []
        for i, host in enumerate(hosts):
            if i < RESERVED_HOSTS:
                continue
            out.append(str(host))
            if len(out) >= limit:
                break
        return out

    def populate(self, limit: int = 4096, session=None, ips=None) -> int:
        """Insert pool rows if the table is empty. Return number inserted.

        ``ips`` may be an explicit iterable of addresses (used by the static
        challenge-VM pool); otherwise the subnet's hosts are used.
        """
        session = session or db.session
        existing = session.query(self.model).count()
        if existing:
            return 0
        ips = list(ips) if ips is not None else self.candidate_ips(limit=limit)
        for ip in ips:
            session.add(self.model(ip=ip, is_active=False))
        session.commit()
        return len(ips)

    # -- allocation ------------------------------------------------------
    def allocate(self, user_id: int, challenge_id: int, session=None) -> str:
        """Allocate and return a free IP for ``user_id``/``challenge_id``."""
        session = session or db.session
        with _alloc_lock:
            query = (
                session.query(self.model)
                .filter(self.model.is_active.is_(False))
                .order_by(self.model.id)
            )
            try:
                row = query.with_for_update(skip_locked=True).first()
            except Exception:
                # SQLite (tests) doesn't support FOR UPDATE / skip_locked.
                row = query.first()
            if row is None:
                raise PoolExhausted("IP pool exhausted")
            row.is_active = True
            row.user_id = user_id
            row.challenge_id = challenge_id
            row.allocated_at = datetime.utcnow()
            session.commit()
            return row.ip

    def release(self, user_id: int, challenge_id: int, session=None) -> None:
        """Release all active IPs held by ``user_id``/``challenge_id``."""
        session = session or db.session
        rows = (
            session.query(self.model)
            .filter(
                self.model.is_active.is_(True),
                self.model.user_id == user_id,
                self.model.challenge_id == challenge_id,
            )
            .all()
        )
        for row in rows:
            row.is_active = False
            row.user_id = None
            row.challenge_id = None
            row.allocated_at = None
        session.commit()
