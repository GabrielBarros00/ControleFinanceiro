# Architecture Decision Records (ADRs)

Cada ADR registra **uma decisão** relevante do projeto: o contexto, a decisão tomada e as consequências. Servem para não re-discutir o que já foi decidido e para explicar *por que* o código é como é. São imutáveis — uma decisão que muda vira um novo ADR que supersede o anterior.

## Índice

| # | Decisão | Tema |
|---|---|---|
| [0001](0001-alocacao-monetaria-em-centavos.md) | Alocação monetária em centavos, resto aos primeiros participantes | Integridade de dinheiro |
| [0002](0002-statement-id-derivado-no-servidor.md) | `statement_id` é exclusivamente derivado no servidor | Segurança / faturas |
| [0003](0003-politica-de-status-financeiros.md) | Política de status e imutabilidade de despesa paga | Máquina de estados |
| [0004](0004-origem-de-pagamento-por-pagador.md) | Origem do pagamento é por pagador, não global | Modelo de pagamento |
| [0005](0005-alembic-unica-interface-de-schema.md) | Alembic é a única interface de evolução de schema | Migrações |
| [0006](0006-moeda-base-brl-sem-soma-mista.md) | Moeda-base por workspace; sem soma de moedas diferentes | Consultas / moeda |
| [0007](0007-anexos-fora-do-banco-com-hash.md) | Anexos: metadados + hash no banco; conteúdo fora do banco em prod | Anexos |
| [0008](0008-importacao-em-lote-auditavel.md) | Importação CSV em lote auditável, decisão por linha | Importação |
| [0009](0009-acertos-sem-sobrepagamento.md) | Acertos sem sobrepagamento; terceiros só admin+ | Dívidas |
| [0010](0010-commit-unico-por-request.md) | Serviços fazem `flush()`; commit único na rota | Transações |
| [0011](0011-ciclo-de-fatura-e-pagamento.md) | Ciclo da fatura (aberta→fechada→paga) e pagamento fora da Transaction | Cartões |
| [0012](0012-recorrencia-com-snapshot-e-meses-de-calendario.md) | Recorrência materializa despesa completa; meses de calendário | Recorrência |
| [0013](0013-sessoes-de-refresh-e-hardening-de-producao.md) | Sessões de refresh persistidas e hardening de produção | Segurança |
| [0014](0014-consultas-moeda-e-experiencia.md) | Consultas financeiras, moeda-base e experiência | Relatórios / UX |
| [0015](0015-conversao-na-entrada-e-taxa-cruzada.md) | Conversão na entrada pela taxa cruzada da moeda-base (supersede 0006) | Consultas / moeda |
| [0016](0016-armazenamento-de-anexos-em-volume.md) | Armazenamento de anexos em volume: endereçado por conteúdo, com dedup (implementa 0007) | Anexos |
| [0017](0017-orcamento-com-escopo-casa-ou-pessoal.md) | Orçamento tem escopo: meta da casa ou meta pessoal (privada) | Orçamento / UX |
| [0018](0018-privacidade-papel-e-acesso-financeiro.md) | Papel (o que faço) separado de acesso financeiro (o que vejo); invisível responde 404 | Privacidade / segurança |
| [0019](0019-propriedade-pessoal-com-compartilhamento.md) | ~~Renda/cartão/conta/financiamento são da PESSOA; workspace só por compartilhamento explícito~~ (superseded por 0021) | Propriedade / privacidade |
| [0020](0020-visao-global-e-quatro-numeros.md) | Início global e pessoal; consumo × caixa × a pagar × resultado; workspace na URL | Informação / navegação |
| [0021](0021-recurso-pessoal-sem-workspace.md) | Recurso pessoal não tem `workspace_id`; acesso financeiro completo não o alcança (supersede 0019) | Propriedade / privacidade |
| [0022](0022-caixa-efetivo.md) | Caixa é quando o dinheiro se move; o `cash_out` antigo vira `paid_in_transactions` | Relatórios / caixa |
| [0023](0023-saldo-de-fatura-arquivo-e-data-efetiva.md) | Fatura tem saldo cumulativo; arquivar preserva o histórico; caixa converte pela data efetiva e o app tem um fuso único | Integridade financeira |
| [0024](0024-fatura-na-moeda-do-cartao.md) | Fatura é denominada na moeda do CARTÃO; o lançamento tem perna contábil e perna de fatura | Cartões / moeda |
| [0025](0025-data-civil-e-instante.md) | Data civil vira instante ancorado ao MEIO-DIA local (`civil_instant`), par de `local_day` | Datas / fuso |
| [0026](0026-papel-de-plataforma-e-cadastro-por-convite.md) | `platform_role` opera o SITE e não toca `access_policy`; cadastro por convite com janela de bootstrap; configuração em runtime | Plataforma / privacidade |
| [0027](0027-acertos-na-camada-global.md) | Acertos existem em `/me/*` e no workspace; a global é `involved_only`, agrupa sem compensar, e a escrita continua sendo de UMA casa | Acertos / navegação |
| [0028](0028-propriedade-do-espaco-e-transferencia.md) | O dono é a membership `owner` (não quem criou); propriedade se transfere; o admin não pode desativar dono e deixar espaço órfão | Propriedade / plataforma |
| [0029](0029-liquidacao-competencia-e-caixa.md) | `settled_at` é quando o dinheiro saiu; o lançamento só vira caixa ao ser pago, e o que falta pagar vive em Contas a pagar | Caixa / integridade |
| [0030](0030-recorrencia-revisada-e-com-fim.md) | Editar recorrência é planejar, revisar e aplicar por linha (a data acompanha); e a série pode ter `end_date` | Recorrência / UX |
| [0031](0031-acerto-de-mes-e-acerto-de-acumulado.md) | Acerto fecha um mês ou abate o acumulado, e a tela diz qual; o saldo acumulado é a soma aberta dos meses e a conta fecha | Acertos / integridade |
| [0032](0032-deslocamento-de-fatura-declarado.md) | A fatura é composta pela data em que o emissor PROCESSA a compra: `statement_shift` corrige o destino sem mover a competência | Cartões / integridade |
| [0033](0033-aviso-de-vencimento.md) | Avisa conta a pagar, fatura e financiamento em D-3/no dia/D+1; sino sempre, push se ativado; a permissão se pede uma vez e só depois de explicar | Notificações / UX |
| [0034](0034-saldo-caixa-e-previsao.md) | Saldo, caixa e previsão: quatro eixos, quatro fontes de verdade | Caixa / previsão |
| [0035](0035-integracao-com-agentes-de-ia-mcp.md) | Agentes de IA falam com o app por MCP em `/mcp`, com OAuth 2.1 próprio (PKCE, CIMD/DCR), identidade só do token, comandos compartilhados com o REST, idempotência por chave e confirmação de massa por token do servidor | Integração / segurança |
| [0036](0036-desfazer-importacao.md) | Desfazer importação exclui o que o lote criou, com as regras da exclusão e tudo ou nada; uma linha é "já importada" enquanto o lançamento dela existe | Importação |
| [0037](0037-importacao-de-extrato-de-conta.md) | Extrato de conta: o sinal é preservado e cada linha vira o que é (despesa, renda, transferência ou pagamento de fatura), pelo comando da tela; desfazer estorna só o pagamento que o extrato criou | Importação / contas |
| [0038](0038-estabelecimento.md) | Estabelecimento é vocabulário do espaço, com apelidos do extrato; o lançamento novo se liga sozinho só por apelido igual ao título, e parecido vira pergunta | Lançamentos / relatórios |
| [0039](0039-assinaturas.md) | Assinatura é uma recorrência marcada (plano, teste grátis, benefícios, provedor = estabelecimento); o custo por mês é calculado no servidor | Recorrência |
| [0040](0040-item-da-nota-com-medida.md) | O item da nota tem medida: unidade (un, kg, g, l, ml, m), preço unitário com 4 casas e conferência com tolerância de 1 centavo; obrigatório só ao adicionar item | Lançamento |
| [0041](0041-edicao-parcial-completada-pelo-comando.md) | A edição parcial que mexe no dinheiro é completada pelo comando com a divisão gravada: valor na moeda da compra, reconversão na mesma proporção, total novo só onde há um jeito de repartir | Lançamento / moeda |
| [0042](0042-janela-de-reapresentacao-do-refresh.md) | Reapresentar o refresh até 30 s depois da rotação, com a sucessora viva, devolve a sessão vigente (mesmo `jti`); fora da janela, ou depois de logout/troca de senha, continua revogando a família | Sessão / segurança |
| [0043](0043-driver-postgresql-psycopg3.md) | PostgreSQL usa Psycopg 3 explicitamente, preservando URLs legadas e sessões síncronas | Banco / plataforma |
| [0045](0045-access-token-preso-a-sessao.md) | O access token leva a sessão (`sid`) e deixa de valer junto com ela; os WebSockets da sessão são fechados | Sessão / segurança |
| [0044](0044-posse-do-email-da-conta.md) | Convite por e-mail só pode ser aceito no app por quem provou a posse do endereço; o Google devolve a conta ao dono do e-mail | Conta / segurança |

## Escrevendo um novo ADR

1. Crie `docs/adr/NNNN-titulo-curto.md` (próximo número disponível).
2. Estrutura: **título** (a decisão em uma frase), **contexto** (o problema/força), **decisão** (o que foi escolhido), **consequências** (o que muda e o que fica de fora).
3. Se substituir um ADR anterior, referencie-o e marque o antigo como *superseded*.
