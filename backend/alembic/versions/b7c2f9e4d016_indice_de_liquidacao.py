"""Índice do que já foi liquidado fora do cartão, pela data

O caixa da visão global e dos relatórios pessoais busca as saídas do período por
`transaction.settled_at`. Sem índice, varria os lançamentos de TODOS os espaços, e a
tela de cada pessoa ficava mais lenta conforme os dados dos outros cresciam. Com um
milhão de lançamentos, a consulta foi de 92 ms para 0,1 ms.

PARCIAL, com os filtros fixos da consulta: compra no cartão vira caixa pela fatura.

Upgrade idempotente (o DDL do SQLite não é transacional).

Revision ID: b7c2f9e4d016
Revises: a9d3e7c15b20
Create Date: 2026-12-22
"""
from alembic import op
import sqlalchemy as sa

revision = 'b7c2f9e4d016'
down_revision = 'a9d3e7c15b20'
branch_labels = None
depends_on = None

NOME = 'ix_transaction_liquidada'
VIVA_FORA_DO_CARTAO = sa.text("deleted_at IS NULL AND credit_card_id IS NULL")


def _existe() -> bool:
    return NOME in {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("transaction")}


def upgrade() -> None:
    if not _existe():
        op.create_index(
            NOME, "transaction", ["settled_at"],
            sqlite_where=VIVA_FORA_DO_CARTAO, postgresql_where=VIVA_FORA_DO_CARTAO,
        )


def downgrade() -> None:
    if _existe():
        op.drop_index(NOME, table_name="transaction")
