"""Teto de requisições HTTP em andamento.

Sem ele, o excesso de acessos travava o backend de vez: cada requisição pega uma
conexão do pool na primeira consulta e a segura enquanto espera uma thread para o
passo seguinte, e as threads ficam ocupadas por requisições que esperam conexão.
As 30 conexões terminavam `idle in transaction` e nem o `/health` respondia, mesmo
depois de a carga parar.

Com menos requisições em andamento do que conexões, essa espera circular não se
forma. O excesso aguarda um instante a vez e, se ela não vier, recebe 503.
"""
import asyncio
import json

import structlog
from starlette.types import ASGIApp, Receive, Scope, Send

logger = structlog.get_logger("app.http")

ESPERA_SEGUNDOS = 3.0
_CORPO = json.dumps(
    {
        "error": {
            "code": "OVERLOADED",
            "message": "O servidor está ocupado. Tente novamente em alguns segundos.",
            "details": {},
        }
    },
    ensure_ascii=False,
).encode("utf-8")


def limite_para_o_pool(pool_size: int, max_overflow: int) -> int:
    """Dois terços do pool. O resto fica para quem abre sessão fora da conta:
    `/health`, WebSocket, manutenção e a auditoria das tools MCP."""
    return max(1, (pool_size + max_overflow) * 2 // 3)


class LimiteDeRequisicoes:
    """Middleware ASGI. O WebSocket fica de fora: ele vive enquanto a aba está
    aberta, e contá-lo faria abas ociosas derrubarem o app (por isso também não
    serve o `--limit-concurrency` do uvicorn, que conta conexões)."""

    def __init__(self, app: ASGIApp, limite: int, espera: float = ESPERA_SEGUNDOS) -> None:
        self.app = app
        self.espera = espera
        self._vagas = asyncio.Semaphore(limite)

    @staticmethod
    def _isenta(scope: Scope) -> bool:
        if scope["type"] != "http":
            return True
        caminho = scope["path"].rstrip("/")
        # O healthcheck precisa responder justamente na sobrecarga. O GET do MCP
        # pode ser um canal que fica aberto, como o WebSocket.
        return caminho == "/api/v1/health" or (caminho == "/mcp" and scope["method"] == "GET")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._isenta(scope):
            await self.app(scope, receive, send)
            return
        try:
            async with asyncio.timeout(self.espera):
                await self._vagas.acquire()
        except TimeoutError:
            logger.warning("http_sobrecarga", method=scope["method"], path=scope["path"])
            await send({
                "type": "http.response.start",
                "status": 503,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(_CORPO)).encode()),
                    (b"cache-control", b"no-store"),
                    (b"retry-after", b"3"),
                ],
            })
            await send({"type": "http.response.body", "body": _CORPO})
            return
        try:
            await self.app(scope, receive, send)
        finally:
            self._vagas.release()
