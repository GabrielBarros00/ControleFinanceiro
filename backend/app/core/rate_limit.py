import time
from collections import defaultdict, deque
from typing import Optional

from fastapi import Depends, HTTPException, Request
from sqlmodel import Session

from app.core.config import settings
from app.db.session import get_session


class RateLimiter:
    """Rate limiter em memória com janela deslizante (por processo).

    Suficiente para o deploy single-process (uvicorn --workers 1). Se o app
    escalar horizontalmente, trocar por um backend compartilhado (Redis).
    """

    # Varre chaves expiradas a cada N checagens permitidas, para o dicionário não
    # crescer sem limite com IPs/rotas únicos (RATE-001).
    _SWEEP_EVERY = 500

    def __init__(self, max_requests: int, window_seconds: int):
        self.max_requests = max_requests
        self.window = window_seconds
        self._hits: dict[str, deque] = defaultdict(deque)
        self._checks_since_sweep = 0

    def check(self, key: str) -> None:
        now = time.monotonic()
        hits = self._hits[key]
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        if len(hits) >= self.max_requests:
            raise HTTPException(
                status_code=429,
                detail="Muitas tentativas. Aguarde um minuto e tente novamente."
            )
        hits.append(now)
        self._maybe_sweep(now)

    def _maybe_sweep(self, now: float) -> None:
        self._checks_since_sweep += 1
        if self._checks_since_sweep < self._SWEEP_EVERY:
            return
        self._checks_since_sweep = 0
        cutoff = now - self.window
        # Remove chaves cujo hit mais recente já expirou (deque vazio ou antigo)
        stale = [k for k, dq in self._hits.items() if not dq or dq[-1] <= cutoff]
        for k in stale:
            del self._hits[k]

    def reset(self) -> None:
        self._hits.clear()
        self._checks_since_sweep = 0


# Por IP+rota (login, register, forgot-password). Um IP é COMPARTILHADO — casa,
# empresa, CGNAT da operadora —, então este balde é o que menos pode ser
# apertado: com 5/min, duas pessoas no mesmo Wi-Fi disputavam a cota de login e
# uma delas levava 429 sem ter errado nada.
auth_limiter = RateLimiter(
    max_requests=settings.RATE_LIMIT_AUTH_PER_MINUTE, window_seconds=60
)


# Por CONTA, somando todas as origens. É este que barra força bruta num alvo.
account_limiter = RateLimiter(
    max_requests=settings.RATE_LIMIT_ACCOUNT_PER_MINUTE, window_seconds=60
)


# Rotas que fazem I/O EXTERNO síncrono. A consulta de câmbio pode disparar duas
# buscas na fonte, e o PTAX faz look-back de 5 dias — o pior caso são ~10
# requisições de saída, cada uma com EXCHANGE_RATE_TIMEOUT_SECONDS. Num backend
# de 1 worker (restrição do ConnectionManager de WS) isso ocupa uma thread do
# pool do Starlette por dezenas de segundos; algumas chamadas simultâneas com
# códigos de moeda variados (cache miss garantido) congelam a API inteira.
outbound_limiter = RateLimiter(max_requests=30, window_seconds=60)


def rate_limit_outbound(key: str) -> None:
    """Teto para rotas que podem ir à rede. Chaveado por workspace+rota."""
    if not settings.RATE_LIMIT_ENABLED:
        return
    outbound_limiter.check(f"out:{key}")


def _teto_vigente(db: Session, limiter: RateLimiter, chave: str, padrao: int) -> None:
    """Aplica ao balde o teto configurado em runtime (ADR 0026).

    Os dois `RateLimiter` são construídos na IMPORTAÇÃO do módulo, com o valor do
    `.env` congelado em `max_requests`. Enquanto o teto só vinha do ambiente isso
    bastava — mudar exigia reiniciar de qualquer forma. Agora que a tela de Admin
    pode alterá-lo, sem esta linha o número novo apareceria salvo na interface e
    o balde continuaria usando o antigo: a pior espécie de configuração, a que
    reporta sucesso e não faz nada.

    A leitura é barata: `app_settings.get` responde do cache de processo depois
    da primeira vez, e a invalidação acontece na escrita.

    FALHA DE LEITURA NÃO PODE DERRUBAR O LOGIN. Esta função entrou num caminho
    que antes não tocava o banco — é dependência de `/auth/login`,
    `/auth/register` e `/auth/forgot-password` —, e sem o `except` uma tabela
    `appsetting` ausente (migração pendente, dump restaurado pela metade) ou um
    Postgres momentaneamente fora do ar transformaria "não sei qual é o teto" em
    500 na tela de entrada. O teto do ambiente é uma resposta perfeitamente boa
    para essa pergunta, e o balde continua fechado — que é o que importa aqui.
    """
    from app.services import app_settings

    try:
        limiter.max_requests = app_settings.get(db, chave)
    except Exception:
        limiter.max_requests = padrao
        # O rollback não é zelo: uma consulta que falhou deixa a sessão marcada
        # para rollback, e a rota seguinte — que ainda não escreveu nada, isto é
        # uma dependency — levaria `PendingRollbackError` na primeira query.
        # Engolir o erro sem desfazer a transação trocaria um 500 por outro.
        try:
            db.rollback()
        except Exception:
            pass


