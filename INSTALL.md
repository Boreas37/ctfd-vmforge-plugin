# Installation & Setup

This plugin spawns VMs on Proxmox and routes players to them over WireGuard, so it needs
some one‑time infrastructure prep. This guide walks through a working setup. Adapt the
IPs/subnets to your environment.

## Reference topology

A single **CTFd host** (bare metal or a VM) runs CTFd + this plugin + the WireGuard server,
and acts as the router/DHCP for an **isolated challenge subnet**. Challenge VMs are cloned
onto that subnet.

```
Internet ── public IP ──┐
                        │  (UDP 51820 → WG,  TCP 443/80 → CTFd)
                  ┌─────┴───────────── CTFd host ─────────────────────┐
                  │ CTFd :8000   WireGuard wg0 (10.13.13.0/24)        │
                  │ this plugin  dnsmasq (DHCP for challenge subnet)  │
                  │ NIC on challenge bridge = 10.20.20.1 (gateway)    │
                  └──────────────────────┬───────────────────────────┘
                                         │ challenge bridge (isolated, e.g. vmbr2)
                          ┌──────────────┴───────────────┐
                          │  challenge VM clones          │
                          │  10.20.20.50–200 (via DHCP)   │
                          └───────────────────────────────┘
```

The CTFd host can be the Proxmox node itself or a dedicated VM on it. If it's a VM, give it
a NIC on the (isolated) challenge bridge and make that interface the subnet gateway.

---

## 1. Proxmox API token

```bash
pveum user add ctfd@pve
pveum user token add ctfd@pve ctfd-token --privsep=1        # note the printed secret (shown once)
# grant rights on a pool + storage (or Administrator for a lab)
pveum pool add ctf-challenges
pveum aclmod /pool/ctf-challenges --roles PVEVMAdmin --tokens 'ctfd@pve!ctfd-token'
pveum aclmod /storage/local-lvm  --roles PVEDatastoreUser --tokens 'ctfd@pve!ctfd-token'
```

You'll enter `host`, `user` (`ctfd@pve`), `token_name`, `token_value`, and `node` in the
CTFd admin UI. The plugin strips any scheme, so `host` may be `1.2.3.4`, `1.2.3.4:8006`, or
`https://1.2.3.4:8006`.

## 2. Isolated challenge bridge

Create a bridge with **no ports and no host IP** (pure L2), e.g. `vmbr2`. Give the **CTFd
host** an address on it (`10.20.20.1/24`) — it's the gateway/DHCP/router for challenge VMs.
Enable forwarding on the CTFd host: `sysctl -w net.ipv4.ip_forward=1` (persist it).

## 3. WireGuard server (on the CTFd host)

```bash
apt install -y wireguard
cd /etc/wireguard
umask 077
wg genkey | tee server_private.key | wg pubkey > server_public.key
cat > wg0.conf <<EOF
[Interface]
Address = 10.13.13.1/24
ListenPort = 51820
PrivateKey = $(cat server_private.key)
# peers are managed by the plugin
EOF
systemctl enable --now wg-quick@wg0
```
Expose UDP `51820` publicly (port‑forward/NAT to the CTFd host). The account running CTFd
must be able to run `wg` and write `wg0.conf`.

## 4. DHCP for the challenge subnet (for `dhcp-lease` mode)

Run a DHCP‑only dnsmasq on the CTFd host's challenge‑bridge interface:
```ini
# /etc/dnsmasq.d/challenge.conf
port=0
interface=<challenge-iface>          # the host NIC on vmbr2
bind-interfaces
dhcp-range=10.20.20.50,10.20.20.200,1h
dhcp-option=3,10.20.20.1
dhcp-authoritative
dhcp-leasefile=/var/lib/misc/dnsmasq.leases
```
`systemctl enable --now dnsmasq`. (Skip this if you use `agent` mode with cloud‑init static IPs.)

## 5. A challenge VM template

You need at least one Proxmox **template** for the plugin to clone. Two supported styles:

