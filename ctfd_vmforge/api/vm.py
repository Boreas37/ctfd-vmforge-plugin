"""User-facing VM lifecycle endpoints (all require an authenticated user)."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta

from flask import Blueprint, request, jsonify, Response, current_app

from CTFd.models import db, Challenges
from CTFd.utils.decorators import authed_only
from CTFd.utils.user import get_current_user

from ..models import VMInstance, ChallengeVMConfig
from .. import config as cfg
from ..service import get_provisioner, get_wg_manager, teardown_instance

log = logging.getLogger("ctfd_vmforge.api.vm")

vm_blueprint = Blueprint("vmforge_vm", __name__)

ACTIVE_STATUSES = ("pending", "running")


def _get_vm_challenge(challenge_id):
    challenge = Challenges.query.filter_by(id=challenge_id).first()
    if challenge is None or challenge.type != "vm_challenge":
        return None
    return challenge


def _active_instance(user_id, challenge_id):
    return (
        VMInstance.query.filter(
            VMInstance.user_id == user_id,
            VMInstance.challenge_id == challenge_id,
            VMInstance.status.in_(ACTIVE_STATUSES),
        )
        .order_by(VMInstance.id.desc())
        .first()
    )


def _peer_payload(wg, instance, vm_cfg):
    """Rebuild a client config/QR for an existing instance's peer."""
    from ..models import WGPeer

    peer = (
        WGPeer.query.filter_by(
            user_id=instance.user_id,
            challenge_id=instance.challenge_id,
            is_active=True,
        )
        .order_by(WGPeer.id.desc())
        .first()
    )
    if peer is None:
        return None, None
    peer_data = {
        "client_private_key": "<stored-only-once>",
        "client_public_key": peer.client_pubkey,
        "client_ip": peer.client_ip,
        "vm_ip": instance.vm_ip,
        "server_public_key": wg.server_public_key,
        "server_endpoint": wg.server_endpoint,
        "allowed_extra": vm_cfg.wg_allowed_ips_extra if vm_cfg else "",
    }
    conf = wg.generate_client_config(peer_data)
    return peer_data, conf


@vm_blueprint.route("/start", methods=["POST"])
@authed_only
def start_vm():
    user = get_current_user()
    body = request.get_json(silent=True) or request.form
    challenge_id = body.get("challenge_id")
    if not challenge_id:
        return jsonify({"success": False, "error": "challenge_id required"}), 400

    challenge = _get_vm_challenge(challenge_id)
    if challenge is None:
        return jsonify({"success": False, "error": "Invalid VM challenge"}), 404

    # Idempotent: return existing running/pending instance.
    existing = _active_instance(user.id, challenge_id)
    if existing:
        return jsonify(_instance_payload(existing, already=True))

    # One VM per contestant across ALL challenges: block if the user already
    # has an active VM for a different challenge.
    other = (
        VMInstance.query.filter(
            VMInstance.user_id == user.id,
            VMInstance.status.in_(ACTIVE_STATUSES),
            VMInstance.challenge_id != challenge_id,
        )
        .order_by(VMInstance.id.desc())
        .first()
    )
    if other:
        return (
            jsonify(
                {
                    "success": False,
                    "error": "You already have a running VM for another "
                    "challenge. Stop it before starting a new one.",
                    "active_challenge_id": other.challenge_id,
                }
            ),
            409,
        )

    vm_cfg = ChallengeVMConfig.query.filter_by(challenge_id=challenge_id).first()
    if vm_cfg is None:
        return jsonify({"success": False, "error": "Challenge has no VM config"}), 400

    ttl = vm_cfg.ttl_seconds or cfg.get_int(cfg.DEFAULT_TTL, 3600)
    hv = None
    from ..service import get_hypervisor

    hv = get_hypervisor()
    if hv is None:
        return jsonify({"success": False, "error": "No hypervisor configured"}), 400

    ts = int(datetime.utcnow().timestamp())
    vm_name = f"ctfd-u{user.id}-c{challenge_id}-{ts}"

    # Reserve the DB row early (status=pending) to enforce one-VM-per-user.
    instance = VMInstance(
        challenge_id=challenge_id,
        user_id=user.id,
        hypervisor_config_id=hv.id,
        vm_name=vm_name,
        status="pending",
        started_at=datetime.utcnow(),
        expires_at=datetime.utcnow() + timedelta(seconds=ttl),
    )
    db.session.add(instance)
    db.session.commit()

    # Provision in the BACKGROUND so /start returns immediately and the single
    # worker is never blocked (supports many simultaneous starts).
    app = current_app._get_current_object()
    threading.Thread(
        target=_provision_async, args=(app, instance.id), daemon=True
    ).start()

    return jsonify(
        {
            "success": True,
            "status": "pending",
            "vm_ip": None,
            "expires_at": instance.expires_at.isoformat(),
            "time_remaining": instance.time_remaining(),
        }
    )