def rate_limit_auth(
    request: Request,
    db: Session = Depends(get_session),
) -> None:
    """Dependency de rate limiting para endpoints sensíveis de auth.

    Usa request.client.host — atrás do nginx, o uvicorn roda com
    `--proxy-headers` para que o IP real chegue aqui.

    Esse "IP real" só é real por causa de duas configurações que andam juntas: o
    nginx SOBRESCREVE `X-Forwarded-For` com `$remote_addr` (não acrescenta), e o
    uvicorn só confia na faixa da rede do Compose (`--forwarded-allow-ips`).
    Faltando qualquer uma delas, o cabeçalho volta a ser escolhido pelo cliente e
    este balde deixa de existir na prática.
    """
    if not settings.RATE_LIMIT_ENABLED:
        return
    _teto_vigente(
        db, auth_limiter, "rate_limit_auth_per_minute",
        settings.RATE_LIMIT_AUTH_PER_MINUTE,
    )
    client_ip = request.client.host if request.client else "unknown"
    auth_limiter.check(f"{client_ip}:{request.url.path}")


def rate_limit_account(
    db: Session, email: Optional[str], path: str, *, aparelho: Optional[str] = None
) -> None:
    """Segundo balde, chaveado pela CONTA alvo.

    O balde por IP não basta sozinho: um IP é barato — botnet, VPN, celular no
    4G — e o teto dele precisa ser generoso justamente porque é compartilhado
    por gente legítima. Amarrado à conta, o custo do ataque deixa de depender de
    quantos IPs o atacante consegue arranjar.

    Chamado DEPOIS de validar o corpo (precisa do e-mail), então complementa —
    não substitui — o balde por IP. Como o teto daqui é o menor dos dois,
    tentativas repetidas contra a MESMA conta esbarram neste primeiro.

    `aparelho` é um navegador em que a pessoa JÁ entrou (`core/cookies.py`): ele tem
    cota própria, do mesmo tamanho, e não é barrado pelos erros dos outros.
    """
    if not settings.RATE_LIMIT_ENABLED or not email:
        return
    _teto_vigente(
        db, account_limiter, "rate_limit_account_per_minute",
        settings.RATE_LIMIT_ACCOUNT_PER_MINUTE,
    )
    origem = f":{aparelho}" if aparelho else ""
    account_limiter.check(f"acct:{email.strip().lower()}:{path}{origem}")


# --- Authorization server OAuth dos clientes MCP (ADR 0035) ------------------
#
# Os endpoints do protocolo não têm sessão: quem chama é um aplicativo, não um
# navegador logado. O balde é por IP + rota, generoso pelo mesmo motivo do de
# login (IP compartilhado por gente legítima) — o que barra abuso de verdade é o
# PKCE e o uso único do código, não o teto. O registro dinâmico tem balde próprio
# e horário: registrar é barato para o atacante e cria linha no banco.
oauth_limiter = RateLimiter(max_requests=60, window_seconds=60)
oauth_registration_limiter = RateLimiter(max_requests=20, window_seconds=3600)


def rate_limit_oauth(request: Request, *, registration: bool = False) -> None:
    """Levanta 429 (HTTPException) — a rota do protocolo traduz para o formato OAuth."""
    if not settings.RATE_LIMIT_ENABLED:
        return
    client_ip = request.client.host if request.client else "unknown"
    if registration:
        oauth_registration_limiter.check(f"reg:{client_ip}")
    oauth_limiter.check(f"oauth:{client_ip}:{request.url.path}")
