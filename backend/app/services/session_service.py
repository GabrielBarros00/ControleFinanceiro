"""Sessões de refresh persistidas com rotação e detecção de reuso (SEC-004)."""
import uuid
from datetime import datetime, timedelta, UTC
from typing import Optional, Tuple

from sqlmodel import Session, select

from app.core.config import settings
from app.core.jwt import create_access_token, create_refresh_token, decode_token
from app.models.refresh_session import RefreshSession
from app.services.event_service import encerra_sockets


class SessionError(Exception):
    """Refresh inválido/expirado/reutilizado (o chamador traduz para 401)."""


#: Reapresentar um refresh girado há MENOS que isto não é roubo (ADR 0042).
#:
#: É a própria pessoa chegando atrasada: a resposta da renovação se perdeu na
#: rede do celular (o servidor girou, o navegador nunca recebeu o cookie novo),
#: ou duas renovações saíram juntas com o mesmo cookie — a aba e o WebSocket na
#: volta do aparelho, duas janelas, uma aba ainda com o JS de antes do deploy.
#: Tratado como roubo, isso revogava a família e deslogava quem não fez nada de
#: errado. Passada a janela, reapresentar continua derrubando tudo.
JANELA_DE_REAPRESENTACAO = timedelta(seconds=30)


def _utc(momento: datetime) -> datetime:
    """As colunas não têm fuso: o valor lido volta ingênuo, e ele é UTC."""
    return momento if momento.tzinfo is not None else momento.replace(tzinfo=UTC)


def _sucessora_na_janela(db: Session, girada: RefreshSession) -> Optional[RefreshSession]:
    """A sessão viva que nasceu da rotação de `girada`, se ela foi há pouco.

    Exigir a sucessora VIVA e nascida depois da revogação é o que separa a
    rotação das outras revogações: o logout e a troca de senha revogam sem criar
    nada, então o token de uma sessão encerrada nunca cai aqui — nem dentro da
    janela.
    """
    agora = datetime.now(UTC)
    revogada_em = _utc(girada.revoked_at)
    if agora - revogada_em > JANELA_DE_REAPRESENTACAO:
        return None
    vivas = db.exec(
        select(RefreshSession)
        .where(
            RefreshSession.family_id == girada.family_id,
            RefreshSession.revoked_at.is_(None),
        )
        .order_by(RefreshSession.id.desc())
    ).all()
    for viva in vivas:
        if _utc(viva.created_at) >= revogada_em and _utc(viva.expires_at) > agora:
            return viva
    return None


def _new_refresh(db: Session, user_id: int, family_id: str) -> str:
    jti = uuid.uuid4().hex
    expires_at = datetime.now(UTC) + timedelta(days=settings.REFRESH_TOKEN_EXPIRES_DAYS)
    db.add(RefreshSession(
        user_id=user_id, jti=jti, family_id=family_id, expires_at=expires_at,
    ))
    return create_refresh_token(data={"sub": str(user_id), "jti": jti, "family": family_id})


def start_session(db: Session, user_id: int) -> str:
    """Nova sessão (login/registro/OAuth): nova família + jti persistidos."""
    return _new_refresh(db, user_id, uuid.uuid4().hex)


def access_da_sessao(refresh_token: str) -> str:
    """O access token da MESMA sessão do refresh: `sid` é a família (ADR 0045)."""
    payload = decode_token(refresh_token)
    return create_access_token(data={"sub": payload["sub"], "sid": payload["family"]})


def sessao_viva(db: Session, user_id: int, sid: Optional[str]) -> bool:
    """A sessão deste access token ainda vale? É o que faz o logout cortar na hora.

    A rotação sempre deixa uma linha viva na família; o logout, a troca de senha e a
    desativação não deixam nenhuma. Token sem `sid` é de antes do ADR 0045 e vence
    sozinho em `ACCESS_TOKEN_EXPIRES_MINUTES`.
    """
    if sid is None:
        return True
    return db.exec(
        select(RefreshSession.id).where(
            RefreshSession.family_id == sid,
            RefreshSession.user_id == user_id,
            RefreshSession.revoked_at.is_(None),
        ).limit(1)
    ).first() is not None


def _revoke_family(db: Session, family_id: str) -> None:
    for s in db.exec(
        select(RefreshSession).where(
            RefreshSession.family_id == family_id,
            RefreshSession.revoked_at.is_(None),
        )
    ).all():
        s.revoked_at = datetime.now(UTC)
        db.add(s)
        encerra_sockets(db, s.user_id, family_id)


