"""Terraform provisioner stub (Phase 2).

Intended implementation:
  * Render a ``.tfvars`` file from the challenge VM config (template, cpu, ram,
    cloud-init).
  * Run ``terraform apply -auto-approve -var-file=<generated>.tfvars`` in a
    per-instance working directory with isolated state (local or S3 backend).
  * Parse ``terraform output -json`` to obtain the VM's IP address.
  * On teardown, run ``terraform destroy -auto-approve`` against the same state.

Only the interface is defined here; every method raises NotImplementedError.
"""

from __future__ import annotations

from .base import BaseProvisioner


class TerraformProvisioner(BaseProvisioner):
    def __init__(self, workdir: str = "/tmp/ctfd-vmforge-tf", **kwargs):
        self.workdir = workdir
        self.kwargs = kwargs

    def clone_template(self, template_vmid: int, new_vm_name: str, pool: str) -> int:
        raise NotImplementedError("TerraformProvisioner.clone_template (Phase 2)")

    def configure_vm(self, vmid: int, cpu: int, memory_mb: int, cloud_init: dict) -> None:
        raise NotImplementedError("TerraformProvisioner.configure_vm (Phase 2)")

    def start_vm(self, vmid: int) -> None:
        raise NotImplementedError("TerraformProvisioner.start_vm (Phase 2)")

    def get_vm_ip(self, vmid: int, timeout: int = 120) -> str:
        raise NotImplementedError("TerraformProvisioner.get_vm_ip (Phase 2)")

    def stop_vm(self, vmid: int) -> None:
        raise NotImplementedError("TerraformProvisioner.stop_vm (Phase 2)")

    def delete_vm(self, vmid: int) -> None:
        raise NotImplementedError("TerraformProvisioner.delete_vm (Phase 2)")

    def get_vm_status(self, vmid: int) -> dict:
        raise NotImplementedError("TerraformProvisioner.get_vm_status (Phase 2)")