- **`agent` mode** — an Ubuntu/Debian **cloud‑init** template with `qemu-guest-agent`
  installed. The plugin sets a static IP via cloud‑init and reads it back via the agent.
- **`dhcp-lease` mode** — any image that **DHCPs** (VulnHub boxes, Windows, etc.). No agent
  or cloud‑init required. See "Adding a challenge VM" below.

## 6. Install + configure the plugin

```bash
cd /opt/CTFd/CTFd/plugins
git clone https://github.com/Boreas37/ctfd-vmforge-plugin.git ctfd_vmforge
pip install -r ctfd_vmforge/requirements.txt
# restart CTFd
```
Then in the admin panel set the config keys (see the table in [README](README.md)):
WireGuard server keys/endpoint, `WG_SUBNET`, `WG_CLIENT_ALLOWEDIPS` = your challenge subnet
(`10.20.20.0/24`), `VM_IP_DISCOVERY`, `VM_POOL`, add the hypervisor, etc. Create a challenge
of type **`vm_challenge`**.

---

## Adding a challenge VM

Recipe used for a VulnHub box (run on the Proxmox node; `<ID>` is a new VMID):

```bash
# 1) import the image (OVA = tar of .ovf + .vmdk; use `unar` for RAR archives)
wget <url> -O box.ova && tar -xf box.ova -C box/
qm importovf <ID> box/*.ovf local-lvm --format qcow2

# 2) hardware: attach to the CHALLENGE bridge, e1000 NIC (most compatible), agent on
qm set <ID> --net0 e1000,bridge=vmbr2 --memory 2048 --agent enabled=1
#   EFI images also need:  --bios ovmf --efidisk0 local-lvm:0,efitype=4m,pre-enrolled-keys=0

# 3) boot once; confirm it gets a DHCP lease and grab the flag through the WG host
qm start <ID>
grep -i "<MAC>" /var/lib/misc/dnsmasq.leases      # MAC from `qm config <ID>`
curl http://<leased-ip>/...                        # note the flag

# 4) make it a template, then FIX the persistent-net rule offline (CRITICAL for old Linux):
qm stop <ID> && qm template <ID>
lvchange -prw pve/base-<ID>-disk-0
LIBGUESTFS_BACKEND=direct virt-customize -a /dev/pve/base-<ID>-disk-0 \
  --run-command 'rm -f /etc/udev/rules.d/70-persistent-net.rules' \
  --run-command 'true > /etc/udev/rules.d/75-persistent-net-generator.rules'
lvchange -pr pve/base-<ID>-disk-0
```

> **Why step 4 matters:** old Linux pins `eth0` to the template's MAC via
> `70-persistent-net.rules` *and regenerates it on boot*. Clones get a new MAC → the NIC
> becomes `eth1` (no config) → **no DHCP**. Stripping both rules makes any clone DHCP on
> `eth0`. This is the single most common "DHCP is on but the clone gets no IP" cause.

Finally create the CTFd challenge: a `vm_challenge` with `ChallengeVMConfig.template_vmid =
<ID>`, your CPU/RAM/TTL, and a static `Flag` (the value from step 3).

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Clone boots but gets no IP | persistent‑net rule not stripped (step 4); or NIC is `virtio` without a guest driver → use `e1000`. |
| Clone won't boot | EFI image without `--bios ovmf --efidisk0`. |
| `get_vm_ip` times out (`agent` mode) | `qemu-guest-agent` not installed/running in the template. |
| Plugin can't reach Proxmox | the CTFd host can't reach the API host:port (firewall); fix routing or point the hypervisor `host` at a reachable address. |
| WG handshake but no traffic to VM | check `ip_forward`, the host's route to the challenge subnet, and `WG_CLIENT_ALLOWEDIPS`. |
| Challenge modal/widget blank | the plugin dir must be `ctfd_vmforge` (underscores) so templates/assets resolve. |
| Site hangs during Start | ensure CTFd runs with threaded workers (e.g. `gunicorn -k gthread --threads 16`). |
