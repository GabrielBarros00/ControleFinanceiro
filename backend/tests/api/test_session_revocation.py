"""Regressão: trocar/redefinir senha derruba as sessões e conta desativada não loga.

Antes destas correções o refresh token continuava valendo os 7 dias inteiros
depois da vítima trocar a senha (o ADR 0013 só cobria o logout), e o login
devolvia 200 + cookies para conta desativada — só as requisições SEGUINTES é
que davam 401.
"""
from datetime import datetime, timedelta, UTC

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.api.routes.auth import _password_fingerprint
from app.core.jwt import create_purpose_token
from app.core.security import get_password_hash
from app.main import app
from app.models.refresh_session import RefreshSession
from app.models.user import User

SENHA = "senha-antiga-123"


@pytest.fixture(name="client")
def client_fixture(override_get_session):
    return TestClient(app)


def _user(db: Session, email: str, **kwargs) -> User:
    user = User(name="Fulana", email=email, password_hash=get_password_hash(SENHA), **kwargs)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _login(client: TestClient, email: str) -> str:
    res = client.post("/api/v1/auth/login", json={"email": email, "password": SENHA})
    assert res.status_code == 200, res.text
    return client.cookies["refresh_token"]


def _refresh_com(token: str) -> int:
    outro = TestClient(app)
    outro.cookies.set("refresh_token", token)
    return outro.post("/api/v1/auth/refresh").status_code


# --- Conta desativada / excluída ------------------------------------------


def test_login_recusa_conta_desativada(client, db_session):
    _user(db_session, "inativa@example.com", is_active=False)
    res = client.post("/api/v1/auth/login", json={"email": "inativa@example.com", "password": SENHA})
    assert res.status_code == 401
    assert "access_token" not in res.cookies


def test_login_recusa_conta_excluida(client, db_session):
    _user(db_session, "excluida@example.com", deleted_at=datetime.now(UTC))
    res = client.post("/api/v1/auth/login", json={"email": "excluida@example.com", "password": SENHA})
    assert res.status_code == 401
    assert "access_token" not in res.cookies


def test_login_normal_continua_funcionando(client, db_session):
    _user(db_session, "ativa@example.com")
    res = client.post("/api/v1/auth/login", json={"email": "ativa@example.com", "password": SENHA})
    assert res.status_code == 200
    assert "access_token" in res.cookies


# --- Revogação de sessões -------------------------------------------------


def test_change_password_revoga_sessoes_antigas(client, db_session):
    _user(db_session, "troca@example.com")

    # Sessão de outro dispositivo (o "ladrão")
    ladrao = TestClient(app)
    ladrao.post("/api/v1/auth/login", json={"email": "troca@example.com", "password": SENHA})
    token_ladrao = ladrao.cookies["refresh_token"]

    _login(client, "troca@example.com")
    res = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": SENHA, "new_password": "senha-nova-456"},
    )
    assert res.status_code == 200

    assert _refresh_com(token_ladrao) == 401


def test_change_password_mantem_quem_trocou_logado(client, db_session):
    _user(db_session, "mantem@example.com")
    _login(client, "mantem@example.com")

    res = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": SENHA, "new_password": "senha-nova-456"},
    )
    assert res.status_code == 200
    # Cookies reemitidos: quem trocou a senha segue navegando sem novo login
    assert "refresh_token" in res.cookies
    assert client.get("/api/v1/auth/me").status_code == 200
    assert client.post("/api/v1/auth/refresh").status_code == 200


def test_reset_password_revoga_sessoes(client, db_session):
    user = _user(db_session, "reset@example.com")

    ladrao = TestClient(app)
    ladrao.post("/api/v1/auth/login", json={"email": "reset@example.com", "password": SENHA})
    token_ladrao = ladrao.cookies["refresh_token"]

    token = create_purpose_token(
        {"sub": str(user.id), "pwf": _password_fingerprint(user.password_hash)},
        purpose="password_reset",
        expires_delta=timedelta(minutes=30),
    )
    res = client.post(
        "/api/v1/auth/reset-password", json={"token": token, "new_password": "senha-nova-456"}
    )
    assert res.status_code == 200

    assert _refresh_com(token_ladrao) == 401
    vivas = db_session.exec(
        select(RefreshSession).where(
            RefreshSession.user_id == user.id, RefreshSession.revoked_at.is_(None)
        )
    ).all()
    assert vivas == []


# --- O access token cai junto com a sessão (ADR 0045) -----------------------


def _me_com(access: str) -> int:
    outro = TestClient(app)
    outro.cookies.set("access_token", access)
    return outro.get("/api/v1/auth/me").status_code


def test_logout_corta_o_cookie_copiado_na_hora(client, db_session):
    _user(db_session, "copia@example.com")
    _login(client, "copia@example.com")
    copiado = client.cookies["access_token"]
    assert _me_com(copiado) == 200
    assert client.post("/api/v1/auth/logout").status_code == 200
    assert _me_com(copiado) == 401


def test_logout_sem_o_refresh_tambem_corta(client, db_session):
    _user(db_session, "semrefresh@example.com")
    refresh = _login(client, "semrefresh@example.com")
    copiado = client.cookies["access_token"]
    so_access = TestClient(app)
    so_access.cookies.set("access_token", copiado)
    so_access.post("/api/v1/auth/logout")
    assert _me_com(copiado) == 401
    assert _refresh_com(refresh) == 401


def test_logout_com_refresh_ja_girado_derruba_a_sucessora(client, db_session):
    _user(db_session, "girado@example.com")
    velho = _login(client, "girado@example.com")
    assert client.post("/api/v1/auth/refresh").status_code == 200
    novo_access, novo_refresh = client.cookies["access_token"], client.cookies["refresh_token"]
    atrasado = TestClient(app)
    atrasado.cookies.set("refresh_token", velho)
    atrasado.post("/api/v1/auth/logout")
    assert _me_com(novo_access) == 401
    assert _refresh_com(novo_refresh) == 401


def test_trocar_a_senha_corta_o_outro_aparelho_e_mantem_quem_trocou(client, db_session):
    _user(db_session, "troca@example.com")
    outro = TestClient(app)
    _login(outro, "troca@example.com")
    _login(client, "troca@example.com")
    res = client.post("/api/v1/auth/change-password", json={
        "current_password": SENHA, "new_password": "senha-nova-456",
    })
    assert res.status_code == 200
    assert outro.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/auth/me").status_code == 200


def test_sair_num_aparelho_nao_desloga_o_outro(client, db_session):
    _user(db_session, "dois@example.com")
    outro = TestClient(app)
    _login(outro, "dois@example.com")
    _login(client, "dois@example.com")
    client.post("/api/v1/auth/logout")
    assert outro.get("/api/v1/auth/me").status_code == 200


def test_renovar_nao_invalida_o_access_anterior(client, db_session):
    """Requisições em voo durante a renovação não podem virar 401."""
    _user(db_session, "voo@example.com")
    _login(client, "voo@example.com")
    antes = client.cookies["access_token"]
    assert client.post("/api/v1/auth/refresh").status_code == 200
    assert _me_com(antes) == 200
    assert client.get("/api/v1/auth/me").status_code == 200
