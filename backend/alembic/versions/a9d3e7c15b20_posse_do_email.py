"""Prova de posse do e-mail da conta (ADR 0044)

`user.email_verified_at`: anulável. As contas que já existem recebem a data de
criação, para ninguém perder o acesso aos convites no deploy; a exigência vale para
as contas novas.

Upgrade idempotente (o DDL do SQLite não é transacional).

Revision ID: a9d3e7c15b20
Revises: f4b8d2c6a1e3
Create Date: 2026-12-22
"""
from alembic import op
import sqlalchemy as sa

revision = 'a9d3e7c15b20'
down_revision = 'f4b8d2c6a1e3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    colunas = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("user")}
    if "email_verified_at" not in colunas:
        op.add_column("user", sa.Column("email_verified_at", sa.DateTime(), nullable=True))
        op.execute('UPDATE "user" SET email_verified_at = created_at')


def downgrade() -> None:
    with op.batch_alter_table("user") as lote:
        lote.drop_column("email_verified_at")
