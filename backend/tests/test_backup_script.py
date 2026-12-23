"""O `scripts/backup.sh` com um `docker` de mentira no PATH.

Nasceu de uma falha em produção: com o `.env` em CRLF, o `\\r` entrava no nome do
usuário, o `pg_dump` recusava e sobrava um arquivo vazio com cara de backup.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "backup.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="o script roda no servidor Linux",
)

DOCKER = r"""#!/usr/bin/env bash
case "$*" in
  *pg_dump*)
    printf '%s\n' "$@" > "$REGISTRO"
    [ -z "${FALHAR:-}" ] || exit 1
    head -c 2048 /dev/zero ;;
  "compose ps -q backend") echo abc ;;
  inspect*) echo volume_de_anexos ;;
  run*)
    for a in "$@"; do case "$a" in *:/saida) destino="${a%:/saida}" ;; /saida/*) nome="${a#/saida/}" ;; esac; done
    echo anexos > "$destino/$nome" ;;
esac
"""


def _rodar(tmp_path: Path, env_do_projeto: bytes, **extra: str):
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / "backup.sh")
    (tmp_path / ".env").write_bytes(env_do_projeto)
    (tmp_path / "bin").mkdir()
    docker = tmp_path / "bin" / "docker"
    docker.write_text(DOCKER)
    docker.chmod(0o755)
    registro = tmp_path / "registro"
    resultado = subprocess.run(
        ["bash", str(tmp_path / "scripts" / "backup.sh"), str(tmp_path / "saida")],
        env={**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "REGISTRO": str(registro), **extra},
        capture_output=True,
        text=True,
        timeout=30,
    )
    return resultado, registro.read_text().split("\n"), tmp_path / "saida"


@pytest.mark.parametrize("fim", [b"\n", b"\r\n"], ids=["lf", "crlf"])
def test_le_usuario_e_banco_do_env(tmp_path, fim):
    env = fim.join([b"# comentario", b"POSTGRES_USER=dono", b"POSTGRES_DB=financas", b""])
    resultado, argumentos, saida = _rodar(tmp_path, env)

    assert resultado.returncode == 0, resultado.stderr
    assert argumentos[argumentos.index("-U") + 1] == "dono"
    assert argumentos[argumentos.index("-d") + 1] == "financas"
    arquivos = sorted(saida.iterdir())
    assert [a.name.split("-")[0] for a in arquivos] == ["anexos", "banco"]
    assert all(a.stat().st_mode & 0o077 == 0 for a in arquivos)


def test_dump_que_falha_nao_deixa_arquivo(tmp_path):
    resultado, _, saida = _rodar(tmp_path, b"POSTGRES_USER=dono\n", FALHAR="1")

    assert resultado.returncode != 0
    assert list(saida.iterdir()) == []
