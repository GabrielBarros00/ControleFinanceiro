import secrets
from datetime import datetime, UTC
from enum import Enum
from typing import Optional
from sqlalchemy import Boolean, Column, DateTime, Integer, String
from sqlalchemy.sql import expression
from sqlmodel import SQLModel, Field
from pydantic import EmailStr, ConfigDict


class PlatformRole(str, Enum):
    """Papel do usuário no SITE, ortogonal ao `WorkspaceRole` (ADR 0026).

    São dois eixos que nunca se cruzam, e confundi-los seria o pior desfecho
    possível deste model: `WorkspaceRole` diz o que a pessoa pode fazer DENTRO de
    uma casa (e chega a `owner`, que enxerga os números daquela casa);
    `PlatformRole` diz quem opera o SITE — quem convida, quem desativa conta,
    quem lê a trilha de auditoria. Um `superadmin` não ganha um centímetro de
    visão financeira sobre workspace nenhum: `access_policy` não consulta este
    campo, e é isso que mantém de pé o ADR 0018 (privacidade por membro) e o
    0021 (recurso pessoal sem workspace).

    Persistido como texto, não como Enum nativo do Postgres, seguindo
    `WorkspaceMembership.role`. Enum nativo exige `ALTER TYPE` à mão para cada
    valor novo, e nem o `alembic check` nem o `create_all` da suíte enxergam a
    divergência — foi exatamente assim que `daily` chegou quebrado em produção
    (ver a revisão e9b2c50d7a14).
    """

    user = "user"
    admin = "admin"
    superadmin = "superadmin"


_PLATFORM_LEVELS = {"user": 0, "admin": 1, "superadmin": 2}


def platform_level(role) -> int:
    """Nível hierárquico do papel de plataforma (aceita enum ou string do banco)."""
    value = role.value if isinstance(role, PlatformRole) else str(role)
    return _PLATFORM_LEVELS.get(value, -1)


class UserBase(SQLModel):
    model_config = ConfigDict(validate_assignment=True)
    name: str = Field(index=True)
    email: EmailStr = Field(unique=True, index=True)
    is_active: bool = Field(default=True)

class User(UserBase, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    password_hash: str
    # Identificador PÚBLICO, opaco e estável da conta (ADR 0035). É o `id` que a
    # tool de perfil do MCP devolve — a OpenAI exige que ele não mude com
    # refresh, reconexão, troca de e-mail ou de nome e que nunca seja
    # reaproveitado. O `id` inteiro não serve: é sequencial (revela quantas
    # contas existem) e não é nosso para expor como identidade de terceiros.
    public_id: str = Field(
        default_factory=lambda: f"usr_{secrets.token_hex(12)}",
        sa_column=Column(String(32), nullable=False, unique=True, index=True),
    )
    # Quando a pessoa provou que o e-mail é dela. Nulo = ainda não provou (ADR 0044).
    email_verified_at: Optional[datetime] = Field(default=None, sa_type=DateTime)
    needs_onboarding: bool = Field(default=True)
    # Papel no SITE (ADR 0026). `server_default` é o valor FECHADO: conta nova —
    # venha de cadastro, convite ou OAuth — nasce sem poder nenhum de plataforma,
    # e promover é ato explícito e auditado.
    platform_role: PlatformRole = Field(
        default=PlatformRole.user,
        sa_column=Column(String(20), nullable=False, server_default="user"),
    )
    # Moeda em que os números PESSOAIS do usuário são expressos (ADR 0019).
    #
    # Existe porque o que é da pessoa não tem workspace de onde herdar a
    # moeda-base: um salário pessoal converteria diferente conforme a tela aberta,
    # e a visão global soma workspaces que podem ter bases distintas — o que o
    # ADR 0006 proíbe fazer sem uma moeda de destino declarada.
    report_currency: str = Field(
        default="BRL",
        sa_column=Column(String(3), nullable=False, server_default="BRL"),
    )
    # Foto de perfil. Os BYTES ficam no volume, endereçados pelo conteúdo
    # (`avatars/{sha[:2]}/{sha}`), pelo mesmo motivo dos anexos: o dump do
    # Postgres não deve crescer com imagem (ADR 0007/0016). Aqui fica só a
    # chave — e o tipo, porque servir a foto exige devolver o `Content-Type`
    # certo e não há de onde inferi-lo depois (a chave é um hash, sem extensão).
    avatar_key: Optional[str] = Field(
        default=None, sa_column=Column(String(128), nullable=True, index=True)
    )
    avatar_content_type: Optional[str] = Field(
        default=None, sa_column=Column(String(32), nullable=True)
    )
    # --- Preferências do aviso de vencimento (ADR 0033) ---
    #
    # Quantos dias antes sai o PRIMEIRO aviso. Os outros três são fixos — na
    # véspera, no dia e no dia seguinte ao vencimento (`ReminderMilestone`); só a
    # antecedência do primeiro é escolha. Escolher 1 não gera aviso duplicado: a
    # véspera atende esse dia sozinha (ver `due_reminder_service.marco_de`).
    notify_days_before: int = Field(
        default=3,
        sa_column=Column(Integer, nullable=False, server_default="3"),
    )
    # E-mail DESLIGADO por padrão, e isso é decisão, não descuido: ninguém pediu
    # e-mail, e ligá-lo sozinho é spam. Fica à mão porque é o único canal que
    # alcança um iPhone sem o app instalado (ADR 0033, item 7).
    notify_by_email: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=expression.false()),
    )
    # O payload do push é cifrado ponta a ponta — o serviço de push não lê. A
    # exposição real é a TELA DE BLOQUEIO, onde qualquer um que olhe o aparelho
    # lê o que chegou. Num app cujos ADRs 0018 e 0021 tratam a vida financeira
    # como privada, o padrão não pode ser gritar quanto se deve.
    notify_show_amount: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=expression.false()),
    )

    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC), sa_type=DateTime)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC), sa_type=DateTime)
    deleted_at: Optional[datetime] = Field(default=None, sa_type=DateTime)

    @property
    def avatar_version(self) -> Optional[str]:
        """Token de cache da foto, derivado da chave (que é o hash do conteúdo).

        Mora aqui, e não em `services/avatar_storage`, porque `UserResponse` lê
        por atributo (`from_attributes`) e o serviço já importa este módulo —
        pôr a derivação lá e chamá-la daqui fecharia um ciclo de import.
        """
        return avatar_version_de(self.avatar_key)


def avatar_version_de(avatar_key: Optional[str]) -> Optional[str]:
    """Os 8 primeiros caracteres do SHA-256, que é o fim da chave.

    Função solta porque a listagem de membros monta o schema a partir de uma
    consulta, sem instanciar `User`.
    """
    if not avatar_key:
        return None
    return avatar_key.rsplit("/", 1)[-1][:8]
