"""Admin-only endpoints: hypervisor CRUD + VM dashboard (all require admin)."""

from __future__ import annotations

import logging
import os

from flask import Blueprint, request, jsonify, render_template

from CTFd.models import db, Challenges, Users
from CTFd.utils.decorators import admins_only

from ..models import HypervisorConfig, VMInstance
from .. import config as cfg
from ..service import teardown_instance

log = logging.getLogger("ctfd_vmforge.api.admin")

admin_blueprint = Blueprint("vmforge_admin", __name__)

_TEMPLATES_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates"
)

# Separate blueprint for admin HTML pages (wired to the plugin template folder).
admin_pages_blueprint = Blueprint(
    "vmforge_admin_pages", __name__, template_folder=_TEMPLATES_DIR
)


@admin_pages_blueprint.route("/hypervisors", methods=["GET"])
@admins_only
def hypervisors_page():
    return render_template("admin/hypervisors.html")


@admin_pages_blueprint.route("/vms", methods=["GET"])
@admins_only
def vm_dashboard_page():
    return render_template("admin/vm_dashboard.html")


# -- Hypervisor CRUD -----------------------------------------------------
@admin_blueprint.route("/hypervisors", methods=["GET"])
@admins_only
def list_hypervisors():
    rows = HypervisorConfig.query.order_by(HypervisorConfig.id).all()
    return jsonify({"success": True, "data": [r.to_dict() for r in rows]})


@admin_blueprint.route("/hypervisors", methods=["POST"])
@admins_only
def create_hypervisor():
    body = request.get_json(silent=True) or request.form
    required = ("name", "host", "user", "token_name", "token_value", "node")
    missing = [f for f in required if not body.get(f)]
    if missing:
        return (
            jsonify({"success": False, "error": f"missing fields: {missing}"}),
            400,
        )
    hv = HypervisorConfig(
        name=body["name"],
        host=body["host"],
        user=body["user"],
        token_name=body["token_name"],
        token_value_enc=cfg.encrypt_value(body["token_value"]),
        node=body["node"],
        verify_ssl=bool(body.get("verify_ssl", False)),
    )
    db.session.add(hv)
    db.session.commit()
    return jsonify({"success": True, "data": hv.to_dict()}), 201


@admin_blueprint.route("/hypervisors/<int:hv_id>", methods=["GET"])
@admins_only
def get_hypervisor_ep(hv_id):
    hv = HypervisorConfig.query.get(hv_id)
    if hv is None:
        return jsonify({"success": False, "error": "not found"}), 404
    return jsonify({"success": True, "data": hv.to_dict()})


@admin_blueprint.route("/hypervisors/<int:hv_id>", methods=["PUT"])
@admins_only
def update_hypervisor(hv_id):
    hv = HypervisorConfig.query.get(hv_id)
    if hv is None:
        return jsonify({"success": False, "error": "not found"}), 404
    body = request.get_json(silent=True) or request.form
    for field in ("name", "host", "user", "token_name", "node"):
        if body.get(field) is not None:
            setattr(hv, field, body[field])
    if body.get("token_value"):
        hv.token_value_enc = cfg.encrypt_value(body["token_value"])
    if "verify_ssl" in body:
        hv.verify_ssl = bool(body["verify_ssl"])
    db.session.commit()
    return jsonify({"success": True, "data": hv.to_dict()})


@admin_blueprint.route("/hypervisors/<int:hv_id>", methods=["DELETE"])
@admins_only
def delete_hypervisor(hv_id):
    hv = HypervisorConfig.query.get(hv_id)
    if hv is None:
        return jsonify({"success": False, "error": "not found"}), 404
    db.session.delete(hv)
    db.session.commit()
    return jsonify({"success": True})


@admin_blueprint.route("/hypervisors/<int:hv_id>/test", methods=["POST"])
@admins_only
def test_hypervisor(hv_id):
    hv = HypervisorConfig.query.get(hv_id)
    if hv is None:
        return jsonify({"success": False, "error": "not found"}), 404
    try:
        from ..service import get_provisioner

        prov = get_provisioner(hv.id)
        prov.test_connection()
        return jsonify({"success": True})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


# -- VM dashboard --------------------------------------------------------
@admin_blueprint.route("/vms", methods=["GET"])
@admins_only
def list_vms():
    rows = VMInstance.query.order_by(VMInstance.id.desc()).all()
    out = []
    for r in rows:
        d = r.to_dict()
        user = Users.query.get(r.user_id)
        challenge = Challenges.query.get(r.challenge_id)
        d["user_name"] = user.name if user else None
        d["challenge_name"] = challenge.name if challenge else None
        out.append(d)
    return jsonify({"success": True, "data": out})


@admin_blueprint.route("/vms/<int:instance_id>", methods=["DELETE"])
@admins_only
def force_destroy_vm(instance_id):
    instance = VMInstance.query.get(instance_id)
    if instance is None:
        return jsonify({"success": False, "error": "not found"}), 404
    try:
        teardown_instance(instance)
    except Exception as e:
        log.exception("force destroy failed")
        return jsonify({"success": False, "error": str(e)}), 500
    return jsonify({"success": True})