def _instance_payload(instance, already=False):
    """Build the API payload for an instance.

    The WireGuard config is the user's ONE persistent config (same for every
    challenge); only the ``vm_ip`` to attack changes per challenge.
    """
    data = {
        "success": True,
        "status": instance.status,
        "vm_ip": instance.vm_ip,
        "expires_at": instance.expires_at.isoformat()
        if instance.expires_at
        else None,
        "time_remaining": instance.time_remaining(),
    }
    if already:
        data["already_running"] = True
    if instance.status == "running":
        from ..service import get_user_wg

        try:
            uc = get_user_wg(instance.user_id)
            if uc:
                data["wg_config"] = uc.config_text
                data["wg_qr_base64"] = uc.qr_b64
                data["wg_client_ip"] = uc.client_ip
        except Exception:
            log.exception("user wg config fetch failed")
    elif instance.status == "error":
        data["error"] = instance.error_msg or "provisioning failed"
    return data


def _provision_async(app, instance_id):
    """Background provisioning: clone -> configure -> start -> IP -> WG peer."""
    from ..service import allocate_vm_ip, release_vm_ip
    from ..models import WGClientConfig

    with app.app_context():
        instance = VMInstance.query.get(instance_id)
        if instance is None:
            return
        user_id = instance.user_id
        challenge_id = instance.challenge_id
        vm_cfg = ChallengeVMConfig.query.filter_by(
            challenge_id=challenge_id
        ).first()
        try:
            provisioner = get_provisioner(instance.hypervisor_config_id)
            vmid = provisioner.clone_template(
                vm_cfg.template_vmid, instance.vm_name, cfg.get(cfg.VM_POOL)
            )
            instance.proxmox_vmid = vmid
            db.session.commit()

            cloud_init = {}
            if vm_cfg.cloud_init_script:
                cloud_init["userdata"] = vm_cfg.cloud_init_script
            _planned_ip, ipconfig0 = allocate_vm_ip(user_id, challenge_id)
            if ipconfig0:
                cloud_init["ipconfig0"] = ipconfig0
            provisioner.configure_vm(
                vmid, vm_cfg.cpu_cores, vm_cfg.ram_mb, cloud_init
            )
            provisioner.start_vm(vmid)
            vm_ip = provisioner.get_vm_ip(vmid)
            instance.vm_ip = vm_ip

            # Ensure the user's ONE persistent WireGuard config exists. It is
            # reused across every challenge (not created per-VM); the user
            # already has subnet routing so this VM is immediately reachable.
            from ..service import get_user_wg

            get_user_wg(user_id)

            instance.status = "running"
            db.session.commit()
        except Exception as e:  # noqa
            log.exception("async provision failed for instance %s", instance_id)
            try:
                instance.status = "error"
                instance.error_msg = str(e)
                db.session.commit()
            except Exception:
                db.session.rollback()
            release_vm_ip(user_id, challenge_id)


def _client_ip(instance):
    from ..models import WGPeer

    peer = (
        WGPeer.query.filter_by(
            user_id=instance.user_id,
            challenge_id=instance.challenge_id,
            is_active=True,
        )
        .order_by(WGPeer.id.desc())
        .first()
    )
    return peer.client_ip if peer else None


@vm_blueprint.route("/stop", methods=["POST"])
@authed_only
def stop_vm():
    user = get_current_user()
    body = request.get_json(silent=True) or request.form
    challenge_id = body.get("challenge_id")
    if not challenge_id:
        return jsonify({"success": False, "error": "challenge_id required"}), 400

    instance = _active_instance(user.id, challenge_id)
    if instance is None:
        return jsonify({"success": False, "error": "No active VM"}), 404
    try:
        teardown_instance(instance)
        instance.status = "stopped"
        db.session.commit()
    except Exception as e:
        log.exception("stop failed")
        return jsonify({"success": False, "error": str(e)}), 500
    return jsonify({"success": True})


@vm_blueprint.route("/status", methods=["GET"])
@authed_only
def status_vm():
    user = get_current_user()
    challenge_id = request.args.get("challenge_id")
    if not challenge_id:
        return jsonify({"success": False, "error": "challenge_id required"}), 400
    instance = _active_instance(user.id, challenge_id)
    if instance is None:
        # surface a recent error so the UI can report a failed provision
        recent = (
            VMInstance.query.filter_by(
                user_id=user.id, challenge_id=challenge_id, status="error"
            )
            .order_by(VMInstance.id.desc())
            .first()
        )
        if recent:
            return jsonify(
                {"success": True, "status": "error",
                 "error": recent.error_msg or "provisioning failed"}
            )
        return jsonify({"success": True, "status": "none"})
    return jsonify(_instance_payload(instance))


@vm_blueprint.route("/wg-config", methods=["GET"])
@authed_only
def wg_config():
    user = get_current_user()
    from ..service import get_user_wg

    uc = get_user_wg(user.id)  # the user's ONE persistent config
    if uc is None or not uc.config_text:
        return jsonify({"success": False, "error": "No config"}), 404
    return Response(
        uc.config_text,
        mimetype="text/plain",
        headers={"Content-Disposition": "attachment; filename=ctf-vpn.conf"},
    )


@vm_blueprint.route("/wg-qr", methods=["GET"])
@authed_only
def wg_qr():
    user = get_current_user()
    import base64 as _b64
    from ..service import get_user_wg

    uc = get_user_wg(user.id)
    if uc is None or not uc.qr_b64:
        return jsonify({"success": False, "error": "No config"}), 404
    return Response(_b64.b64decode(uc.qr_b64), mimetype="image/png")
