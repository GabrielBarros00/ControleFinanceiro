#!/usr/bin/env bash
#
# Copia os backups do `scripts/backup.sh` para fora do servidor, criptografados.
#
#     ./scripts/enviar_backup.sh ~/backups/diario cf-backup:      # 30 dias
#     ./scripts/enviar_backup.sh ~/backups/diario cf-backup: 60
#
# `cf-backup` é um remoto do rclone do tipo `crypt`: o serviço de nuvem só vê
# arquivos embaralhados, e sem a senha ninguém os abre. GUARDE A SENHA FORA DO
# SERVIDOR; se ele se perder com ela, a cópia não serve para nada. Como configurar:
# docs/deploy-vps.md, seção "Cópia fora do servidor".
#
# Só vão o dump do banco e os anexos. O `.env` nunca vai.

set -euo pipefail

ORIGEM="$(cd "${1:?pasta dos backups}" && pwd)"
REMOTO="${2:?remoto do rclone, ex.: cf-backup:}"
DIAS="${3:-30}"
CONFIG="${RCLONE_CONFIG_CF:-$HOME/.config/controle-financeiro/rclone.conf}"
IMAGEM=rclone/rclone:1.76.0

erro() { echo "ERRO no envio: $*" >&2; exit 1; }

[ -f "$CONFIG" ] || erro "não achei $CONFIG"
NOME="${REMOTO%%:*}"
TIPO="$(awk -v s="[$NOME]" '{sub(/\r$/, "")} /^\[/{d=($0==s)} d && $1=="type"{print $3}' "$CONFIG")"
[ "$TIPO" = crypt ] || erro "o remoto '$NOME' não é do tipo crypt; nada sai daqui sem criptografia"

# Sem backup de hoje não há o que enviar, e a limpeza lá embaixo apagaria aos poucos
# as últimas cópias boas.
[ -n "$(find "$ORIGEM" -maxdepth 1 -name 'banco-*.dump' -size +1k -mmin -1560 | head -1)" ] ||
  erro "nenhum backup do banco nas últimas 26 horas em $ORIGEM"

if command -v rclone >/dev/null 2>&1; then
  rc() { rclone --config "$CONFIG" "$@"; }
else
  # A pasta da configuração vai com escrita: o rclone renova o acesso e o grava nela.
  rc() {
    docker run --rm -u "$(id -u):$(id -g)" -v "$(dirname "$CONFIG"):/config/rclone" \
      -v "$ORIGEM:$ORIGEM:ro" "$IMAGEM" --config "/config/rclone/$(basename "$CONFIG")" "$@"
  }
fi

FILTRO=(--include 'banco-*.dump' --include 'anexos-*.tar.gz')
echo "==> Envio $(date +%F-%H%M) -> $REMOTO"
# Todos os dias que ainda valem, e não só o de hoje: um envio que falhou ontem se
# completa sozinho agora. O que já está lá não sobe de novo.
rc copy "$ORIGEM" "$REMOTO" "${FILTRO[@]}" --max-age "${DIAS}d"
rc cryptcheck "$ORIGEM" "$REMOTO" "${FILTRO[@]}" --max-age "${DIAS}d" --one-way
rc delete "$REMOTO" "${FILTRO[@]}" --min-age "${DIAS}d"
echo "==> Envio concluído e conferido."
