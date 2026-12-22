"""Visão GLOBAL e pessoal: o mês da pessoa somando todos os workspaces (ADR 0020).

O "Início" era a dashboard de um workspace disfarçada de tela pessoal: lia o
`currentWorkspaceId` guardado no navegador e misturava "minha parte" com "toda a
casa". Quem participa de dois workspaces não tinha lugar nenhum que respondesse
"quanto eu ganhei, quanto consumi e quanto tenho a pagar **no total**".

Cinco números que o app confundia num só — e que aqui são explícitos:

| Número                | Fórmula                              | Pergunta que responde         |
|-----------------------|--------------------------------------|-------------------------------|
| **Consumo**           | Σ dos meus `TransactionSplit`        | quanto do gasto foi meu       |
| **Adiantado**         | Σ dos meus `TransactionPayer`        | quanto eu assumi nas despesas |
| **A pagar/receber**   | consumo − adiantado, por workspace   | quanto acerto com quem        |
| **Resultado**         | renda − consumo                      | sobrou ou faltou no mês       |
| **Caixa (in/out)**    | `CashFlowService` (ADR 0022)         | quando o dinheiro se moveu    |

O app só calculava consumo e resultado, e "Seu saldo" no Início era um nome errado
para o resultado do período (não é saldo bancário, e nunca foi).

**Adiantado ≠ caixa.** O campo hoje chamado `paid_in_transactions` já se chamou
`cash_out`, e o nome era falso: a compra no cartão entrava nele no mês do
lançamento, com o dinheiro ainda na conta, e o pagamento da fatura não entrava em
lugar nenhum. Ele é o número certo para o ACERTO (quem assumiu o quê) e continua
recortado por workspace; o caixa efetivo é global e vive no `CashFlowService`.

**Moeda:** somar workspaces com moedas-base diferentes viola o ADR 0006. O
destino é `User.report_currency`, e o que não converte fica de fora com contagem —
mesma política do `excluded_foreign_count`.

**Não se compensa dívida entre workspaces.** Dever 100 na casa e ter 100 a receber
no rateio da viagem não é o mesmo que estar quitado: são pessoas e acordos
diferentes. Os saldos são agrupados POR workspace, e o total é informativo.
"""
import calendar
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from sqlmodel import Session, func, select

from app.domain.access_policy import involvement_filter
from app.domain.dates import civil_day, local_day, month_bounds_utc, month_key, today_local
from app.domain.query_policy import (
    REALIZED_STATUSES,
    workspace_base_currency,
    workspaces_do_usuario,
)
from app.models.credit_card import CreditCard, StatementStatus
from app.models.financing import AmortizationInstallment, Financing, FinancingStatus
from app.models.income import Income
from app.models.transaction import Transaction, TransactionPayer, TransactionSplit
from app.models.user import User
from app.models.workspace import Workspace
from app.services.cashflow_service import CashFlowService, CashMovement
from app.services.credit_card_service import CreditCardService
from app.services.debt_service import DebtService
from app.services.money_conversion import ZERO, ConversorPorData, converte
from app.services.payables_service import PayablesService


@dataclass
class _Periodo:
    """O que a visão lê do banco para um ou mais meses, já separado por mês."""

    workspaces: List[Workspace]
    moeda_base: Dict[int, str]
    movimentos: Dict[str, List[CashMovement]]
    renda: Dict[str, Tuple[Decimal, int]]
    #: (workspace, mês, moeda) → soma. Só a moeda-base da casa entra na conta.
    consumo: Dict[Tuple[int, str, str], Decimal]
    adiantado: Dict[Tuple[int, str, str], Decimal]


