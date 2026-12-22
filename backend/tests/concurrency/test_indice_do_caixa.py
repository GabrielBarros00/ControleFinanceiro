"""O caixa do período é achado pelo índice da liquidação, não varrendo tudo."""
import os

import pytest
import sqlalchemy as sa

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgres"),
    reason="o plano de execução que importa é o do Postgres",
)


def test_consulta_do_caixa_usa_o_indice_de_liquidacao():
    engine = sa.create_engine(os.environ["TEST_DATABASE_URL"])
    try:
        with engine.connect() as conn:
            # Sem varredura sequencial na conta: numa tabela de teste, pequena, ela
            # ganharia de qualquer índice. O que se prova é que o índice SERVE.
            conn.execute(sa.text("SET enable_seqscan = off"))
            plano = "\n".join(conn.execute(sa.text(
                'EXPLAIN SELECT id FROM "transaction" WHERE credit_card_id IS NULL '
                "AND deleted_at IS NULL AND settled_at IS NOT NULL "
                "AND settled_at >= '2026-12-01' AND settled_at <= '2026-12-31'"
            )).scalars())
    finally:
        engine.dispose()
    assert "ix_transaction_liquidada" in plano, plano
