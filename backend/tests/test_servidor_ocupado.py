"""Fila de senhas, pool esgotado e o 500 no log de requisições."""
import threading
import time

import pytest
import structlog
from fastapi.testclient import TestClient
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.api.routes import auth
from app.core import security
from app.core.security import ServidorOcupado, verify_password
from app.db.session import get_session
from app.main import app


@pytest.fixture(name="senha_lenta")
def senha_lenta_fixture(monkeypatch):
    """Troca o argon2 por uma espera e mede quantas conferências correm juntas."""
    estado = {"agora": 0, "pico": 0}
    trava = threading.Lock()
    libera = threading.Event()

    class Lenta:
        def verify(self, *_):
            with trava:
                estado["agora"] += 1
                estado["pico"] = max(estado["pico"], estado["agora"])
            libera.wait(10)
            with trava:
                estado["agora"] -= 1
            return True

    monkeypatch.setattr(security, "pwd_context", Lenta())
    yield estado, libera
    libera.set()


def test_senhas_sao_conferidas_em_fila_e_o_excesso_e_recusado(senha_lenta):
    estado, libera = senha_lenta
    resultados = []
    threads = [
        threading.Thread(target=lambda: resultados.append(verify_password("a", "b")))
        for _ in range(security.SENHAS_NA_FILA)
    ]
    for t in threads:
        t.start()
    prazo = time.monotonic() + 5
    while security._fila._value and time.monotonic() < prazo:
        time.sleep(0.01)

    with pytest.raises(ServidorOcupado):
        verify_password("a", "b")
    libera.set()
    for t in threads:
        t.join(10)
    assert resultados == [True] * security.SENHAS_NA_FILA
    assert estado["pico"] == security.SENHAS_AO_MESMO_TEMPO
    # As vagas voltam, inclusive a de quem foi recusado
    assert verify_password("a", "b") is True


@pytest.mark.parametrize("erro", [ServidorOcupado(), PoolTimeoutError("pool")])
def test_sobrecarga_responde_503_no_envelope(override_get_session, monkeypatch, erro):
    def estoura(*_):
        raise erro

    monkeypatch.setattr(auth, "spend_dummy_verification", estoura)
    res = TestClient(app).post(
        "/api/v1/auth/login", json={"email": "ninguem@example.com", "password": "x"}
    )
    assert res.status_code == 503
    assert res.json()["error"]["code"] == "OVERLOADED"
    assert res.headers["Retry-After"] == "3"


def test_erro_500_aparece_no_log_com_o_mesmo_request_id():
    def banco_quebrado():
        raise RuntimeError("quebrou")

    app.dependency_overrides[get_session] = banco_quebrado
    try:
        with structlog.testing.capture_logs() as linhas:
            res = TestClient(app, raise_server_exceptions=False).post(
                "/api/v1/auth/login", json={"email": "a@example.com", "password": "x"}
            )
    finally:
        app.dependency_overrides.pop(get_session, None)
    assert res.status_code == 500
    por_evento = {linha["event"]: linha for linha in linhas}
    assert por_evento["http_request"]["status"] == 500
    assert (
        por_evento["http_request"]["request_id"]
        == por_evento["unhandled_exception"]["request_id"]
        == res.headers["X-Request-ID"]
    )
