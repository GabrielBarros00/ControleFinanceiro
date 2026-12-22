# ADR 0045 — O access token vale enquanto a sessão dele valer

**Status:** aceito (2026-12-22)
**Relacionado:** [0013](0013-sessoes-de-refresh-e-hardening-de-producao.md) e
[0042](0042-janela-de-reapresentacao-do-refresh.md) (sessões de refresh)

## Contexto

Sair ou trocar a senha revogava só o refresh. O access token não consultava nada, e um
cookie copiado seguia abrindo o app por até 30 minutos. O WebSocket era pior: a
autorização acontece no aperto de mão, então uma conexão aberta continuava recebendo os
eventos do espaço até cair, mesmo com a conta desativada.

## Decisão

- O access token leva `sid`, que é a família da `RefreshSession`. A cada requisição e
  no aperto de mão do WebSocket, a família precisa ter uma linha viva.
- O logout revoga a família inteira, achada pelo refresh ou pelo `sid` do access.
- Ao revogar, os sockets daquela sessão (ou de todas as da pessoa, na troca de senha,
  na redefinição e na desativação) são fechados com 4401 depois do commit. Quem trocou
  a senha renova com o cookie novo e volta; quem saiu tem a renovação recusada.

## Consequências

- Cada requisição autenticada faz uma consulta a mais, pelo índice de `family_id`, na
  mesma ida ao pool de threads que já buscava o usuário.
- A rotação deixa sempre uma linha viva, então o access anterior continua valendo até
  vencer e as requisições em voo não falham.
- Um refresh reutilizado fora da janela do ADR 0042 agora derruba também o access.
- Tokens sem `sid`, emitidos antes desta mudança, são aceitos até vencer (30 min).
