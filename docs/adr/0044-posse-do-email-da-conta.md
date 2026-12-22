# ADR 0044 — Convite por e-mail só aparece no app para quem provou que o e-mail é seu

**Status:** aceito (2026-12-22)
**Relacionado:** [0026](0026-papel-de-plataforma-e-cadastro-por-convite.md) (cadastro por convite)

## Contexto

O cadastro local não confirma o e-mail. Quem tinha um convite de link podia se
cadastrar com o endereço de outra pessoa, receber no app os convites enviados a ela e
aceitá-los, entrando nas finanças de um espaço que não era o seu. Se a dona do e-mail
depois entrasse com o Google, caía nessa mesma conta, e a senha de quem a criou
continuava valendo.

## Decisão

`User.email_verified_at` registra quando a posse foi provada. São prova:

- o token de um convite enviado por e-mail (o app não o mostra a quem convidou);
- o link de redefinição de senha;
- o login do Google com `email_verified: true`. Campo ausente não vale.

Enquanto não há prova, o aviso de convite chega sem o token e pede que a pessoa abra
o link recebido no e-mail. Quando a prova chega, os avisos pendentes passam a poder
ser aceitos no app.

Se o Google autentica o dono de um e-mail cuja conta nunca provou a posse, ele assume
a conta: caem a senha, as sessões, as conexões de IA e os aparelhos inscritos.

## Consequências

- As contas existentes são consideradas provadas na migração `a9d3e7c15b20`.
- Não há e-mail de confirmação no cadastro: num servidor sem SMTP ele trancaria todo
  mundo do lado de fora. Nesse servidor, use convite por link, que não tem endereço.
- O convite de cadastro (`RegistrationInvite`) não prova nada, porque quem o cria
  recebe o link.
