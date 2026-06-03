"""ctfd-vmforge â per-user challenge VMs on Proxmox VE for CTFd.

Plugin entry point.  ``load(app)`` is called by CTFd during startup.
"""

from __future__ import annotations

import logging
import os

log = logging.getLogger("ctfd_vmforge")

API_PREFIX = "/plugins/vmforge/api"

_PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))


def _register_challenge_type():
    from .challenge_type.vm_challenge import register

    register()


def _register_blueprints(app):
    from .api.vm import vm_blueprint
    from .api.admin import admin_blueprint, admin_pages_blueprint

    # Guard against double registration (CTFd may import twice in tests).
    if "vmforge_vm" not in app.blueprints:
        app.register_blueprint(vm_blueprint, url_prefix=f"{API_PREFIX}/vm")
    if "vmforge_admin" not in app.blueprints:
        app.register_blueprint(admin_blueprint, url_prefix=f"{API_PREFIX}/admin")
    if "vmforge_admin_pages" not in app.blueprints:
        app.register_blueprint(
            admin_pages_blueprint, url_prefix="/admin/vmforge"
        )


def _register_menu(app):
    try:
        from CTFd.plugins import register_admin_plugin_menu_bar

        register_admin_plugin_menu_bar(
            title="VMForge", route="/admin/vmforge/vms"
        )
    except Exception as e:  # pragma: no cover
        log.debug("admin menu registration skipped: %s", e)


def _init_ip_pool(app):
    from . import config as cfg
    from .wireguard.ip_pool import IPPool

    subnet = cfg.get(cfg.WG_SUBNET)
    try:
        pool = IPPool(subnet)
        pool.populate()
    except Exception as e:  # never block plugin load on pool population
        log.warning("IP pool population skipped: %s", e)
    # Static challenge-VM IP pool (no-op unless VM_NET_GATEWAY configured).
    try:
        from .service import init_vm_ip_pool

        n = init_vm_ip_pool()
        if n:
            log.info("challenge-VM static IP pool seeded: %d", n)
    except Exception as e:
        log.warning("VM IP pool init skipped: %s", e)


def _register_assets(app):
    from CTFd.plugins import register_plugin_assets_directory

    try:
        register_plugin_assets_directory(
            app,
            base_path="/plugins/ctfd_vmforge/static/",
            endpoint="ctfd_vmforge.static",
        )
    except Exception as e:  # pragma: no cover
        log.debug("asset registration skipped: %s", e)


def load(app):
    # 1. Create plugin tables (models are imported for side effects).
    from . import models  # noqa: F401

    with app.app_context():
        app.db.create_all()

    # 2. Register the VM challenge type.
    _register_challenge_type()

    # 3. Register API + admin blueprints + admin menu entry.
    _register_blueprints(app)
    _register_menu(app)

    # 4. Pre-populate the WireGuard IP pool.
    with app.app_context():
        _init_ip_pool(app)

    # 5. Start the TTL scheduler (skip during tests to avoid stray threads).
    if not app.config.get("TESTING"):
        try:
            from .tasks.scheduler import start_scheduler

            start_scheduler(app)
        except Exception as e:  # pragma: no cover
            log.warning("scheduler not started: %s", e)

    # 6. Serve static assets.
    _register_assets(app)

    log.info("ctfd-vmforge loaded")
