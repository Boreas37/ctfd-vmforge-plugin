"""ctfd-vmforge initial schema.

The plugin creates its tables via ``db.create_all()`` on load, so this Alembic
revision is primarily for deployments that manage schema strictly through
migrations.  It is a no-op-safe creation of the five plugin tables.

Revision ID: pw_0001_initial
Revises: (head at install time)
"""

import sqlalchemy as sa
from alembic import op

revision = "pw_0001_initial"
down_revision = None
branch_labels = ("ctfd_vmforge",)
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())

    if "vmforge_hypervisors" not in existing:
        op.create_table(
            "vmforge_hypervisors",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(128), nullable=False, unique=True),
            sa.Column("host", sa.String(256), nullable=False),
            sa.Column("user", sa.String(128), nullable=False),
            sa.Column("token_name", sa.String(128), nullable=False),
            sa.Column("token_value_enc", sa.Text(), nullable=False),
            sa.Column("node", sa.String(64), nullable=False),
            sa.Column("verify_ssl", sa.Boolean(), default=False),
            sa.Column("created_at", sa.DateTime()),
        )

    if "vmforge_instances" not in existing:
        op.create_table(
            "vmforge_instances",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("challenge_id", sa.Integer(), sa.ForeignKey("challenges.id"), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("hypervisor_config_id", sa.Integer(), sa.ForeignKey("vmforge_hypervisors.id")),
            sa.Column("proxmox_vmid", sa.Integer()),
            sa.Column("vm_name", sa.String(128)),
            sa.Column("vm_ip", sa.String(64)),
            sa.Column("status", sa.String(32), default="pending"),
            sa.Column("started_at", sa.DateTime()),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("destroyed_at", sa.DateTime()),
            sa.Column("error_msg", sa.Text()),
            sa.UniqueConstraint("user_id", "challenge_id", "status", name="uq_one_running_vm_per_user_challenge"),
        )

    if "vmforge_wg_peers" not in existing:
        op.create_table(
            "vmforge_wg_peers",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("vm_instance_id", sa.Integer(), sa.ForeignKey("vmforge_instances.id")),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("challenge_id", sa.Integer(), nullable=False),
            sa.Column("client_pubkey", sa.String(64), nullable=False),
            sa.Column("client_ip", sa.String(64), nullable=False),
            sa.Column("allocated_at", sa.DateTime()),
            sa.Column("released_at", sa.DateTime()),
            sa.Column("is_active", sa.Boolean(), default=True),
        )

    if "vmforge_challenge_configs" not in existing:
        op.create_table(
            "vmforge_challenge_configs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("challenge_id", sa.Integer(), sa.ForeignKey("challenges.id"), unique=True, nullable=False),
            sa.Column("template_vmid", sa.Integer(), nullable=False),
            sa.Column("cpu_cores", sa.Integer(), default=2),
            sa.Column("ram_mb", sa.Integer(), default=2048),
            sa.Column("disk_gb", sa.Integer(), default=20),
            sa.Column("ttl_seconds", sa.Integer(), default=3600),
            sa.Column("cloud_init_script", sa.Text()),
            sa.Column("wg_allowed_ips_extra", sa.String(256)),
        )

    if "vmforge_wg_ip_allocations" not in existing:
        op.create_table(
            "vmforge_wg_ip_allocations",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("ip", sa.String(64), nullable=False, unique=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, default=False, index=True),
            sa.Column("user_id", sa.Integer()),
            sa.Column("challenge_id", sa.Integer()),
            sa.Column("allocated_at", sa.DateTime()),
        )


def downgrade():
    for table in (
        "vmforge_wg_ip_allocations",
        "vmforge_challenge_configs",
        "vmforge_wg_peers",
        "vmforge_instances",
        "vmforge_hypervisors",
    ):
        op.drop_table(table)
