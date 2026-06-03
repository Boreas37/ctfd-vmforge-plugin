"""SQLAlchemy models for ctfd-vmforge.

All models extend CTFd's ``db.Model`` (the shared declarative base) so they are
created alongside CTFd's own tables by ``db.create_all()``.
"""

from __future__ import annotations

from datetime import datetime

from CTFd.models import db


class HypervisorConfig(db.Model):
    __tablename__ = "vmforge_hypervisors"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(128), nullable=False, unique=True)
    host = db.Column(db.String(256), nullable=False)  # https://proxmox.host:8006
    user = db.Column(db.String(128), nullable=False)  # ctfd@pve
    token_name = db.Column(db.String(128), nullable=False)
    token_value_enc = db.Column(db.Text, nullable=False)  # Fernet-encrypted
    node = db.Column(db.String(64), nullable=False)  # pve node name
    verify_ssl = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self, include_secret: bool = False) -> dict:
        data = {
            "id": self.id,
            "name": self.name,
            "host": self.host,
            "user": self.user,
            "token_name": self.token_name,
            "node": self.node,
            "verify_ssl": bool(self.verify_ssl),
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
        if include_secret:
            data["token_value_enc"] = self.token_value_enc
        return data


class VMInstance(db.Model):
    __tablename__ = "vmforge_instances"

    id = db.Column(db.Integer, primary_key=True)
    challenge_id = db.Column(
        db.Integer, db.ForeignKey("challenges.id"), nullable=False
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    hypervisor_config_id = db.Column(
        db.Integer, db.ForeignKey("vmforge_hypervisors.id")
    )
    proxmox_vmid = db.Column(db.Integer)
    vm_name = db.Column(db.String(128))
    vm_ip = db.Column(db.String(64))
    # status values: pending | running | stopped | destroyed | error
    status = db.Column(db.String(32), default="pending")
    started_at = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    destroyed_at = db.Column(db.DateTime)
    error_msg = db.Column(db.Text)

    # Partial unique index: at most one ACTIVE (pending/running) VM per
    # (user, challenge). Terminal rows (stopped/destroyed/error/ended-*) are
    # unconstrained, so repeated start/stop never collides. (Replaces the old
    # full UNIQUE(user,challenge,status), which collided on duplicate terminal
    # rows â see uq_active_vm_per_user_challenge in the live DB.)
    __table_args__ = (
        db.Index(
            "uq_active_vm_per_user_challenge",
            "user_id",
            "challenge_id",
            unique=True,
            sqlite_where=db.text("status IN ('pending','running')"),
            postgresql_where=db.text("status IN ('pending','running')"),
        ),
    )

    def time_remaining(self) -> int:
        if not self.expires_at:
            return 0
        delta = (self.expires_at - datetime.utcnow()).total_seconds()
        return max(0, int(delta))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "challenge_id": self.challenge_id,
            "user_id": self.user_id,
            "hypervisor_config_id": self.hypervisor_config_id,
            "proxmox_vmid": self.proxmox_vmid,
            "vm_name": self.vm_name,
            "vm_ip": self.vm_ip,
            "status": self.status,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "destroyed_at": self.destroyed_at.isoformat()
            if self.destroyed_at
            else None,
            "error_msg": self.error_msg,
            "time_remaining": self.time_remaining(),
        }


class WGPeer(db.Model):
    __tablename__ = "vmforge_wg_peers"

    id = db.Column(db.Integer, primary_key=True)
    vm_instance_id = db.Column(
        db.Integer, db.ForeignKey("vmforge_instances.id")
    )
    user_id = db.Column(db.Integer, nullable=False)
    challenge_id = db.Column(db.Integer, nullable=False)
    client_pubkey = db.Column(db.String(64), nullable=False)
    client_ip = db.Column(db.String(64), nullable=False)
    allocated_at = db.Column(db.DateTime, default=datetime.utcnow)
    released_at = db.Column(db.DateTime)
    is_active = db.Column(db.Boolean, default=True)


class ChallengeVMConfig(db.Model):
    __tablename__ = "vmforge_challenge_configs"

    id = db.Column(db.Integer, primary_key=True)
    challenge_id = db.Column(
        db.Integer, db.ForeignKey("challenges.id"), unique=True, nullable=False
    )
    template_vmid = db.Column(db.Integer, nullable=False)
    cpu_cores = db.Column(db.Integer, default=2)
    ram_mb = db.Column(db.Integer, default=2048)
    disk_gb = db.Column(db.Integer, default=20)
    ttl_seconds = db.Column(db.Integer, default=3600)
    cloud_init_script = db.Column(db.Text)  # optional bash script
    wg_allowed_ips_extra = db.Column(db.String(256))  # extra CIDRs beyond VM IP

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "challenge_id": self.challenge_id,
            "template_vmid": self.template_vmid,
            "cpu_cores": self.cpu_cores,
            "ram_mb": self.ram_mb,
            "disk_gb": self.disk_gb,
            "ttl_seconds": self.ttl_seconds,
            "cloud_init_script": self.cloud_init_script,
            "wg_allowed_ips_extra": self.wg_allowed_ips_extra,
        }


class WGIPAllocation(db.Model):
    """Backing table for the WireGuard IP pool (see wireguard/ip_pool.py)."""

    __tablename__ = "vmforge_wg_ip_allocations"

    id = db.Column(db.Integer, primary_key=True)
    ip = db.Column(db.String(64), nullable=False, unique=True)
    is_active = db.Column(db.Boolean, default=False, nullable=False, index=True)
    user_id = db.Column(db.Integer)
    challenge_id = db.Column(db.Integer)
    allocated_at = db.Column(db.DateTime)


class VMIPAllocation(db.Model):
    """Static IP pool for challenge VMs (used on networks without DHCP)."""

    __tablename__ = "vmforge_vm_ip_allocations"

    id = db.Column(db.Integer, primary_key=True)
    ip = db.Column(db.String(64), nullable=False, unique=True)
    is_active = db.Column(db.Boolean, default=False, nullable=False, index=True)
    user_id = db.Column(db.Integer)
    challenge_id = db.Column(db.Integer)
    allocated_at = db.Column(db.DateTime)


class WGClientConfig(db.Model):
    """Cached per-instance WireGuard client config (incl. private key) + QR.

    Written once by the async provisioner so /status and the download endpoints
    can return the config without regenerating the client private key.
    """

    __tablename__ = "vmforge_wg_client_configs"

    id = db.Column(db.Integer, primary_key=True)
    vm_instance_id = db.Column(db.Integer, index=True)
    config_text = db.Column(db.Text)
    qr_b64 = db.Column(db.Text)
    client_ip = db.Column(db.String(64))
    vm_ip = db.Column(db.String(64))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class UserWGConfig(db.Model):
    """ONE persistent WireGuard config per user (HackTheBox-style VPN).

    Created once; reused across every challenge. AllowedIPs routes the whole
    challenge subnet so the same config reaches whatever VM the user starts.
    """

    __tablename__ = "vmforge_user_wg_configs"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, nullable=False, unique=True, index=True)
    client_privkey = db.Column(db.Text)
    client_pubkey = db.Column(db.String(64))
    client_ip = db.Column(db.String(64))
    config_text = db.Column(db.Text)
    qr_b64 = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
