"""O `scripts/enviar_backup.sh` com um `rclone` de mentira no PATH.

O que não pode acontecer: backup sair sem criptografia, e a limpeza da nuvem apagar as
cópias boas quando o backup ou o envio falharam.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "enviar_backup.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="o script roda no servidor Linux",
)

RCLONE = """#!/usr/bin/env bash
echo "$3" >> "$REGISTRO"
[ "$3" != "${FALHAR:-}" ]
"""


def _enviar(tmp_path: Path, *, tipo: str = "crypt", com_backup: bool = True, falhar: str = ""):
    origem = tmp_path / "backups"
    origem.mkdir()
    if com_backup:
        (origem / "banco-2026-12-28-0700.dump").write_bytes(b"x" * 5000)
    config = tmp_path / "rclone.conf"
    config.write_text(f"[outro]\ntype = crypt\n\n[cf-backup]\ntype = {tipo}\n")
    (tmp_path / "bin").mkdir()
    rclone = tmp_path / "bin" / "rclone"
    rclone.write_text(RCLONE)
    rclone.chmod(0o755)
    registro = tmp_path / "registro"
    registro.touch()
    resultado = subprocess.run(
        ["bash", str(SCRIPT), str(origem), "cf-backup:"],
        env={
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            "RCLONE_CONFIG_CF": str(config),
            "REGISTRO": str(registro),
            "FALHAR": falhar,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    return resultado.returncode, registro.read_text().split()


def test_envia_confere_e_so_entao_limpa(tmp_path):
    assert _enviar(tmp_path) == (0, ["copy", "cryptcheck", "delete"])


def test_recusa_remoto_sem_criptografia(tmp_path):
    codigo, chamadas = _enviar(tmp_path, tipo="drive")
    assert codigo != 0
    assert chamadas == []


def test_sem_backup_recente_nao_mexe_na_nuvem(tmp_path):
    codigo, chamadas = _enviar(tmp_path, com_backup=False)
    assert codigo != 0
    assert chamadas == []


@pytest.mark.parametrize("etapa", ["copy", "cryptcheck"])
def test_falha_no_envio_nao_apaga_nada(tmp_path, etapa):
    codigo, chamadas = _enviar(tmp_path, falhar=etapa)
    assert codigo != 0
    assert "delete" not in chamadas
