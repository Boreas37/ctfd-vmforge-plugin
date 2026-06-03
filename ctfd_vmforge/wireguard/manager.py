"""WireGuard peer lifecycle management.

Generates client keypairs, allocates an IP from :class:`IPPool`, writes peer
blocks to the server config file (under an ``fcntl`` lock), hot-reloads the
interface with ``wg``, and records peers in the ``WGPeer`` table.
"""

from __future__ import annotations

import base64
import fcntl
import io
import logging
import os
import subprocess
import tempfile
from datetime import datetime

from CTFd.models import db

from ..models import WGPeer, VMInstance
from .ip_pool import IPPool

log = logging.getLogger("ctfd_vmforge.wireguard")

PEER_BEGIN = "# >>> ctfd-vmforge peer {pubkey} >>>"
PEER_END = "# <<< ctfd-vmforge peer {pubkey} <<<"


def _genkey_subprocess():
    """Generate (private, public) via the wg binary. Raise on failure."""
    priv = subprocess.run(
        ["wg", "genkey"], capture_output=True, check=True
    ).stdout.strip()
    pub = subprocess.run(
        ["wg", "pubkey"], input=priv, capture_output=True, check=True
    ).stdout.strip()
    return priv.decode(), pub.decode()


def _genkey_cryptography():
    """Fallback keypair generation using X25519 (no wg binary required)."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives import serialization

    priv = X25519PrivateKey.generate()
    raw_priv = priv.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    raw_pub = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return (
        base64.b64encode(raw_priv).decode(),
        base64.b64encode(raw_pub).decode(),
    )


def generate_keypair():
    """Return (private_key, public_key); prefer wg, fall back to cryptography."""
    try:
        return _genkey_subprocess()
    except (FileNotFoundError, subprocess.CalledProcessError) as e:
        log.debug("wg binary unavailable (%s); using cryptography fallback", e)
        return _genkey_cryptography()


class WireGuardManager:
    def __init__(
        self,
        interface,
        server_private_key,
        server_public_key,
        server_endpoint,
        subnet,
        config_path,
    ):
        self.interface = interface
        self.server_private_key = server_private_key
        self.server_public_key = server_public_key
        self.server_endpoint = server_endpoint
        self.subnet = subnet
        self.config_path = config_path
        self.pool = IPPool(subnet)

    # -- file helpers ----------------------------------------------------
    def _peer_block(self, pubkey: str, client_ip: str, allowed_extra: str = "") -> str:
        allowed = f"{client_ip}/32"
        if allowed_extra:
            allowed = allowed + ", " + allowed_extra
        return (
            f"\n{PEER_BEGIN.format(pubkey=pubkey)}\n"
            f"[Peer]\n"
            f"PublicKey = {pubkey}\n"
            f"AllowedIPs = {allowed}\n"
            f"{PEER_END.format(pubkey=pubkey)}\n"
        )

    def _append_peer_block(self, block: str) -> None:
        # Ensure file exists.
        if not os.path.exists(self.config_path):
            open(self.config_path, "a").close()
        with open(self.config_path, "a+") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.write(block)
                fh.flush()
                os.fsync(fh.fileno())
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _remove_peer_block(self, pubkey: str) -> None:
        if not os.path.exists(self.config_path):
            return
        begin = PEER_BEGIN.format(pubkey=pubkey)
        end = PEER_END.format(pubkey=pubkey)
        with open(self.config_path, "r+") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                lines = fh.readlines()
                out = []
                skipping = False
                for line in lines:
                    if line.strip() == begin:
                        skipping = True
                        continue
                    if line.strip() == end:
                        skipping = False
                        continue
                    if not skipping:
                        out.append(line)
                # Trim trailing blank lines duplication.
                fh.seek(0)
                fh.truncate()
                fh.writelines(out)
                fh.flush()
                os.fsync(fh.fileno())
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _hot_add(self, pubkey: str, client_ip: str, allowed_extra: str = "") -> None:
        """Hot-add the peer to the live interface (best effort)."""
        allowed = f"{client_ip}/32"
        if allowed_extra:
            allowed = allowed + "," + allowed_extra.replace(" ", "")
        try:
            subprocess.run(
                ["wg", "set", self.interface, "peer", pubkey, "allowed-ips", allowed],
                check=True,
                capture_output=True,
            )
        except (FileNotFoundError, subprocess.CalledProcessError) as e:
            log.debug("hot-add peer failed (non-fatal in test env): %s", e)

    def _hot_remove(self, pubkey: str) -> None:
        try:
            subprocess.run(
                ["wg", "set", self.interface, "peer", pubkey, "remove"],
                check=True,
                capture_output=True,
            )
        except (FileNotFoundError, subprocess.CalledProcessError) as e:
            log.debug("hot-remove peer failed (non-fatal in test env): %s", e)

    # -- public API ------------------------------------------------------
    def create_peer(
        self,
        user_id: int,
        challenge_id: int,
        vm_ip: str,
        vm_instance_id: int = None,
        allowed_extra: str = "",
    ) -> dict:
        priv, pub = generate_keypair()
        client_ip = self.pool.allocate(user_id, challenge_id)
        try:
            block = self._peer_block(pub, client_ip, allowed_extra)
            self._append_peer_block(block)
            self._hot_add(pub, client_ip, allowed_extra)
        except Exception:
            # Roll back the IP allocation if config write fails.
            self.pool.release(user_id, challenge_id)
            raise

        peer = WGPeer(
            vm_instance_id=vm_instance_id,
            user_id=user_id,
            challenge_id=challenge_id,
            client_pubkey=pub,
            client_ip=client_ip,
            is_active=True,
        )
        db.session.add(peer)
        db.session.commit()

        peer_data = {
            "client_private_key": priv,
            "client_public_key": pub,
            "client_ip": client_ip,
            "vm_ip": vm_ip,
            "server_public_key": self.server_public_key,
            "server_endpoint": self.server_endpoint,
            "allowed_extra": allowed_extra,
        }
        return peer_data

    def remove_peer(self, user_id: int, challenge_id: int) -> None:
        peers = (
            db.session.query(WGPeer)
            .filter(
                WGPeer.user_id == user_id,
                WGPeer.challenge_id == challenge_id,
                WGPeer.is_active.is_(True),
            )
            .all()
        )
        for peer in peers:
            self._hot_remove(peer.client_pubkey)
            self._remove_peer_block(peer.client_pubkey)
            peer.is_active = False
            peer.released_at = datetime.utcnow()
        db.session.commit()
        self.pool.release(user_id, challenge_id)

    def generate_client_config(self, peer_data: dict) -> str:
        # AllowedIPs is scoped to the VM IP only (NOT 0.0.0.0/0).
        vm_ip = peer_data.get("vm_ip") or ""
        allowed = f"{vm_ip}/32" if vm_ip else f"{peer_data['client_ip']}/32"
        extra = peer_data.get("allowed_extra")
        if extra:
            allowed = allowed + ", " + extra
        lines = [
            "[Interface]",
            f"PrivateKey = {peer_data['client_private_key']}",
            f"Address = {peer_data['client_ip']}/32",
            "",
            "[Peer]",
            f"PublicKey = {peer_data['server_public_key']}",
            f"Endpoint = {peer_data['server_endpoint']}",
            f"AllowedIPs = {allowed}",
            "PersistentKeepalive = 25",
        ]
        return "\n".join(lines) + "\n"

    # -- persistent per-user config (single config for ALL challenges) -------
    def ensure_user_config(self, user_id: int, allowed_cidrs: str):
        """Return the user's ONE persistent WG config, creating it once.

        The client config routes ``allowed_cidrs`` (the challenge subnet) so the
        same config reaches whatever VM the user starts. Idempotent.
        """
        from ..models import UserWGConfig
        from CTFd.models import db

        rec = UserWGConfig.query.filter_by(user_id=user_id).first()
        if rec and rec.config_text:
            return rec

        priv, pub = generate_keypair()
        # challenge_id=0 marks the user's persistent peer in the WG IP pool.
        client_ip = self.pool.allocate(user_id, 0)
        try:
            self._append_peer_block(self._peer_block(pub, client_ip))
            self._hot_add(pub, client_ip)
        except Exception:
            self.pool.release(user_id, 0)
            raise

        conf = self._user_client_config(priv, client_ip, allowed_cidrs)
        qr = self.generate_qr(conf)
        try:
            if rec is None:
                rec = UserWGConfig(user_id=user_id)
                db.session.add(rec)
            rec.client_privkey = priv
            rec.client_pubkey = pub
            rec.client_ip = client_ip
            rec.config_text = conf
            rec.qr_b64 = qr
            db.session.commit()
        except Exception:
            # lost a creation race — re-use the other writer's row
            db.session.rollback()
            rec = UserWGConfig.query.filter_by(user_id=user_id).first()
        return rec

    def _user_client_config(self, priv, client_ip, allowed_cidrs):
        lines = [
            "[Interface]",
            f"PrivateKey = {priv}",
            f"Address = {client_ip}/32",
            "",
            "[Peer]",
            f"PublicKey = {self.server_public_key}",
            f"Endpoint = {self.server_endpoint}",
            f"AllowedIPs = {allowed_cidrs}",
            "PersistentKeepalive = 25",
        ]
        return "\n".join(lines) + "\n"

    def generate_qr(self, config_str: str) -> str:
        """Return a base64-encoded PNG of the config QR code."""
        return base64.b64encode(self.generate_qr_png(config_str)).decode("ascii")

    def generate_qr_png(self, config_str: str) -> bytes:
        import qrcode

        img = qrcode.make(config_str)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
