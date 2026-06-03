# ctfd-vmforge

A [CTFd](https://github.com/CTFd/CTFd) plugin that gives every player their **own
on‑demand challenge VM on Proxmox VE**, reachable through a **per‑user WireGuard
VPN** — a Proxmox‑native answer to [CTFd‑Whale](https://github.com/frankli0324/ctfd-whale)
(which targets Docker/Kubernetes).

When a player clicks **Start Challenge VM**, the plugin clones a VM from a template
on Proxmox, waits for it to get an IP, and the player attacks it over WireGuard.
On **solve** or **TTL expiry** the VM is destroyed automatically.

> Battle‑tested live: ran a 25‑person CTF (VulnHub *Mr‑Robot* per‑user clones).

---

## Features

- **Per‑user challenge VMs** — linked clones from a Proxmox template (instant, copy‑on‑write).
- **Per‑user WireGuard VPN** — one config per user, downloaded once, works for every
  challenge (HackTheBox‑style). Or switch to per‑VM scoped configs if you prefer.
- **Two IP‑discovery modes:**
  - `agent` — cloud‑init sets a static IP and the QEMU guest agent reports it.
  - `dhcp-lease` — no agent needed; the VM DHCPs and the plugin reads the lease by MAC
    (great for arbitrary VulnHub/Windows images that you can't modify).
- **Async provisioning** — `Start` returns instantly; cloning/booting happens in the
  background and the UI polls until ready. Many simultaneous starts never block the site.
- **One VM per contestant** across all challenges (DB‑enforced).
- **Auto‑teardown** on solve, manual stop, or TTL — frees the VM, IP, and resources.
- **Admin UI** — hypervisor CRUD, "test connection", and a live VM dashboard.
- **No CTFd core modifications** — drop‑in plugin, all config via the admin panel.
- Secrets (Proxmox token, WG server private key) are **Fernet‑encrypted** at rest.

Targets **CTFd 3.8.x**, **Python 3.11+**, **Proxmox VE 8/9**.

---

## How it works

```
                 player                       CTFd host VM (this plugin runs here)
              ┌──────────┐   WireGuard UDP   ┌───────────────────────────────────┐
              │ wg client│──────────────────▶│ wg0  ─┐                            │
              └──────────┘                   │       │ routes to challenge subnet │
                                             │   Proxmox API (clone/start/destroy)│
                                             └───────┬────────────────────────────┘
                                                     ▼
                              ┌──────────────────────────────────────────┐
                              │ Proxmox VE — clones challenge VM from a   │
                              │ template onto an isolated challenge bridge│
                              └──────────────────────────────────────────┘
```

The plugin talks to Proxmox via the `proxmoxer` REST client (API‑token auth). Challenge
VMs live on a dedicated bridge/subnet; the WireGuard host routes players to them. See
[INSTALL.md](INSTALL.md) for the full topology and setup.

---

## Quick start

1. **Install the plugin**
   ```bash
   cd /opt/CTFd/CTFd/plugins
   git clone https://github.com/Boreas37/ctfd-vmforge-plugin.git ctfd_vmforge
   pip install -r ctfd_vmforge/requirements.txt
   # restart CTFd
   ```
   > The directory **must** be importable as `ctfd_vmforge` (underscores).

2. **Prepare Proxmox** — an API token, a challenge VM **template**, a WireGuard server,
   and (for `dhcp-lease` mode) a DHCP server on the challenge subnet. Full walkthrough in
   [INSTALL.md](INSTALL.md).

3. **Configure** in CTFd (admin → plugin config / `Configs`): WireGuard server keys +
   endpoint, the hypervisor (host, API token, node), IP‑discovery mode, and the client
   AllowedIPs (challenge subnet). Config keys are listed in
   [`config.py`](ctfd_vmforge/config.py).

4. **Create a challenge** of type **`vm_challenge`**, point it at your template VMID, set
   CPU/RAM/TTL, and add the flag.

Players then open the challenge → **Start Challenge VM** → download their VPN config →
connect → attack → submit the flag.

---

## Configuration keys

All live in CTFd's `Configs` table (prefix `VMFORGE_`), editable from the admin panel:

| Key | Meaning |
|---|---|
| `WG_INTERFACE` / `WG_CONFIG_PATH` | server interface + config file (e.g. `wg0`, `/etc/wireguard/wg0.conf`) |
| `WG_SERVER_ENDPOINT` | public `host:port` advertised to clients |
| `WG_SERVER_PUBKEY` / `WG_SERVER_PRIVKEY` | server keys (privkey stored Fernet‑encrypted) |
| `WG_SUBNET` | pool for client tunnel IPs (e.g. `10.13.13.0/24`) |
| `WG_CLIENT_ALLOWEDIPS` | what the client routes through the tunnel = your challenge subnet |
| `VM_POOL` | Proxmox pool for challenge VMs |
| `VM_IP_DISCOVERY` | `agent` or `dhcp-lease` |
| `VM_DHCP_LEASE_FILE` | dnsmasq lease file (for `dhcp-lease` mode) |
| `VM_NET_SUBNET` / `VM_NET_GATEWAY` / `VM_NET_RANGE` | static‑IP allocation (for `agent` mode) |
| `VM_CLONE_FULL` | `1` = full clone, default `0` = linked clone |
| `DEFAULT_TTL` | default VM lifetime (seconds) |

Hypervisor connection details (host, API token, node) are stored as a `HypervisorConfig`
row via the admin UI, not in config files.

---

## Adding more challenges

For each challenge VM image, in short: put it on the **challenge bridge**, make sure the
guest **uses DHCP** (for `dhcp-lease` mode) with an **`e1000`** NIC, **strip the
`persistent-net` udev rule** from the template (the #1 thing that breaks cloning of old
Linux/VulnHub images), convert it to a **Proxmox template**, then create the CTFd
`vm_challenge` + flag. The full, copy‑pasteable recipe (including the `virt-customize`
fix and EFI handling) is in [INSTALL.md](INSTALL.md#adding-a-challenge-vm).

---

## Roadmap / not yet done

- Per‑user network isolation option (firewall so a VPN user only reaches their own VM).
- `TerraformProvisioner` / `LibvirtProvisioner` (interfaces are stubbed in `provisioners/`).
- A verified test suite for the async / per‑user‑WireGuard paths.

## License

MIT — see [LICENSE](LICENSE).

> This plugin spawns and destroys VMs and edits a WireGuard config via the account running
> CTFd. Review the code and run it in an environment you control. No warranty.