def rotate_session(db: Session, refresh_token: str) -> Tuple[int, str]:
    """Valida o refresh e devolve (user_id, novo_refresh_token), rotacionando.

    - jti desconhecido → inválido;
    - jti girado há menos de `JANELA_DE_REAPRESENTACAO`, com a sucessora viva →
      devolve a SUCESSORA, sem girar de novo (ADR 0042);
    - jti já revogado fora disso → REUSO: revoga a família inteira;
    - expirado → inválido;
    - token sem jti/family → inválido (formato legado, pré-SEC-004).
    """
    try:
        payload = decode_token(refresh_token)
        if payload.get("token_type") != "refresh":
            raise SessionError("tipo inválido")
        user_id = int(payload["sub"])
    except SessionError:
        raise
    except Exception:
        raise SessionError("token inválido")

    jti = payload.get("jti")
    family = payload.get("family")
    if not jti or not family:
        # Formato legado (pré-SEC-004) NÃO é mais aceito. Ele não tinha linha em
        # RefreshSession, logo `revoke_all_user_sessions` — usada na troca e na
        # REDEFINIÇÃO de senha — não o alcançava: um token roubado seguia válido
        # pelos 7 dias mesmo depois da vítima recuperar a conta, que é justamente
        # o cenário que o ADR 0013 existe para fechar. O custo de recusar é um
        # relogin; o de aceitar é a recuperação de conta não funcionar.
        raise SessionError("formato de sessão legado")

    session = db.exec(select(RefreshSession).where(RefreshSession.jti == jti)).first()
    if session is None:
        raise SessionError("sessão desconhecida")
    if session.revoked_at is not None:
        sucessora = _sucessora_na_janela(db, session)
        if sucessora is not None:
            # Não gira de novo: quem chegou atrasado e quem já tem a sucessora
            # ficam com o MESMO jti, e a próxima renovação de qualquer um dos
            # dois segue a cadeia normal.
            return sucessora.user_id, create_refresh_token(data={
                "sub": str(sucessora.user_id),
                "jti": sucessora.jti,
                "family": sucessora.family_id,
            })
        # Reuso de um jti já rotacionado → roubo: derruba a família toda
        _revoke_family(db, session.family_id)
        raise SessionError("sessão reutilizada")
    now = datetime.now(UTC)
    exp = session.expires_at
    if exp.tzinfo is None:  # SQLite devolve datetime naive
        now = now.replace(tzinfo=None)
    if exp < now:
        raise SessionError("sessão expirada")

    # Rotação: revoga o atual e emite o próximo na mesma família
    session.revoked_at = datetime.now(UTC)
    db.add(session)
    return user_id, _new_refresh(db, user_id, session.family_id)


def revoke_all_user_sessions(db: Session, user_id: int) -> int:
    """Derruba TODAS as sessões vivas do usuário. Devolve quantas revogou.

    Usado na troca e na redefinição de senha: sem isso um refresh token roubado
    continuava valendo os 7 dias inteiros mesmo depois da vítima trocar a senha
    — o cenário que o ADR 0013 endereça só cobria o logout. Não faz commit
    (ADR 0010): quem chama comanda a transação.
    """
    now = datetime.now(UTC)
    revoked = 0
    for s in db.exec(
        select(RefreshSession).where(
            RefreshSession.user_id == user_id,
            RefreshSession.revoked_at.is_(None),
        )
    ).all():
        s.revoked_at = now
        db.add(s)
        revoked += 1
    encerra_sockets(db, user_id)
    return revoked


def purge_expired_sessions(db: Session, older_than_days: int = 30) -> int:
    """Remove sessões expiradas/revogadas antigas. Devolve quantas apagou.

    A tabela ganha uma linha a cada refresh (a cada ~30 min por usuário ativo) e
    nada as removia: em um ano são milhares de linhas mortas por usuário.
    Guarda uma folga depois do vencimento para não atrapalhar investigação de
    incidente. Não faz commit (ADR 0010).
    """
    cutoff = datetime.now(UTC) - timedelta(days=older_than_days)
    rows = db.exec(select(RefreshSession).where(RefreshSession.expires_at < cutoff)).all()
    for row in rows:
        db.delete(row)
    return len(rows)


def revoke_session(
    db: Session, refresh_token: Optional[str], access_token: Optional[str] = None
) -> None:
    """Logout: revoga a família inteira da sessão (best-effort: cookie pode estar velho).

    A família, e não só o `jti` do cookie: com um cookie já girado, a sucessora
    continuaria viva, e com ela o access token. O access serve de segunda via, para
    quem chega ao logout sem o refresh.
    """
    familias = set()
    for token, tipo, campo in ((refresh_token, "refresh", "family"), (access_token, "access", "sid")):
        if not token:
            continue
        try:
            payload = decode_token(token)
        except Exception:
            continue
        # Confere o tipo: um token trocado de lugar não deve revogar nada
        if payload.get("token_type") == tipo and payload.get(campo):
            familias.add(payload[campo])
    for familia in familias:
        _revoke_family(db, familia)