class OverviewService:
    @staticmethod
    def report_currency(db: Session, user_id: int) -> str:
        usuario = db.get(User, user_id)
        return (usuario.report_currency if usuario and usuario.report_currency else "BRL")

    @staticmethod
    def _converte(
        db: Session, valor: Decimal, de: str, para: str, quando: date
    ) -> Optional[Decimal]:
        """`None` quando não há taxa: o valor fica FORA da soma e é contado como
        excluído, em vez de entrar com uma conversão inventada (ADR 0006).

        A regra mora em `money_conversion.converte` desde que o caixa efetivo
        passou a usá-la; aqui fica o apelido, para as chamadas existentes.
        """
        return converte(db, valor, de, para, quando)

    # ------------------------------------------------------------------
    @staticmethod
    def get_ledger(
        db: Session,
        user_id: int,
        target_month: date,
        currency: Optional[str] = None,
        *,
        sources: Optional[List[str]] = None,
        workspace_id: Optional[int] = None,
        card_id: Optional[int] = None,
        counterparty_id: Optional[int] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """Extrato global: as LINHAS que compõem o caixa do mês.

        A Visão global tinha os totais e o detalhamento por origem, mas nenhuma
        forma de chegar aos movimentos. Como isto usa o mesmo
        `CashFlowService.list_movements` que alimenta `get_overview`, o extrato e
        o total não têm como divergir — o defeito clássico de relatório em que o
        drill-down é uma segunda consulta parecida.
        """
        destino = currency or OverviewService.report_currency(db, user_id)
        primeiro = date(target_month.year, target_month.month, 1)
        inicio, fim = month_bounds_utc(primeiro)

        movimentos = CashFlowService.list_movements(
            db, user_id, destino, inicio, fim,
            sources=sources, workspace_id=workspace_id,
        )
        # Filtros de recorte fino aplicados sobre as linhas: são atributos do
        # movimento, não das seis consultas.
        if card_id is not None:
            movimentos = [m for m in movimentos if m.card_id == card_id]
        if counterparty_id is not None:
            movimentos = [m for m in movimentos if m.counterparty_id == counterparty_id]

        entrada = ZERO
        saida = ZERO
        excluidos = 0
        for mov in movimentos:
            if mov.converted is None:
                excluidos += 1
            elif mov.direction == "in":
                entrada += mov.converted
            else:
                saida += mov.converted

        # Mais recentes primeiro: um extrato se lê de cima para baixo.
        movimentos.sort(key=lambda m: (m.occurred_on, m.reference_id or 0), reverse=True)
        pagina = movimentos[offset : offset + limit]
        rotulos = CashFlowService.resolve_labels(db, pagina)

        return {
            "currency": destino,
            "month": month_key(target_month),
            "total": len(movimentos),
            "cash_in": entrada,
            "cash_out": saida,
            "net_cash": entrada - saida,
            "excluded_foreign_count": excluidos,
            "entries": [
                {
                    "source": m.source,
                    "direction": m.direction,
                    "occurred_on": m.occurred_on,
                    "amount": m.amount,
                    "currency": m.currency,
                    "converted_amount": m.converted,
                    "title": m.title,
                    "workspace_id": m.workspace_id,
                    "workspace_name": rotulos["workspaces"].get(m.workspace_id),
                    "card_id": m.card_id,
                    "financing_id": m.financing_id,
                    "counterparty_id": m.counterparty_id,
                    "counterparty_name": rotulos["users"].get(m.counterparty_id),
                    "reference_id": m.reference_id,
                }
                for m in pagina
            ],
        }

    # ------------------------------------------------------------------
    @staticmethod
    def _renda_de_competencia(
        db: Session, user_id: int, destino: str, inicio: datetime, fim: datetime
    ) -> Dict[str, Tuple[Decimal, int]]:
        """Renda de cada MÊS na moeda de destino: `{mês: (total, quantas ficaram de fora)}`.

        Competência, não caixa (ADR 0034): entra tudo que era para entrar no mês,
        recebido ou não. Cancelada não entra — a pessoa já disse que não vem.

        A janela é sobre `received_at`, que é a data de competência, e é a MESMA de
        `GET /me/income?month=`: se as duas divergissem, a soma do topo do Seu mês
        não fecharia com a lista que ela abre.

        Conversão pela data de competência de cada linha, e o que não converte não
        vira zero (ADR 0006) — vira contagem.
        """
        linhas = db.exec(
            select(Income.amount, Income.currency, Income.received_at)
            .where(Income.user_id == user_id)
            .where(Income.deleted_at.is_(None))
            .where(Income.cancelled_at.is_(None))
            .where(Income.received_at >= inicio)
            .where(Income.received_at <= fim)
        ).all()
        conv = ConversorPorData(db, destino)
        por_mes: Dict[str, Tuple[Decimal, int]] = {}
        for valor, moeda, quando in linhas:
            dia = local_day(quando)
            total, excluidas = por_mes.get(month_key(dia), (ZERO, 0))
            convertido = conv(valor or ZERO, moeda, dia)
            if convertido is None:
                excluidas += 1
            else:
                total += convertido
            por_mes[month_key(dia)] = (total, excluidas)
        return por_mes

    # ------------------------------------------------------------------
    @staticmethod
    def _ler_periodo(
        db: Session, user_id: int, destino: str, inicio: datetime, fim: datetime, meses: List[str]
    ) -> _Periodo:
        """Tudo que `get_overview` lê do banco e que depende do mês, de uma vez.

        Um relatório de 6 meses fazia as mesmas 11 consultas seis vezes. O mês de cada
        linha é o do dia LOCAL, a mesma fronteira de `month_bounds_utc`.
        """
        workspaces = workspaces_do_usuario(db, user_id)

        def _somas(origem, coluna) -> Dict[Tuple[int, str, str], Decimal]:
            return {
                (ws_id, mes, moeda): total
                for ws_id, mes, moeda, total in db.exec(
                    select(
                        Transaction.workspace_id, Transaction.billing_month,
                        Transaction.currency, func.sum(coluna),
                    )
                    .select_from(origem)
                    .join(Transaction, Transaction.id == origem.transaction_id)
                    .where(Transaction.workspace_id.in_([ws.id for ws in workspaces]))
                    .where(Transaction.billing_month.in_(meses))
                    .where(Transaction.deleted_at.is_(None))
                    .where(Transaction.status.in_(REALIZED_STATUSES))
                    .where(origem.user_id == user_id)
                    .group_by(
                        Transaction.workspace_id, Transaction.billing_month, Transaction.currency
                    )
                ).all()
            }

        movimentos: Dict[str, List[CashMovement]] = {}
        for mov in CashFlowService.list_movements(db, user_id, destino, inicio, fim):
            movimentos.setdefault(month_key(mov.occurred_on), []).append(mov)

        return _Periodo(
            workspaces=workspaces,
            moeda_base={ws.id: workspace_base_currency(db, ws.id) for ws in workspaces},
            movimentos=movimentos,
            renda=OverviewService._renda_de_competencia(db, user_id, destino, inicio, fim),
            consumo=_somas(TransactionSplit, TransactionSplit.computed_amount),
            adiantado=_somas(TransactionPayer, TransactionPayer.amount),
        )

    # ------------------------------------------------------------------
    @staticmethod
    def get_overview(
        db: Session,
        user_id: int,
        target_month: date,
        currency: Optional[str] = None,
        *,
        com_acertos: bool = True,
        periodo: Optional[_Periodo] = None,
    ) -> Dict[str, Any]:
        """O mês da PESSOA, somando todos os workspaces dela.

        `com_acertos=False` pula o ledger de dívidas, e `to_pay`/`to_receive`
        voltam zerados — **só use se não for lê-los**. Existe por causa do custo:
        `DebtService.get_workspace_debts` varre o histórico INTEIRO do workspace e
        não depende do mês pedido, então `get_series`, que chama isto uma vez por
        mês do período, recalculava o mesmo ledger 24 vezes por workspace no teto,
        para descartar o resultado — ele não expõe acerto nenhum. Com 2.160
        lançamentos em 2 workspaces isso era a diferença entre 720 ms e 190 ms num
        backend de UM worker, onde meio segundo bloqueia todo mundo.
        """
        destino = currency or OverviewService.report_currency(db, user_id)
        mes = month_key(target_month)
        primeiro = date(target_month.year, target_month.month, 1)
        # A janela é o mês de CALENDÁRIO LOCAL convertido para UTC, não um
        # `datetime.combine` ingênuo: as colunas guardam instantes UTC, e a
        # versão anterior tirava do mês uma renda recebida às 22h do dia 31 em
        # São Paulo — gravada como 01/08 01:00Z.
        inicio, fim = month_bounds_utc(primeiro)

        # `get_series` já leu o período inteiro; o mês avulso é um período de um mês.
        periodo = periodo or OverviewService._ler_periodo(
            db, user_id, destino, inicio, fim, [mes]
        )

        # --- Caixa efetivo (ADR 0022) ------------------------------------------
        fluxo = CashFlowService.agrega(periodo.movimentos.get(mes, []))
        excluidos = fluxo["excluded_foreign_count"]

        # --- Renda por COMPETÊNCIA (ADR 0034) ----------------------------------
        # `income` era o `income` do `CashFlowService`, ou seja, caixa. Enquanto
        # `Income` tinha uma data só isso não se notava; com renda prevista, notava
        # muito: `result = income − consumption` passaria a subtrair um consumo de
        # competência de uma renda de caixa, e o salário do dia 30 zerava o
        # resultado do mês inteiro até cair na conta.
        #
        # Aqui `income` é a renda DO MÊS — recebida ou ainda prevista, cancelada
        # não —, o mesmo recorte da tela de Rendas. Quanto de fato entrou continua
        # respondido, e agora só, por `cash_in_breakdown.income`.
        renda_total, renda_excluida = periodo.renda.get(mes, (ZERO, 0))
        excluidos += renda_excluida

        # --- Consumo, adiantamento e acertos, workspace a workspace ------------
        consumo_total = ZERO
        adiantado_total = ZERO
        por_workspace: List[Dict[str, Any]] = []
        a_pagar_total = ZERO
        a_receber_total = ZERO

        for ws in periodo.workspaces:
            base = periodo.moeda_base[ws.id]

            consumo = periodo.consumo.get((ws.id, mes, base), ZERO)

            # ADIANTADO NOS LANÇAMENTOS — o que eu assumi nas despesas desta casa.
            # Sem ele não dá para dizer "consumi 300 mas paguei 500, tenho 200 a
            # receber": o app só sabia falar de consumo.
            #
            # Este número CHAMAVA-SE `cash_out` e não era caixa (ADR 0022): a
            # compra no cartão entra aqui no mês do lançamento, com o dinheiro
            # ainda na conta, e o pagamento da fatura não entra em lugar nenhum.
            # Ele continua sendo o número certo PARA O ACERTO — que é sobre quem
            # assumiu o quê, não sobre quando o dinheiro saiu —, e por isso é o que
            # fecha `to_pay`/`to_receive` por workspace. O caixa de verdade é
            # global e vem do `CashFlowService`.
            adiantado = periodo.adiantado.get((ws.id, mes, base), ZERO)

            consumo_conv = OverviewService._converte(db, consumo, base, destino, primeiro)
            adiantado_conv = OverviewService._converte(db, adiantado, base, destino, primeiro)

            # Acerto entre pessoas: o ledger COMPLETO do workspace (o pareamento
            # precisa de todos os saldos) recortado nas linhas que me envolvem.
            # É a parte cara daqui — ver `com_acertos` no docstring.
            if com_acertos:
                saldos = DebtService.get_workspace_debts(db, ws.id, viewer_user_id=user_id)
                devo = sum(
                    (d["amount"] for d in saldos if d["debtor_id"] == user_id), ZERO
                )
                recebo = sum(
                    (d["amount"] for d in saldos if d["creditor_id"] == user_id), ZERO
                )
                devo_conv = OverviewService._converte(db, devo, base, destino, primeiro)
                recebo_conv = OverviewService._converte(db, recebo, base, destino, primeiro)
            else:
                devo_conv = recebo_conv = ZERO

            # Sem cotação, o workspace INTEIRO fica de fora e é contado — inclusive
            # quando o que não converte é só o saldo. A versão anterior escrevia
            # `_converte(...) or ZERO` nos dois saldos, e o `or` engolia o `None`
            # sem incrementar `excluidos`: uma dívida em aberto de USD 100 de um mês
            # anterior, num mês corrente sem lançamento novo, virava `to_pay = 0`
            # com `excluded_foreign_count = 0`. Omitir um lançamento avisando é a
            # política do ADR 0006; dizer "você não deve nada" a quem deve é outra
            # coisa.
            if any(v is None for v in (consumo_conv, adiantado_conv, devo_conv, recebo_conv)):
                excluidos += 1
                continue

            consumo_total += consumo_conv
            adiantado_total += adiantado_conv
            a_pagar_total += devo_conv
            a_receber_total += recebo_conv

            # Workspace sem movimento nenhum não vira linha na tela: a seção "Por
            # workspace" listava TODAS as casas da pessoa, com zeros, e por isso o
            # estado vazio ("Nenhum movimento neste mês") era inalcançável para
            # quem tem mais de um workspace.
            if all(
                v == ZERO
                for v in (consumo_conv, adiantado_conv, devo_conv, recebo_conv)
            ):
                continue

            por_workspace.append({
                "workspace_id": ws.id,
                "workspace_name": ws.name,
                "base_currency": base,
                "consumption": consumo_conv,
                "paid_in_transactions": adiantado_conv,
                "to_pay": devo_conv,
                "to_receive": recebo_conv,
            })

        # Contas a pagar (ADR 0029): o que ainda NÃO virou caixa. Fica ao lado do
        # caixa de propósito — "saiu R$ 2.000 e ainda faltam R$ 800" é a leitura
        # que o mês pede, e o número antigo (só o que saiu) era metade da resposta.
        # `com_acertos=False` também o pula: `get_series` chama isto uma vez por
        # mês e não expõe pendência nenhuma.
        pendencias = (
            PayablesService.totals(db, user_id, target_month, destino)
            if com_acertos
            else {"payables_total": ZERO, "payables_count": 0, "payables_overdue": ZERO}
        )

        return {
            "month": mes,
            "currency": destino,
            # --- Competência: de quem é o gasto, de que mês é a renda ------------
            # `income` é a renda DO MÊS — recebida ou prevista (ADR 0034). Quanto
            # de fato entrou está em `cash_in_breakdown.income`, logo abaixo, e os
            # dois números divergem de propósito enquanto o salário não cai.
            "income": renda_total,
            "consumption": consumo_total,
            # O que eu assumi nos lançamentos. Era `cash_out` e não era caixa
            # (ADR 0022) — o nome novo diz o que o número sempre mediu.
            "paid_in_transactions": adiantado_total,
            # Resultado do mês: renda − CONSUMO (não − caixa). O que eu adiantei
            # por outra pessoa não é gasto meu; é crédito a receber.
            "result": renda_total - consumo_total,
            # --- Caixa: quando o dinheiro se moveu ------------------------------
            # Global, sem recorte por workspace: pagamento de fatura e parcela de
            # financiamento não moram em workspace nenhum, e forçá-los num
            # reintroduziria a premissa que o ADR 0021 removeu.
            "cash_in": fluxo["cash_in"],
            "cash_out": fluxo["cash_out"],
            "net_cash": fluxo["net_cash"],
            "cash_out_breakdown": fluxo["cash_out_breakdown"],
            "cash_in_breakdown": fluxo["cash_in_breakdown"],
            # --- Acerto entre pessoas -------------------------------------------
            "to_pay": a_pagar_total,
            "to_receive": a_receber_total,
            # Por workspace, NUNCA compensado entre eles: dever na casa e ter a
            # receber na viagem envolve pessoas e acordos diferentes.
            "by_workspace": por_workspace,
            # --- Contas a pagar --------------------------------------------------
            **pendencias,
            "excluded_foreign_count": excluidos,
        }

    # ------------------------------------------------------------------
    @staticmethod
    def get_series(
        db: Session, user_id: int, months: int = 6, currency: Optional[str] = None
    ) -> Dict[str, Any]:
        """Os últimos `months` meses da PESSOA — o relatório que não existia.

        Relatórios sempre foram de um workspace: eles respondem "quanto esta casa
        gastou". Nenhuma tela respondia "como está o MEU ano" — renda contra
        consumo, resultado mês a mês, e quanto de mim foi para cada casa. Quem
        participa de dois workspaces tinha de somar de cabeça, e depois do ADR
        0021 (renda fora do workspace) nem isso era possível: os Relatórios não
        falam mais de renda.

        Reusa `get_overview` mês a mês em vez de reescrever as agregações: é a
        mesma definição de consumo, caixa e acerto, então as duas telas não têm
        como divergir. A leitura do banco é uma só para o período (`_ler_periodo`).

        A participação por workspace é acumulada no PERÍODO: é ela que responde
        "quanto do meu ano foi para a Casa e quanto foi para a Viagem".
        """
        destino = currency or OverviewService.report_currency(db, user_id)
        hoje = today_local()

        serie: List[Dict[str, Any]] = []
        por_workspace: Dict[int, Dict[str, Any]] = {}
        totais = {
            "income": ZERO, "consumption": ZERO, "result": ZERO,
            "cash_in": ZERO, "cash_out": ZERO, "net_cash": ZERO,
        }
        excluidos = 0

        inicios = []
        for passo in range(months - 1, -1, -1):
            ano, mes_num = hoje.year, hoje.month - passo
            while mes_num <= 0:
                mes_num += 12
                ano -= 1
            inicios.append(date(ano, mes_num, 1))
        periodo = OverviewService._ler_periodo(
            db, user_id, destino,
            month_bounds_utc(inicios[0])[0], month_bounds_utc(inicios[-1])[1],
            [month_key(d) for d in inicios],
        )

        for primeiro in inicios:
            # Sem o ledger de acertos: ele é global (não muda com o mês) e este
            # relatório não expõe a pagar/receber. Ver `com_acertos`.
            mes = OverviewService.get_overview(
                db, user_id, primeiro, currency=destino, com_acertos=False, periodo=periodo
            )
            serie.append({
                "month": mes["month"],
                "income": mes["income"],
                "consumption": mes["consumption"],
                "result": mes["result"],
                "cash_in": mes["cash_in"],
                "cash_out": mes["cash_out"],
                "net_cash": mes["net_cash"],
            })
            for chave in totais:
                totais[chave] += mes[chave]
            excluidos += mes["excluded_foreign_count"]

            for linha in mes["by_workspace"]:
                acumulado = por_workspace.setdefault(linha["workspace_id"], {
                    "workspace_id": linha["workspace_id"],
                    "workspace_name": linha["workspace_name"],
                    "consumption": ZERO,
                })
                acumulado["consumption"] += linha["consumption"]

        participacao = sorted(
            por_workspace.values(), key=lambda w: w["consumption"], reverse=True
        )
        return {
            "currency": destino,
            "months": serie,
            "totals": totais,
            "by_workspace": participacao,
            "excluded_foreign_count": excluidos,
        }

    # ------------------------------------------------------------------
    @staticmethod
    def get_commitments(db: Session, user_id: int, currency: Optional[str] = None) -> Dict[str, Any]:
        """Compromissos financeiros da PESSOA, **separados por prazo**.

        O "Total a pagar" antigo somava a próxima fatura do cartão com o principal
        INTEIRO em aberto de cada financiamento. Um número que junta o que vence em
        cinco dias com o que vence em quinze anos não responde a nenhuma pergunta:
        não é o que preciso ter em caixa este mês nem o quanto devo ao todo.

        Os cinco números que substituem aquele um:

        | Campo                | Responde                                          |
        |----------------------|---------------------------------------------------|
        | `overdue`            | o que já venceu e não foi pago                    |
        | `due_this_month`     | o que preciso pagar ainda neste mês               |
        | `next_installments`  | o que vem nos próximos meses, parcela a parcela   |
        | `outstanding_total`  | o tamanho da dívida (principal em aberto + fatura)|
        | `monthly_commitment` | quanto do meu mês já está comprometido            |

        O recorte é `owner_user_id == eu`, sem passar por workspace nenhum
        (ADR 0021) — antes o filtro era `workspace_id.in_(meus workspaces)` E o
        dono, e sair de um workspace tirava o próprio cartão da lista.
        """
        destino = currency or OverviewService.report_currency(db, user_id)
        # `today_local()`, a MESMA referência de `CreditCardService.is_overdue`.
        # O ponto do comentário original continua valendo — as duas
        # classificações têm de concordar, senão a fatura é "vencida" para uma e
        # "vence neste mês" para a outra e o valor entra nos dois totais. O que
        # mudou é a âncora: era UTC, e em fuso negativo isso antecipava a virada
        # do dia em três horas para quem olhava o calendário local.
        hoje = today_local()
        fim_do_mes = date(
            hoje.year, hoje.month, calendar.monthrange(hoje.year, hoje.month)[1]
        )
        excluidos = 0

        def _conv(valor: Decimal, de: str) -> Optional[Decimal]:
            return OverviewService._converte(db, valor, de, destino, hoje)

        # --- Faturas de cartão -------------------------------------------------
        cartoes = db.exec(
            select(CreditCard)
            .where(CreditCard.owner_user_id == user_id)
            .where(CreditCard.deleted_at.is_(None))
        ).all()
        faturas: List[Dict[str, Any]] = []
        vencido = ZERO
        vence_no_mes = ZERO
        saldo_devedor = ZERO
        for card in cartoes:
            overview = CreditCardService.card_overview(db, card)
            # TODA fatura não paga com valor, não só a "que pede atenção": duas
            # faturas em aberto (a vencida e a do ciclo) são duas obrigações.
            for stmt in overview["statements"]:
                if stmt.status == StatementStatus.paid:
                    continue
                # O total já veio agrupado no `card_overview`; recalcular aqui era
                # um SUM por fatura aberta, logo depois de o mesmo número sair de lá.
                valor = overview["total_by_statement"][stmt.id]
                if valor <= ZERO:
                    continue
                convertido = _conv(valor, card.currency)
                if convertido is None:
                    excluidos += 1
                    continue
                atrasada = CreditCardService.is_overdue(stmt)
                vencimento = civil_day(stmt.due_date)
                saldo_devedor += convertido
                if atrasada:
                    vencido += convertido
                elif vencimento <= fim_do_mes:
                    vence_no_mes += convertido
                faturas.append({
                    "card_id": card.id,
                    "card_name": card.name,
                    "statement_id": stmt.id,
                    "month": stmt.month,
                    "due_date": stmt.due_date,
                    "amount": convertido,
                    "is_overdue": atrasada,
                })

        # --- Financiamentos ----------------------------------------------------
        financiamentos = db.exec(
            select(Financing)
            .where(Financing.owner_user_id == user_id)
            .where(Financing.deleted_at.is_(None))
            .where(Financing.status == FinancingStatus.active)
        ).all()
        fins: List[Dict[str, Any]] = []
        proximas: List[Dict[str, Any]] = []
        comprometimento = ZERO
        for fin in financiamentos:
            em_aberto = db.exec(
                select(AmortizationInstallment)
                .where(AmortizationInstallment.financing_id == fin.id)
                .where(AmortizationInstallment.is_paid.is_(False))
                .order_by(AmortizationInstallment.due_date)
            ).all()
            if not em_aberto:
                continue
            # Saldo devedor = PRINCIPAL em aberto (o que se deve hoje); a parcela
            # inclui juros, que são custo futuro e não dívida atual.
            saldo = _conv(sum((i.principal_amount for i in em_aberto), ZERO), fin.currency)
            if saldo is None:
                excluidos += 1
                continue
            saldo_devedor += saldo

            for parcela in em_aberto:
                valor = _conv(parcela.total_amount, fin.currency)
                if valor is None:
                    continue
                if parcela.due_date < hoje:
                    vencido += valor
                elif parcela.due_date <= fim_do_mes:
                    vence_no_mes += valor
                else:
                    proximas.append({
                        "financing_id": fin.id,
                        "title": fin.title,
                        "installment_number": parcela.installment_number,
                        "due_date": parcela.due_date,
                        "amount": valor,
                    })
            # A PRÓXIMA parcela é a próxima a partir de HOJE — não a primeira em
            # aberto.
            #
            # `em_aberto[0]` é a mais antiga que ninguém marcou como paga, e num
            # contrato cadastrado depois de já ter começado isso é uma data no
            # passado: a tela dizia "próxima em 31/08/2025" com mais de um ano de
            # atraso, numa seção chamada "a vencer". Quem lê conclui que o app
            # está errado — e, do jeito que estava, estava.
            #
            # O atraso não some: `vencido` acima já o soma, e `overdue_count`
            # abaixo diz quantas parcelas são.
            a_vencer = [p for p in em_aberto if p.due_date >= hoje]
            atrasadas = len(em_aberto) - len(a_vencer)
            referencia = a_vencer[0] if a_vencer else em_aberto[0]

            # Comprometimento mensal: a próxima parcela de cada financiamento ativo
            # é o que se repete todo mês.
            proxima = _conv(referencia.total_amount, fin.currency)
            if proxima is not None:
                comprometimento += proxima

            fins.append({
                "financing_id": fin.id,
                "title": fin.title,
                "outstanding": saldo,
                "next_due_date": referencia.due_date,
                # O valor da PRÓXIMA parcela: numa tela de "a vencer", o número
                # acionável é este, não o saldo devedor do contrato inteiro (que
                # aparecia em destaque — R$ 1.250.000 para um imóvel).
                "next_amount": proxima,
                "overdue_count": atrasadas,
                "remaining_installments": len(em_aberto),
            })

        faturas.sort(key=lambda f: f["due_date"])
        fins.sort(key=lambda f: f["outstanding"], reverse=True)
        proximas.sort(key=lambda p: p["due_date"])

        return {
            "currency": destino,
            "cards": faturas,
            "financings": fins,
            "overdue": vencido,
            "due_this_month": vence_no_mes,
            # Teto para a tela não virar um extrato: o resto está em Financiamentos.
            "next_installments": proximas[:12],
            "outstanding_total": saldo_devedor,
            "monthly_commitment": comprometimento,
            "excluded_foreign_count": excluidos,
        }

    # ------------------------------------------------------------------
    @staticmethod
    def get_activity(db: Session, user_id: int, limit: int = 10) -> List[Dict[str, Any]]:
        """Lançamentos recentes em que a pessoa está ENVOLVIDA, em qualquer
        workspace — mesma definição de envolvimento da política (ADR 0018)."""
        workspaces = workspaces_do_usuario(db, user_id)
        ids = [ws.id for ws in workspaces]
        if not ids:
            return []
        nomes = {ws.id: ws.name for ws in workspaces}

        linhas = db.exec(
            select(Transaction)
            .where(Transaction.workspace_id.in_(ids))
            .where(Transaction.deleted_at.is_(None))
            .where(involvement_filter(user_id))
            .order_by(Transaction.transaction_date.desc())
            .limit(limit)
        ).all()

        # A PARTE DA PESSOA em cada linha. A lista mostrava só `total_amount` — o
        # valor cheio da despesa — numa tela chamada "Onde você está envolvido",
        # que é justamente sobre a participação. Num rateio 50/50, o jantar de 200
        # aparecia como 200 para quem consumiu 100.
        #
        # `None` (e não zero) quando não há split do usuário: ele pode estar ali
        # por ter criado ou pago a despesa sem consumir nada, e zero diria que a
        # parte dele é zero em vez de "não se aplica".
        minhas_partes = {}
        if linhas:
            minhas_partes = dict(db.exec(
                select(TransactionSplit.transaction_id, TransactionSplit.computed_amount)
                .where(TransactionSplit.transaction_id.in_([t.id for t in linhas]))
                .where(TransactionSplit.user_id == user_id)
            ).all())

        return [
            {
                "id": t.id,
                "workspace_id": t.workspace_id,
                "workspace_name": nomes.get(t.workspace_id, ""),
                "title": t.title,
                "total_amount": t.total_amount,
                "my_share": minhas_partes.get(t.id),
                "currency": t.currency,
                "transaction_date": t.transaction_date,
                "status": t.status,
            }
            for t in linhas
        ]
