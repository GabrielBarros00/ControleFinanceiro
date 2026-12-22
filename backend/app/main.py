import sys
import time
import uuid

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from app.schemas.common import MessageRead
from app.api.router import router
from app.core.concorrencia import LimiteDeRequisicoes, limite_para_o_pool
from app.core.config import settings
from app.core.security import ServidorOcupado
from sqlalchemy.exc import DataError, TimeoutError as PoolTimeoutError

from app.api.errors import (
    validation_exception_handler,
    http_exception_handler,
    numero_fora_de_faixa_handler,
    internal_server_error_handler,
    servidor_ocupado_handler,
)
from app.services.event_service import register_event_listeners
from app.ws.manager import manager as ws_manager

# Import all models to ensure they are registered with SQLModel.metadata
from app import models  # noqa: F401

from contextlib import asynccontextmanager

from starlette.routing import Route

from app.api.routes import well_known
from app.core.public_cors import PublicCorsMiddleware
from app.mcp import asgi as mcp_asgi

def log_nunca_quebra_por_codificacao(*fluxos) -> None:
    """Caractere que a saída não codifica vira escape, em vez de exceção.

    No Windows, a saída de um processo ligado a um PIPE (o `e2e.mjs`, um serviço)
    é cp1252, e "→" ou uma moldura de traceback não existem nele: o `print` do log
    levantava `UnicodeEncodeError`. Dentro de um `except` "best-effort" isso
    transformava a falha tratada num erro 500.
    """
    for fluxo in fluxos:
        try:
            fluxo.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass  # saída que não é um TextIOWrapper (a captura do pytest, por exemplo)


if not settings.is_deployed:
    log_nunca_quebra_por_codificacao(sys.stdout, sys.stderr)

# Logging estruturado: JSON em produção (agregável), console legível em dev
structlog.configure(
    processors=[
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        (
            structlog.processors.JSONRenderer()
            if settings.is_deployed
            # Traceback SIMPLES. Com o `rich` instalado (vem com o pip-audit), o
            # ConsoleRenderer desenhava cada frame com as variáveis locais: dezenas
            # de segundos num runner lento — e dentro do event loop quando quem
            # loga é o handler do 500, que é `async`. O backend inteiro parava
            # ~30 s, e o `e2e-windows` caía em testes diferentes a cada vez.
            else structlog.dev.ConsoleRenderer(exception_formatter=structlog.dev.plain_traceback)
        ),
    ],
)

logger = structlog.get_logger("app.http")

# Entrega de eventos WS após commit (registro idempotente, uma vez por processo)
register_event_listeners()

def _upgrade_database_to_head() -> None:
    """Alembic é a ÚNICA interface de evolução de schema (ADR 0005).

    Em dev o upgrade roda no startup por conveniência (banco novo nasce no
    head; banco existente é no-op). Em produção o entrypoint do container
    já roda `alembic upgrade head` — aqui não fazemos nada.
    """
    from pathlib import Path
    from alembic import command
    from alembic.config import Config

    backend_dir = Path(__file__).resolve().parent.parent
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    command.upgrade(cfg, "head")


