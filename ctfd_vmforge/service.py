"""Shared factory + teardown helpers used by the API, scheduler, and solve hook."""

from __future__ import annotations

import logging
from datetime import datetime

from CTFd.models import db

from . import config as cfg
from .models import HypervisorConfig, VMInstance

log = logging.getLogger("ctfd_vmforge.service")


def get_hypervisor(hypervisor_config_id: int = None) -> HypervisorConfig:
    """Return the requested hypervisor, or the first configured one."""
    if hypervisor_config_id:
        hv = HypervisorConfig.query.get(hypervisor_config_id)
        if hv:
            return hv
    return HypervisorConfig.query.order_by(HypervisorConfig.id).first()


def get_provisioner(hypervisor_config_id: int = None):
    """Build a ProxmoxProvisioner from a stored HypervisorConfig."""
    from .provisioners.proxmox import ProxmoxProvisioner

    hv = get_hypervisor(hypervisor_config_id)
    if hv is None:
        raise RuntimeError("No hypervisor configured")
    token_value = cfg.decrypt_value(hv.token_value_enc)
    return ProxmoxProvisioner(
        host=hv.host,
        user=hv.user,
        token_name=hv.token_name,
        token_value=token_value,
        node=hv.node,
        verify_ssl=bool(hv.verify_ssl),
    )


def vm_static_networking_enabled() -> bool:
    return bool(cfg.get(cfg.VM_NET_GATEWAY))


def get_vm_ip_pool():
    """Return an IPPool backed by the challenge-VM allocation table, or None."""
    from .wireguard.ip_pool import IPPool
    from .models import VMIPAllocation

    subnet = cfg.get(cfg.VM_NET_SUBNET) or "10.0.0.0/24"
    return IPPool(subnet, model=VMIPAllocation)


def init_vm_ip_pool() -> int:
    """Populate the challenge-VM IP pool from VM_NET_RANGE if configured."""
    if not vm_static_networking_enabled():
        return 0
    ips = cfg.parse_ip_range(cfg.get(cfg.VM_NET_RANGE) or "")
    if not ips:
        return 0
    return get_vm_ip_pool().populate(ips=ips)


def allocate_vm_ip(user_id: int, challenge_id: int):
    """Allocate a static challenge-VM IP (returns 'ip/prefix,gw=...' ipconfig0 + ip)."""
    if not vm_static_networking_enabled():
        return None, None
    import ipaddress

    pool = get_vm_ip_pool()
    ip = pool.allocate(user_id, challenge_id)
    gw = cfg.get(cfg.VM_NET_GATEWAY)
    subnet = cfg.get(cfg.VM_NET_SUBNET) or "10.0.0.0/24"
    prefix = ipaddress.ip_network(subnet, strict=False).prefixlen
    ipconfig0 = "ip=%s/%d,gw=%s" % (ip, prefix, gw)
    return ip, ipconfig0


def release_vm_ip(user_id: int, challenge_id: int) -> None:
    if vm_static_networking_enabled():
        try:
            get_vm_ip_pool().release(user_id, challenge_id)
        except Exception as e:  # pragma: no cover
            log.debug("vm ip release failed: %s", e)


def get_wg_manager():
    """Build a WireGuardManager from plugin config."""
    from .wireguard.manager import WireGuardManager

    wc = cfg.WGConfig.load()
    return WireGuardManager(
        interface=wc.interface,
        server_private_key=wc.server_private_key,
        server_public_key=wc.server_public_key,
        server_endpoint=wc.server_endpoint,
        subnet=wc.subnet,
        config_path=wc.config_path,
    )


def get_user_wg(user_id: int):
    """Return the user's ONE persistent WireGuard config record (create once)."""
    wg = get_wg_manager()
    allowed = cfg.get("WG_CLIENT_ALLOWEDIPS") or "10.20.20.0/24"
    return wg.ensure_user_config(user_id, allowed)


def teardown_instance(instance: VMInstance) -> None:
    """Stop+delete the VM and mark destroyed.

    NOTE: the user's WireGuard peer is PERSISTENT (one config per user, reused
    across all challenges) so it is intentionally NOT removed here.
    Shared by the TTL job, the solve hook, and manual stop.
    """
    errors = []
    if instance.proxmox_vmid:
        try:
            provisioner = get_provisioner(instance.hypervisor_config_id)
            provisioner.stop_vm(instance.proxmox_vmid)
            provisioner.delete_vm(instance.proxmox_vmid)
        except Exception as e:
            log.error("VM teardown failed for instance %s: %s", instance.id, e)
            errors.append(str(e))

    # Release the static challenge-VM IP (no-op when DHCP is used).
    release_vm_ip(instance.user_id, instance.challenge_id)

    instance.status = "destroyed"
    instance.destroyed_at = datetime.utcnow()
    if errors:
        instance.error_msg = "; ".join(errors)
    db.session.commit()
