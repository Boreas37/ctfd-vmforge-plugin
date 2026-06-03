"""Abstract provisioner interface.

Concrete provisioners (Proxmox, Terraform, libvirt, ...) implement this
interface so the rest of the plugin is hypervisor-agnostic.
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class BaseProvisioner(ABC):
    @abstractmethod
    def clone_template(self, template_vmid: int, new_vm_name: str, pool: str) -> int:
        """Clone ``template_vmid`` into a new VM and return the new VMID."""

    @abstractmethod
    def configure_vm(self, vmid: int, cpu: int, memory_mb: int, cloud_init: dict) -> None:
        """Apply CPU/RAM/cloud-init config to ``vmid``."""

    @abstractmethod
    def start_vm(self, vmid: int) -> None:
        """Power on ``vmid``."""

    @abstractmethod
    def get_vm_ip(self, vmid: int, timeout: int = 120) -> str:
        """Poll the guest agent until an IP appears. Raise ``TimeoutError``."""

    @abstractmethod
    def stop_vm(self, vmid: int) -> None:
        """Power off ``vmid``."""

    @abstractmethod
    def delete_vm(self, vmid: int) -> None:
        """Destroy ``vmid`` and purge its disks."""

    @abstractmethod
    def get_vm_status(self, vmid: int) -> dict:
        """Return a status dict for ``vmid``."""
