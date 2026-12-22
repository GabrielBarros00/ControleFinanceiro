"""O teto de requisições em andamento (`app/core/concorrencia.py`)."""
import asyncio
import json

import pytest

from app.core.concorrencia import LimiteDeRequisicoes, limite_para_o_pool
from app.main import app


def _http(caminho="/api/v1/me/overview", metodo="GET"):
    return {"type": "http", "path": caminho, "method": metodo}


async def _chama(alvo, scope):
    enviados = []

    async def send(mensagem):
        enviados.append(mensagem)

    await alvo(scope, None, send)
    return enviados


class _AppLento:
    """Segura cada requisição até `solta`, contando quantas entraram."""

    def __init__(self):
        self.dentro = 0
        self.pico = 0
        self.solta = asyncio.Event()

    async def __call__(self, scope, receive, send):
        self.dentro += 1
        self.pico = max(self.pico, self.dentro)
        try:
            await self.solta.wait()
        finally:
            self.dentro -= 1
        await send({"type": "http.response.start", "status": 200, "headers": []})


def test_excesso_recebe_503_no_envelope_e_a_vaga_volta():
    async def cenario():
        lento = _AppLento()
        limite = LimiteDeRequisicoes(lento, limite=2, espera=0.05)
        ocupam = [asyncio.create_task(_chama(limite, _http())) for _ in range(2)]
        await asyncio.sleep(0)
        recusada = await _chama(limite, _http())
        assert recusada[0]["status"] == 503
        assert dict(recusada[0]["headers"])[b"retry-after"] == b"3"
        assert json.loads(recusada[1]["body"])["error"]["code"] == "OVERLOADED"

        lento.solta.set()
        await asyncio.gather(*ocupam)
        depois = await _chama(limite, _http())
        assert depois[0]["status"] == 200
        assert lento.pico == 2

    asyncio.run(cenario())


def test_vaga_volta_quando_a_rota_quebra():
    async def quebra(scope, receive, send):
        raise RuntimeError("falhou")

    async def cenario():
        limite = LimiteDeRequisicoes(quebra, limite=1, espera=0.05)
        for _ in range(3):
            with pytest.raises(RuntimeError):
                await _chama(limite, _http())

    asyncio.run(cenario())


@pytest.mark.parametrize("scope", [
    _http("/api/v1/health"),
    _http("/mcp"),
    {"type": "websocket", "path": "/api/v1/ws"},
])
def test_quem_fica_fora_da_conta_passa_com_o_app_cheio(scope):
    async def cenario():
        lento = _AppLento()
        limite = LimiteDeRequisicoes(lento, limite=1, espera=0.05)
        tarefas = [asyncio.create_task(_chama(limite, s)) for s in (_http(), scope)]
        await asyncio.sleep(0.01)
        assert lento.dentro == 2
        lento.solta.set()
        await asyncio.gather(*tarefas)

    asyncio.run(cenario())


def test_o_app_usa_um_limite_menor_que_o_pool():
    """Com o limite igual ou maior que o pool, a trava volta."""
    from app.core.config import settings

    montado = [m for m in app.user_middleware if m.cls is LimiteDeRequisicoes]
    assert len(montado) == 1
    assert 0 < montado[0].kwargs["limite"] < settings.DB_POOL_SIZE + settings.DB_MAX_OVERFLOW
    assert limite_para_o_pool(10, 20) == 20
    assert limite_para_o_pool(1, 0) == 1