def _promove_superadmin() -> None:
    """Garante que `SUPERADMIN_EMAIL` seja superadmin (ADR 0026).

    Idempotente e silencioso quando não há o que fazer. Roda a cada boot de
    propósito: é o único caminho de recuperação se o papel for perdido — um
    rebaixamento indevido, uma restauração de dump anterior à promoção — e um
    site sem superadmin não tem como se consertar pela própria interface.

    NÃO cria a conta. Promover um e-mail que ainda não se cadastrou seria criar
    usuário sem senha a partir de uma variável de ambiente; quem se cadastra é a
    pessoa, e a exceção de bootstrap em `auth.register` deixa ela passar.
    """
    if not settings.SUPERADMIN_EMAIL:
        return

    from sqlmodel import Session, select
    from app.db.session import engine
    from app.models.user import PlatformRole, User

    alvo = settings.SUPERADMIN_EMAIL.strip().lower()
    try:
        with Session(engine) as session:
            user = session.exec(select(User).where(User.email == alvo)).first()
            if user is None or user.platform_role == PlatformRole.superadmin:
                return
            user.platform_role = PlatformRole.superadmin
            session.add(user)
            session.commit()
            logger.info("superadmin_promovido", email=alvo)
    except Exception:
        # Um banco fora do ar no instante do boot não pode impedir a API de subir:
        # o healthcheck já reporta o banco indisponível, e o container reiniciando
        # em laço por causa DISTO deixaria o operador sem `/health` para
        # diagnosticar. O próximo boot promove.
        logger.warning("superadmin_promocao_falhou", email=alvo, exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.APP_ENV == "development":
        _upgrade_database_to_head()
    _promove_superadmin()
    ws_manager.startup()
    # O gerenciador do servidor MCP (ADR 0035) vive o tempo do app. Um app
    # montado dentro de outro não tem lifespan próprio — é daqui que ele sobe.
    async with mcp_asgi.lifespan():
        yield
    await ws_manager.shutdown()

# Docs, CSP e log JSON valem em produção E staging: staging é deploy real
# servindo gente, não ambiente de desenvolvimento (ver Settings.is_deployed).
_is_deployed = settings.is_deployed

app = FastAPI(
    title="Controle Financeiro V4",
    version=settings.APP_VERSION,
    lifespan=lifespan,
    # Docs/OpenAPI ficam FORA do ar em produção/staging (SEC-006): não expõem o mapa
    # da API nem carregam scripts de CDN
    docs_url=None if _is_deployed else "/docs",
    redoc_url=None if _is_deployed else "/redoc",
    openapi_url=None if _is_deployed else "/openapi.json",
)

# TrustedHost em produção: recusa requisições com Host forjado (SEC-006).
# "*" (padrão) desliga a checagem — o operador restringe via ALLOWED_HOSTS.
if settings.allowed_hosts_list and settings.allowed_hosts_list != ["*"]:
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    # localhost/127.0.0.1 entram sempre: o healthcheck interno do container bate em
    # http://localhost:8000/api/v1/health e seria recusado por um Host restrito
    hosts = list(dict.fromkeys(settings.allowed_hosts_list + ["localhost", "127.0.0.1"]))
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

# Configuração de CORS (origens vêm das settings)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


from app.core.csrf import csrf_origin_middleware  # noqa: E402

app.middleware("http")(csrf_origin_middleware)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault(
        "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
    )
    # CSP restritiva em produção/staging (a API só serve JSON; em dev o /docs precisa
    # de scripts de CDN e ficaria quebrado com default-src 'none')
    if _is_deployed:
        response.headers.setdefault(
            "Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"
        )
    return response


# Caminhos que continuam no ar durante a manutenção. A lista é curta e cada
# entrada tem um motivo:
#
# - `/health`: é o healthcheck do container. Sem ele, ligar a manutenção faria o
#   Docker considerar o backend doente e reiniciá-lo em laço — a manutenção
#   derrubaria o serviço que ela deveria apenas pausar.
# - `/admin/`: onde fica o botão de desligar.
_LIBERADOS_NA_MANUTENCAO = ("/api/v1/health", "/api/v1/admin/")

# De `/auth/`, só o que serve para ENTRAR e SAIR: o admin precisa conseguir fazer
# login para desligar o modo — sem isto, a única saída seria `docker compose exec`
# com SQL na mão. Antes a isenção era o prefixo inteiro, e de carona passavam
# escritas que não têm nada a ver com entrar: o onboarding (que cria renda e
# cartão), o perfil, o avatar e a troca de senha continuavam gravando num banco
# que o operador considerava parado. Agora elas seguem a regra geral (admin passa,
# o resto recebe 503).
#
# O cadastro e o callback do Google ficam na lista porque quem decide ali é o
# serviço (`assert_pode_cadastrar`): ele barra o cadastro na manutenção, exceto o
# primeiro acesso do superadmin — sem essa exceção, um deploy que subisse com a
# manutenção ligada trancaria o próprio dono do lado de fora.
_AUTH_LIBERADO_NA_MANUTENCAO = frozenset({
    ("GET", "/api/v1/auth/registration-policy"),
    ("POST", "/api/v1/auth/register"),
    ("POST", "/api/v1/auth/login"),
    ("GET", "/api/v1/auth/me"),
    ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/auth/refresh"),
    ("POST", "/api/v1/auth/forgot-password"),
    ("POST", "/api/v1/auth/reset-password"),
    ("GET", "/api/v1/auth/google/login"),
    ("GET", "/api/v1/auth/google/callback"),
})


def _liberado_na_manutencao(metodo: str, caminho: str) -> bool:
    if caminho.startswith(_LIBERADOS_NA_MANUTENCAO):
        return True
    return (metodo, caminho.rstrip("/")) in _AUTH_LIBERADO_NA_MANUTENCAO


@app.middleware("http")
async def maintenance_middleware(request: Request, call_next):
    """Modo manutenção: só administradores usam o site (ADR 0026).

    A leitura é do CACHE de `app_settings`, não do banco: este middleware roda em
    toda requisição, e uma consulta por requisição só para descobrir que a
    manutenção está desligada — que é o caso em 100% do tempo normal — seria um
    custo permanente para uma funcionalidade excepcional. O cache é preenchido na
    primeira leitura de qualquer rota e invalidado quando o admin grava.

    A checagem do PAPEL, sim, precisa do banco — mas só acontece quando a
    manutenção está ligada, e aí o custo é irrelevante porque quase ninguém está
    passando por aqui.
    """
    caminho = request.url.path
    if _liberado_na_manutencao(request.method, caminho):
        return await call_next(request)

    from app.db.session import session_scope
    from app.services import app_settings

    try:
        ligada = app_settings.peek_cache("maintenance_mode")
        if ligada is None:
            # `session_scope` e não `Session(engine)`: é a sessão CURTA que o
            # WebSocket já usa, e é o seam que a suíte substitui pela sessão do
            # fixture. Abrindo a sessão na mão, o middleware falaria com o banco
            # de desenvolvimento durante os testes.
            with session_scope() as sessao:
                ligada = app_settings.get(sessao, "maintenance_mode")
    except Exception:
        # Banco fora do ar não pode ligar a manutenção por acidente: o padrão
        # seguro aqui é DESLIGADA. Quem reporta banco indisponível é o /health.
        ligada = False

    if not ligada:
        return await call_next(request)

    if _e_administrador(request):
        return await call_next(request)

    return JSONResponse(
        status_code=503,
        content={
            "error": {
                "message": (
                    "O sistema está em manutenção. Tente novamente em alguns minutos."
                )
            }
        },
    )


def _e_administrador(request: Request) -> bool:
    """Lê o papel do portador do cookie, sem depender das dependências da rota.

    Middleware roda ANTES do sistema de `Depends`, então não há `current_user`
    aqui — é preciso decodificar o token na mão. Qualquer falha (sem cookie,
    token inválido, expirado, usuário sumido) responde `False`: durante a
    manutenção, "não consegui provar que é admin" e "não é admin" levam ao mesmo
    lugar, e essa é a resposta segura.
    """
    from app.core.jwt import decode_token
    from app.db.session import session_scope
    from app.models.user import PlatformRole, User, platform_level
    from app.services.session_service import sessao_viva

    token = request.cookies.get("access_token")
    if not token:
        return False
    try:
        payload = decode_token(token)
        user_id = int(payload.get("sub"))
        with session_scope() as sessao:
            user = sessao.get(User, user_id)
            return (
                user is not None
                and sessao_viva(sessao, user_id, payload.get("sid"))
                and user.deleted_at is None
                and user.is_active
                and platform_level(user.platform_role) >= platform_level(PlatformRole.admin)
            )
    except Exception:
        return False


# Por fora da manutenção, que também consulta o banco, e por dentro do log, para o
# 503 da sobrecarga aparecer nele.
app.add_middleware(
    LimiteDeRequisicoes,
    limite=limite_para_o_pool(settings.DB_POOL_SIZE, settings.DB_MAX_OVERFLOW),
)


@app.middleware("http")
async def request_logging_middleware(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    start = time.perf_counter()

    def registra(codigo: int) -> None:
        logger.info(
            "http_request",
            request_id=request_id,
            method=request.method,
            path=request.url.path,
            status=codigo,
            duration_ms=round((time.perf_counter() - start) * 1000, 1),
        )

    try:
        response = await call_next(request)
    except Exception:
        # A exceção não tratada só vira 500 mais fora. Sem esta linha, as falhas eram
        # justamente as requisições que faltavam no log.
        registra(500)
        raise
    registra(response.status_code)
    response.headers["X-Request-ID"] = request_id
    return response


# Registro de Handlers de Erro customizados
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(StarletteHTTPException, http_exception_handler)
# ANTES do handler genérico de Exception: o de baixo captura tudo, e a ordem de
# registro é o que decide qual atende. `DataError` cobre o Postgres
# (NumericValueOutOfRange); `OverflowError`, o SQLite.
app.add_exception_handler(OverflowError, numero_fora_de_faixa_handler)
app.add_exception_handler(DataError, numero_fora_de_faixa_handler)
app.add_exception_handler(ServidorOcupado, servidor_ocupado_handler)
app.add_exception_handler(PoolTimeoutError, servidor_ocupado_handler)
app.add_exception_handler(Exception, internal_server_error_handler)

app.include_router(router)

# --- Integração com agentes de IA (ADR 0035) -----------------------------------
# Na RAIZ, fora de `/api/v1`, porque é onde os clientes procuram: o endpoint MCP
# em `/mcp` (com e sem barra, sem 307) e os documentos de descoberta OAuth em
# `/.well-known/*`. O nginx encaminha os dois caminhos para cá.
app.include_router(well_known.router)
_mcp_gate = mcp_asgi.McpGate()
app.router.routes.append(Route("/mcp", endpoint=_mcp_gate, methods=["GET", "POST", "DELETE"]))
app.router.routes.append(Route("/mcp/", endpoint=_mcp_gate, methods=["GET", "POST", "DELETE"]))

# O MAIS EXTERNO de todos: atende o preflight CORS dos endpoints públicos da
# integração (metadados OAuth, /token, /register, /revoke e o /mcp para as
# origens liberadas) antes que o CORS com credenciais do app o recuse.
app.add_middleware(PublicCorsMiddleware)


@app.get("/", response_model=MessageRead)
async def root():
    return {"message": "Welcome to Controle Financeiro V4 API"}
