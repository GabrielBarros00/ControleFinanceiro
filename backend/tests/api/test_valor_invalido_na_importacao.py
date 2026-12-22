"""Um valor inválido recusa só a sua linha, com o motivo (ADR 0008)."""
import io
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlmodel import select

from app.main import app
from app.models.transaction import Transaction
from tests.api.test_importar_extrato_de_conta import _dia, cena_fixture  # noqa: F401

client = TestClient(app)
RUINS = {
    "NaN": "valor não é um número válido",
    "Infinity": "valor não é um número válido",
    "1e30": "valor grande demais",
    "0.001": "valor menor que um centavo",
}


def _linhas():
    boa = {"title": "Mercado", "total_amount": "50.005", "transaction_date": "2026-03-01T00:00:00"}
    return [boa] + [{**boa, "title": f"Ruim {v}", "total_amount": v} for v in RUINS]


def _totais(db, ws_id):
    return [t.total_amount for t in db.exec(select(Transaction).where(Transaction.workspace_id == ws_id)).all()]


def test_leitura_do_csv_separa_a_linha_ruim(setup_data, override_get_session):
    ws, h = setup_data["ws1"], setup_data["headers1"]
    csv = "data,descricao,valor\n2026-03-01,Mercado,50.00\n" + "".join(
        f"2026-03-01,Ruim,{v}\n" for v in RUINS
    )
    res = client.post(
        f"/api/v1/workspaces/{ws.id}/imports/parse", headers=h,
        files={"file": ("e.csv", io.BytesIO(csv.encode()), "text/csv")},
        data={"date_column": "data", "description_column": "descricao", "amount_column": "valor",
              "date_format": "%Y-%m-%d"},
    )
    assert res.status_code == 200, res.text
    assert [r["title"] for r in res.json()["rows"]] == ["Mercado"]
    motivos = [s["reason"] for s in res.json()["skipped"]]
    assert len(motivos) == len(RUINS)
    assert all(motivo.startswith(esperado) for motivo, esperado in zip(motivos, RUINS.values()))


def test_gravacao_importa_a_boa_e_explica_as_ruins(db_session, setup_data, override_get_session):
    ws, h = setup_data["ws1"], setup_data["headers1"]
    base = f"/api/v1/workspaces/{ws.id}/imports"
    res = client.post(f"{base}/commit", json={"filename": "e.csv", "rows": _linhas()}, headers=h)
    assert res.status_code == 200, res.text
    assert (res.json()["imported"], res.json()["skipped"]) == (1, len(RUINS))
    assert _totais(db_session, ws.id) == [Decimal("50.01")]
    linhas = client.get(f"{base}/{res.json()['batch_id']}", headers=h).json()["rows"]
    assert {r["reason"] for r in linhas if r["reason"]} == set(RUINS.values())


def test_criacao_em_lote_importa_a_boa_e_explica_as_ruins(db_session, setup_data, override_get_session):
    ws, h = setup_data["ws1"], setup_data["headers1"]
    res = client.post(f"/api/v1/workspaces/{ws.id}/transactions/bulk", json=_linhas(), headers=h)
    assert res.status_code == 200, res.text
    assert res.json()["created"] == 1
    assert [s["reason"] for s in res.json()["skipped_details"]] == list(RUINS.values())
    assert _totais(db_session, ws.id) == [Decimal("50.01")]


def test_extrato_de_conta_recusa_so_a_linha_abaixo_de_um_centavo(cena):  # noqa: F811
    linha = {"title": "Salário", "transaction_date": _dia(3), "direction": "in"}
    res = client.post("/api/v1/me/imports/commit", headers=cena["h"], json={
        "account_id": cena["itau"],
        "rows": [{**linha, "line": 2, "total_amount": "100.00"}, {**linha, "line": 3, "total_amount": "0.001"}],
    })
    assert res.status_code == 200, res.text
    assert res.json()["imported"] == 1
    assert res.json()["problems"] == [{"line": 3, "reason": "valor menor que um centavo"}]
