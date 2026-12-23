"""Limite de tentativas, senha mínima, tempo de resposta e endereço de notificação."""
import httpx
import pytest
from fastapi import BackgroundTasks
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.cookies import DEVICE_COOKIE
from app.core.jwt import create_access_token
from app.core.rate_limit import account_limiter, auth_limiter
from app.core.security import get_password_hash
from app.main import app
from app.models.user import User
from app.services import push_service

LOGIN = "/api/v1/auth/login"
SENHA = "senha-certa-1"
CHAVES = {"p256dh": "p", "auth": "a"}


@pytest.fixture(name="ana")
def ana_fixture(db_session, override_get_session, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    ana = User(name="Ana", email="ana@limites.com", password_hash=get_password_hash(SENHA))
    db_session.add(ana)
    db_session.commit()
    auth_limiter.reset()
    account_limiter.reset()
    yield ana
    auth_limiter.reset()
    account_limiter.reset()


def _h(user):
    return {"Cookie": f"access_token={create_access_token({'sub': str(user.id)})}"}


def _entra(cliente, senha):
    return cliente.post(LOGIN, json={"email": "ana@limites.com", "password": senha}).status_code


def test_erros_de_outra_pessoa_nao_trancam_o_aparelho_conhecido(ana):
    casa, atacante = TestClient(app), TestClient(app)
    assert _entra(casa, SENHA) == 200
    for _ in range(account_limiter.max_requests):
        _entra(atacante, "errada-1")
    assert _entra(atacante, SENHA) == 429
    assert _entra(casa, SENHA) == 200
    # O aparelho conhecido também tem limite: a cota é própria, não infinita.
    codigos = [_entra(casa, "errada-1") for _ in range(account_limiter.max_requests)]
    assert codigos[-1] == 429


def test_cookie_de_aparelho_so_vale_na_conta_dele(ana, db_session):
    bia = User(name="Bia", email="bia@limites.com", password_hash=get_password_hash(SENHA))
    db_session.add(bia)
    db_session.commit()
    atacante = TestClient(app)
    assert atacante.post(LOGIN, json={"email": "bia@limites.com", "password": SENHA}).status_code == 200
    assert atacante.cookies.get(DEVICE_COOKIE)
    codigos = [_entra(atacante, "errada-1") for _ in range(account_limiter.max_requests + 1)]
    assert codigos[-1] == 429
    assert _entra(TestClient(app), SENHA) == 429  # gastou o balde GERAL da Ana


def test_cookie_de_aparelho_nao_autentica(ana):
    casa = TestClient(app)
    assert _entra(casa, SENHA) == 200
    marca = casa.cookies.get(DEVICE_COOKIE)
    r = TestClient(app).get("/api/v1/auth/me", headers={"Cookie": f"access_token={marca}"})
    assert r.status_code == 401


def test_trocar_senha_tem_limite_de_tentativas(ana):
    cliente = TestClient(app)
    corpo = {"current_password": "errada-1", "new_password": "outra-senha-1"}
    codigos = [
        cliente.post("/api/v1/auth/change-password", json=corpo, headers=_h(ana)).status_code
        for _ in range(account_limiter.max_requests + 1)
    ]
    assert codigos[-1] == 429 and 429 not in codigos[:-1]


def test_senha_nova_exige_oito_e_a_antiga_curta_continua_entrando(ana, db_session):
    cliente = TestClient(app)
    r = cliente.post("/api/v1/auth/register", json={"name": "N", "email": "n@limites.com", "password": "1234567"})
    assert r.status_code == 422
    r = cliente.post("/api/v1/auth/change-password", headers=_h(ana),
                     json={"current_password": SENHA, "new_password": "1234567"})
    assert r.status_code == 422
    ana.password_hash = get_password_hash("seis66")
    db_session.add(ana)
    db_session.commit()
    assert _entra(cliente, "seis66") == 200


def test_recuperacao_envia_o_email_depois_da_resposta(ana, monkeypatch):
    agendados = []
    monkeypatch.setattr(BackgroundTasks, "add_task", lambda self, f, *a, **k: agendados.append(a[0]))
    r = TestClient(app).post("/api/v1/auth/forgot-password", json={"email": ana.email})
    assert r.status_code == 200
    assert agendados == [ana.email]


@pytest.mark.parametrize("endpoint", [
    "http://fcm.googleapis.com/x", "https://127.0.0.1/x", "https://[::1]/x", "https://localhost/x",
    "https://db/x", "https://fcm.googleapis.com:8443/x", "https://a:b@fcm.googleapis.com/x",
])
def test_inscricao_recusa_endereco_que_nao_e_de_servico_de_push(ana, monkeypatch, endpoint):
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "x")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "y")
    r = TestClient(app).post("/api/v1/me/push/subscriptions", headers=_h(ana),
                             json={"endpoint": endpoint, "keys": CHAVES})
    assert r.status_code == 422, r.text


@pytest.fixture(name="envio")
def envio_fixture(monkeypatch):
    """Rede de mentira: o assunto aqui é só PARA ONDE o POST vai."""
    pedidos = []

    def responde(pedido: httpx.Request) -> httpx.Response:
        pedidos.append(pedido)
        return httpx.Response(302, headers={"location": "https://10.0.0.1/"})

    original = httpx.Client
    monkeypatch.setattr(push_service.httpx, "Client",
                        lambda **k: original(transport=httpx.MockTransport(responde), **k))
    return pedidos


def test_envio_conecta_no_ip_conferido_sem_seguir_redirecionamento(envio, monkeypatch):
    monkeypatch.setattr(push_service, "_resolve", lambda host: ["8.8.8.8"])
    r = push_service._posta("https://push.exemplo.com/abc?d=1", b"x", {"TTL": "1"})
    assert r.status_code == 302
    assert [str(p.url) for p in envio] == ["https://8.8.8.8/abc?d=1"]
    assert envio[0].headers["host"] == "push.exemplo.com"
    assert envio[0].extensions["sni_hostname"] == "push.exemplo.com"


@pytest.mark.parametrize("enderecos", [["10.0.0.5"], ["8.8.8.8", "127.0.0.1"], []])
def test_envio_recusa_nome_que_resolve_para_a_rede_interna(envio, monkeypatch, enderecos):
    monkeypatch.setattr(push_service, "_resolve", lambda host: enderecos)
    with pytest.raises(push_service.EnderecoRecusado):
        push_service._posta("https://interno.exemplo.com/x", b"x", {})
    assert envio == []


def test_inscricao_antiga_com_endereco_interno_nao_recebe_envio(envio):
    with pytest.raises(push_service.EnderecoRecusado):
        push_service._posta("https://127.0.0.1/x", b"x", {})
    assert envio == []
