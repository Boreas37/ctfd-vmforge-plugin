"""VMChallenge type â a standard flag challenge backed by a per-user Proxmox VM."""

from __future__ import annotations

import logging

from CTFd.models import db, Challenges
from CTFd.plugins.challenges import BaseChallenge, CHALLENGE_CLASSES

from ..models import ChallengeVMConfig

log = logging.getLogger("ctfd_vmforge.challenge")

# Fields that belong to ChallengeVMConfig rather than the Challenges row.
VM_FIELDS = (
    "template_vmid",
    "cpu_cores",
    "ram_mb",
    "disk_gb",
    "ttl_seconds",
    "cloud_init_script",
    "wg_allowed_ips_extra",
)
INT_FIELDS = ("template_vmid", "cpu_cores", "ram_mb", "disk_gb", "ttl_seconds")


def _split_vm_fields(data: dict):
    """Split a request payload into (challenge_data, vm_config_data)."""
    challenge_data = {}
    vm_data = {}
    for key, value in data.items():
        if key in VM_FIELDS:
            if key in INT_FIELDS and value not in (None, ""):
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    pass
            vm_data[key] = value
        else:
            challenge_data[key] = value
    return challenge_data, vm_data


class VMChallenge(BaseChallenge):
    id = "vm_challenge"
    name = "vm_challenge"
    templates = {
        "create": "/plugins/ctfd_vmforge/templates/admin/vm_challenge_config.html",
        "update": "/plugins/ctfd_vmforge/templates/admin/vm_challenge_config.html",
        "view": "/plugins/ctfd_vmforge/templates/challenges/vm_challenge.html",
    }
    scripts = {
        "create": "/plugins/ctfd_vmforge/static/vm-challenge.js",
        "update": "/plugins/ctfd_vmforge/static/vm-challenge.js",
        "view": "/plugins/ctfd_vmforge/static/vm-challenge.js",
    }
    route = "/plugins/ctfd_vmforge/static/"
    challenge_model = Challenges

    @classmethod
    def create(cls, request):
        data = request.form or request.get_json()
        challenge_data, vm_data = _split_vm_fields(dict(data))
        challenge_data.setdefault("type", "vm_challenge")

        challenge = cls.challenge_model(**challenge_data)
        db.session.add(challenge)
        db.session.commit()

        vm_cfg = ChallengeVMConfig(
            challenge_id=challenge.id,
            template_vmid=vm_data.get("template_vmid") or 0,
            cpu_cores=vm_data.get("cpu_cores") or 2,
            ram_mb=vm_data.get("ram_mb") or 2048,
            disk_gb=vm_data.get("disk_gb") or 20,
            ttl_seconds=vm_data.get("ttl_seconds") or 3600,
            cloud_init_script=vm_data.get("cloud_init_script"),
            wg_allowed_ips_extra=vm_data.get("wg_allowed_ips_extra"),
        )
        db.session.add(vm_cfg)
        db.session.commit()
        return challenge

    @classmethod
    def read(cls, challenge):
        data = super().read(challenge)
        vm_cfg = ChallengeVMConfig.query.filter_by(challenge_id=challenge.id).first()
        if vm_cfg:
            data.update(
                {
                    "template_vmid": vm_cfg.template_vmid,
                    "cpu_cores": vm_cfg.cpu_cores,
                    "ram_mb": vm_cfg.ram_mb,
                    "disk_gb": vm_cfg.disk_gb,
                    "ttl_seconds": vm_cfg.ttl_seconds,
                    "cloud_init_script": vm_cfg.cloud_init_script,
                    "wg_allowed_ips_extra": vm_cfg.wg_allowed_ips_extra,
                }
            )
        return data

    @classmethod
    def update(cls, challenge, request):
        data = request.form or request.get_json()
        challenge_data, vm_data = _split_vm_fields(dict(data))
        for attr, value in challenge_data.items():
            setattr(challenge, attr, value)

        if vm_data:
            vm_cfg = ChallengeVMConfig.query.filter_by(
                challenge_id=challenge.id
            ).first()
            if vm_cfg is None:
                vm_cfg = ChallengeVMConfig(
                    challenge_id=challenge.id, template_vmid=0
                )
                db.session.add(vm_cfg)
            for key, value in vm_data.items():
                setattr(vm_cfg, key, value)
        db.session.commit()
        return challenge

    @classmethod
    def delete(cls, challenge):
        ChallengeVMConfig.query.filter_by(challenge_id=challenge.id).delete()
        super().delete(challenge)

    @classmethod
    def solve(cls, user, team, challenge, request):
        super().solve(user, team, challenge, request)
        # Auto-teardown the user's VM once the challenge is solved.
        try:
            from ..tasks.scheduler import teardown_vm_for_user

            teardown_vm_for_user(user.id, challenge.id)
        except Exception as e:  # never let teardown break the solve path
            log.error("solve-hook teardown failed: %s", e)


def register():
    CHALLENGE_CLASSES["vm_challenge"] = VMChallenge
