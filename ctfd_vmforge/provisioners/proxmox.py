"""Proxmox VE provisioner built on top of ``proxmoxer``."""

from __future__ import annotations

import logging
import re
import time

try:  # proxmoxer is a hard runtime dep but keep import resilient for tooling
    from proxmoxer import ProxmoxAPI
except Exception:  # pragma: no cover - exercised only when dep missing
    ProxmoxAPI = None  # type: ignore

from .base import BaseProvisioner

log = logging.getLogger("ctfd_vmforge.proxmox")

CLONE_TIMEOUT = 300  # 5 minutes
TASK_POLL_INTERVAL = 3
IP_POLL_INTERVAL = 5


class ProxmoxProvisioner(BaseProvisioner):
    def __init__(
        self,
        host: str,
        user: str,
        token_name: str,
        token_value: str,
        node: str,
        verify_ssl: bool = False,
    ):
        if ProxmoxAPI is None:  # pragma: no cover
            raise RuntimeError("proxmoxer is not installed")
        self.node = node
        # proxmoxer wants a bare host[:port] Ã¢ÂÂ strip any scheme/path so a stored
        # value like "https://host:8006" doesn't break URL parsing.
        host = re.sub(r"^https?://", "", (host or "").strip()).rstrip("/")
        host = host.split("/")[0]
        self.prox = ProxmoxAPI(
            host,
            user=user,
            token_name=token_name,
            token_value=token_value,
            verify_ssl=verify_ssl,
        )

    # -- helpers ---------------------------------------------------------
    def _node(self):
        return self.prox.nodes(self.node)

    def next_vmid(self) -> int:
        """Return a free VMID from the cluster."""
        return int(self.prox.cluster.nextid.get())

    def _wait_for_task(self, upid: str, timeout: int = CLONE_TIMEOUT) -> None:
        """Poll a Proxmox task UPID until it finishes, raising on failure."""
        deadline = time.monotonic() + timeout
        while True:
            status = self._node().tasks(upid).status.get()
            if status.get("status") == "stopped":
                if status.get("exitstatus") == "OK":
                    return
                raise RuntimeError(
                    f"Proxmox task {upid} failed: {status.get('exitstatus')}"
                )
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Proxmox task {upid} timed out after {timeout}s")
            time.sleep(TASK_POLL_INTERVAL)

    # -- BaseProvisioner -------------------------------------------------
    def _clone_full(self) -> int:
        """1 = full clone, 0 = linked clone (instant, CoW). Default linked."""
        try:
            from .. import config as cfg

            return 1 if str(cfg.get("VM_CLONE_FULL") or "0") in ("1", "true", "True") else 0
        except Exception:
            return 0

    def clone_template(self, template_vmid: int, new_vm_name: str, pool: str) -> int:
        newid = self.next_vmid()
        params = {
            "newid": newid,
            "name": new_vm_name,
            "full": self._clone_full(),
        }
        if pool:
            params["pool"] = pool
        upid = self._node().qemu(template_vmid).clone.post(**params)
        # Linked clones return a quick task; full clones take longer. Wait either way.
        if isinstance(upid, str) and upid.startswith("UPID"):
            self._wait_for_task(upid)
        return newid

    def configure_vm(self, vmid: int, cpu: int, memory_mb: int, cloud_init: dict) -> None:
        params = {"cores": cpu, "memory": memory_mb}
        cloud_init = cloud_init or {}
        for key in ("ciuser", "cipassword", "sshkeys", "cicustom", "ipconfig0"):
            if cloud_init.get(key) is not None:
                params[key] = cloud_init[key]
        # Free-form user-data script passed as cicustom blob if provided.
        if cloud_init.get("userdata") and "cicustom" not in params:
            params["cicustom"] = cloud_init["userdata"]
        self._node().qemu(vmid).config.post(**params)

    def start_vm(self, vmid: int) -> None:
        self._node().qemu(vmid).status.start.post()

    def _ip_discovery(self):
        """Return (mode, lease_file) from plugin config; default to agent mode."""
        try:
            from .. import config as cfg

            mode = cfg.get("VM_IP_DISCOVERY") or "agent"
            lease = cfg.get("VM_DHCP_LEASE_FILE") or "/var/lib/misc/dnsmasq.leases"
            return mode, lease
        except Exception:
            return "agent", "/var/lib/misc/dnsmasq.leases"

    def get_vm_mac(self, vmid: int):
        cfg = self._node().qemu(vmid).config.get()
        net0 = str(cfg.get("net0", ""))
        m = re.search(r"([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})", net0)
        return m.group(1).lower() if m else None

    def _lookup_lease(self, lease_file, mac):
        if not mac:
            return None
        try:
            with open(lease_file) as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) >= 3 and parts[1].lower() == mac:
                        return parts[2]
        except FileNotFoundError:
            pass
        return None

    def get_vm_ip(self, vmid: int, timeout: int = 200) -> str:
        mode, lease_file = self._ip_discovery()
        deadline = time.monotonic() + timeout
        mac = None
        if mode == "dhcp-lease":
            mac = self.get_vm_mac(vmid)
        while True:
            if mode == "dhcp-lease":
                ip = self._lookup_lease(lease_file, mac)
            else:
                ip = self._try_get_ip(vmid)
            if ip:
                return ip
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Timed out waiting for IP on VM {vmid} (mode={mode})"
                )
            time.sleep(IP_POLL_INTERVAL)

    def _try_get_ip(self, vmid: int):
        try:
            resp = (
                self._node()
                .qemu(vmid)
                .agent("network-get-interfaces")
                .get()
            )
        except Exception as e:  # agent not ready yet
            log.debug("guest agent not ready for vm %s: %s", vmid, e)
            return None
        for iface in resp.get("result", []) or []:
            name = (iface.get("name") or "").lower()
            if name in ("lo", "loopback"):
                continue
            for addr in iface.get("ip-addresses", []) or []:
                if addr.get("ip-address-type") != "ipv4":
                    continue
                ip = addr.get("ip-address")
                if ip and not ip.startswith("127.") and ip != "127.0.0.1":
                    return ip
        return None

    def stop_vm(self, vmid: int) -> None:
        self._node().qemu(vmid).status.stop.post()

    def delete_vm(self, vmid: int) -> None:
        # Stop first, wait until stopped, then purge.
        try:
            self.stop_vm(vmid)
        except Exception as e:  # already stopped is fine
            log.debug("stop before delete failed for vm %s: %s", vmid, e)
        deadline = time.monotonic() + 60
        while True:
            try:
                status = self.get_vm_status(vmid)
            except Exception:
                break
            if status.get("status") == "stopped":
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(TASK_POLL_INTERVAL)
        self._node().qemu(vmid).delete(
            purge=1, **{"destroy-unreferenced-disks": 1}
        )

    def get_vm_status(self, vmid: int) -> dict:
        return self._node().qemu(vmid).status.current.get()

    def test_connection(self) -> None:
        """Raise on failure; used by the admin 'test' endpoint."""
        self.prox.nodes.get()
