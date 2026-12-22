"""A migração da posse do e-mail (ADR 0044) contra um banco povoado: a conta que já
existe entra como provada; a que nasce depois, não."""
import sqlalchemy as sa

from tests.test_migration_f4b8d2c6a1e3 import _upgrade, url_descartavel  # noqa: F401


def _cria(conn, email: str) -> None:
    conn.execute(sa.text(
        'INSERT INTO "user" (name, email, is_active, password_hash, public_id, needs_onboarding, '
        "created_at, updated_at) VALUES ('Pessoa', :e, true, 'h', :e, false, "
        "'2026-09-01 12:00:00', '2026-09-01 12:00:00')"
    ), {"e": email})


def test_conta_existente_entra_provada_e_a_nova_nao(url_descartavel):  # noqa: F811
    _upgrade(url_descartavel, "f4b8d2c6a1e3")
    engine = sa.create_engine(url_descartavel)
    try:
        with engine.begin() as conn:
            _cria(conn, "antiga@example.com")
        _upgrade(url_descartavel, "a9d3e7c15b20")
        with engine.begin() as conn:
            _cria(conn, "nova@example.com")
            provas = dict(conn.execute(sa.text('SELECT email, email_verified_at FROM "user"')).all())
    finally:
        engine.dispose()
    assert str(provas["antiga@example.com"]).startswith("2026-09-01 12:00:00")
    assert provas["nova@example.com"] is None
