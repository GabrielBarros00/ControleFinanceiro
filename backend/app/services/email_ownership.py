"""Prova de que o e-mail da conta é de quem a usa (ADR 0044).

Cadastrar-se com um endereço não prova que ele é seu. Até haver prova, a conta não
recebe dentro do app o segredo dos convites enviados àquele e-mail, e quem entra com
o Google no mesmo endereço assume a conta.

São prova: o token de um convite enviado por e-mail (o app não o mostra a quem
convidou), o link de redefinição de senha e o login do Google com e-mail verificado.
"""
from datetime import datetime, UTC

from sqlmodel import Session, delete, select

from app.models.notification import Notification, NotificationType
from app.models.push_subscription import PushSubscription
from app.models.user import User
from app.models.workspace import InviteStatus, WorkspaceInvite
from app.services.oauth.tokens import revoke_all_user_grants
from app.services.session_service import revoke_all_user_sessions


def confirma_email(db: Session, user: User) -> None:
    """Registra a prova e libera os convites que já estavam avisados.

    Só `flush`; o commit é do chamador (ADR 0010).
    """
    if user.email_verified_at is not None:
        return
    user.email_verified_at = datetime.now(UTC)
    db.add(user)
    for convite in db.exec(
        select(WorkspaceInvite).where(
            WorkspaceInvite.email == user.email,
            WorkspaceInvite.status == InviteStatus.pending,
        )
    ).all():
        for aviso in db.exec(
            select(Notification).where(
                Notification.user_id == user.id,
                Notification.type == NotificationType.workspace_invite,
                Notification.workspace_id == convite.workspace_id,
                Notification.invite_token.is_(None),
                Notification.read_at.is_(None),
            )
        ).all():
            aviso.invite_token = convite.token
            db.add(aviso)
    db.flush()


def assume_conta_pelo_dono(db: Session, user: User, senha_sentinela: str) -> None:
    """O dono do e-mail chegou pelo Google a uma conta que nunca provou a posse.

    Quem a criou pode ser outra pessoa, e a senha dela continuaria abrindo a conta.
    Caem a senha, as sessões, as conexões de IA e os aparelhos inscritos.
    """
    user.password_hash = senha_sentinela
    revoke_all_user_sessions(db, user.id)
    revoke_all_user_grants(db, user.id, "password_change")
    db.exec(delete(PushSubscription).where(PushSubscription.user_id == user.id))
    confirma_email(db, user)


def corpo_do_aviso_de_convite(papel: str, user: User) -> str:
    if user.email_verified_at is None:
        return (
            f"Você foi convidado como {papel}. Para aceitar, abra o link do convite "
            "que enviamos para o seu e-mail."
        )
    return (
        f"Você foi convidado como {papel}. "
        "Aceite para começar a ver e lançar as despesas compartilhadas."
    )
