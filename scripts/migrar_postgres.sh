#!/usr/bin/env bash
#
# Sobe o MAJOR do Postgres (ex.: 18 -> 19) com os dados dentro, conferindo tudo.
#
# O formato do diretório de dados muda a cada major: trocar só a imagem faz o
# container recusar-se a subir. O caminho é dump na versão antiga e restauração
# na nova. Feito à mão, ele tem dois buracos: ninguém compara o que saiu com o
# que entrou, e o roteiro antigo apagava o volume antes de saber se a
# restauração prestava. Aqui o banco antigo NUNCA é apagado.
#
# Uso (na raiz do projeto, no HOST, com o `docker-compose.yml` já na versão nova
# e o container `db` ainda rodando na antiga):
#
#     ./scripts/migrar_postgres.sh --ensaio   # não para nem altera nada
#     ./scripts/migrar_postgres.sh --migrar   # para o app, migra e religa
#     ./scripts/migrar_postgres.sh --voltar   # desfaz (compose na versão ANTIGA)
#
# --ensaio  Dump do banco no ar, restauração num container descartável da versão
#           nova e comparação. Serve para rodar em produção dias antes.
# --migrar  Refaz o ensaio com o app parado e só então troca o banco. Qualquer
#           falha antes do fim devolve o banco antigo e religa o app sozinho.
# --voltar  Reativa o banco antigo. O que foi gravado depois da migração NÃO
#           volta junto: fica guardado em `<novo>/docker-desfeito-*` no volume.
#
# O dump fica em ./backups (ou em DESTINO=/outro/lugar). Os anexos não são
# tocados; o backup deles continua sendo o `scripts/backup.sh`.

set -Eeuo pipefail
export MSYS_NO_PATHCONV=1 # Git Bash: não reescrever /var/lib/... para C:/...

MODO="${1:-}"
case "$MODO" in
  --ensaio | --migrar | --voltar) ;;
  *) sed -n '3,28p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac

cd "$(dirname "$0")/.."
DESTINO="${DESTINO:-./backups}"
CARIMBO="$(date +%F-%H%M%S)"
RAIZ=/var/lib/postgresql
TEMP_NOME="migra-pg-$$"
TRABALHO="$(mktemp -d)"
FASE=inicio
PARADOS=()

erro() { echo "ERRO: $*" >&2; exit 1; }
passo() { echo "==> $*"; }

IMG_NOVA="$(sed -nE 's/^[[:space:]]*image:[[:space:]]*(postgres:[^[:space:]]+).*/\1/p' docker-compose.yml | head -1)"
[ -n "$IMG_NOVA" ] || erro "não achei a imagem do postgres no docker-compose.yml"
DB="$(docker compose ps -q db | head -1)"
[ -n "$DB" ] || erro "o container 'db' não está rodando"
VOLUME="$(docker inspect -f "{{range .Mounts}}{{if eq .Destination \"$RAIZ\"}}{{.Name}}{{end}}{{end}}" "$DB")"
[ -n "$VOLUME" ] || erro "o 'db' não usa um volume nomeado em $RAIZ (layout anterior ao Postgres 18?)"
USUARIO="$(docker exec "$DB" printenv POSTGRES_USER)"
BANCO="$(docker exec "$DB" printenv POSTGRES_DB)"
docker image inspect "$IMG_NOVA" >/dev/null 2>&1 || docker pull -q "$IMG_NOVA" >/dev/null
NOVO="$(docker run --rm --entrypoint postgres "$IMG_NOVA" --version | sed -E 's/[^0-9]*([0-9]+).*/\1/')"

# psql no container $1. `-h 127.0.0.1` porque, na primeira subida, a imagem
# levanta um servidor temporário só no socket (ver o healthcheck do compose).
sql() { docker exec -i "$1" psql -h 127.0.0.1 -U "$USUARIO" -d "$BANCO" -XqAt -v ON_ERROR_STOP=1; }

no_volume() { docker run --rm -i --entrypoint sh -v "$VOLUME:$RAIZ" "$IMG_NOVA" -euc "$1"; }

esperar() {
  local i
  for i in $(seq 1 300); do
    docker exec "$1" pg_isready -q -h 127.0.0.1 -U "$USUARIO" -d "$BANCO" 2>/dev/null && return 0
    sleep 1
  done
  docker logs --tail 30 "$1" >&2 || true
  return 1
}

# Impressão digital do banco: linha a linha de cada tabela, sequências e a
# definição do schema. Contagem sozinha não bastaria: um valor trocado passa.
digital() {
  sql "$1" <<'SQL'
SET timezone = 'UTC';
SET datestyle = 'ISO, YMD';
SELECT format('SELECT %L, count(*), md5(coalesce(string_agg(h, '''' ORDER BY h COLLATE "C"), '''')) FROM (SELECT md5(t::text) AS h FROM %I.%I AS t) AS s',
              'tabela ' || schemaname || '.' || tablename, schemaname, tablename)
FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
ORDER BY schemaname COLLATE "C", tablename COLLATE "C" \gexec
SELECT format('SELECT %L, last_value, is_called FROM %I.%I', 'sequencia ' || schemaname || '.' || sequencename, schemaname, sequencename)
FROM pg_sequences ORDER BY schemaname COLLATE "C", sequencename COLLATE "C" \gexec
SELECT linha FROM (
  SELECT format('coluna %s.%s %s notnull=%s default=%s', a.attrelid::regclass, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, pg_get_expr(d.adbin, d.adrelid)) AS linha
  FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
  WHERE c.relnamespace NOT IN (SELECT oid FROM pg_namespace WHERE nspname LIKE 'pg\_%' OR nspname = 'information_schema')
    AND c.relkind IN ('r', 'p', 'v', 'm') AND a.attnum > 0 AND NOT a.attisdropped
  UNION ALL SELECT 'indice ' || indexdef FROM pg_indexes WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
  UNION ALL SELECT format('restricao %s %s %s validada=%s', conrelid::regclass, conname, pg_get_constraintdef(oid), convalidated)
  FROM pg_constraint WHERE connamespace NOT IN (SELECT oid FROM pg_namespace WHERE nspname LIKE 'pg\_%' OR nspname = 'information_schema')
  UNION ALL SELECT format('enum %s %s %s', enumtypid::regtype, row_number() OVER (PARTITION BY enumtypid ORDER BY enumsortorder), enumlabel) FROM pg_enum
  UNION ALL SELECT 'gatilho ' || pg_get_triggerdef(oid) FROM pg_trigger WHERE NOT tgisinternal
  UNION ALL SELECT 'extensao ' || extname FROM pg_extension
) AS s ORDER BY linha COLLATE "C";
SQL
}

subir_novo() { # $1 = opção de volume (vazia no ensaio: volume anônimo, some com --rm)
  POSTGRES_PASSWORD="$(docker exec "$DB" printenv POSTGRES_PASSWORD 2>/dev/null || cat "$TRABALHO/senha")" \
    docker run -d --rm --name "$TEMP_NOME" --network none --shm-size 256m \
    -e POSTGRES_PASSWORD -e POSTGRES_USER="$USUARIO" -e POSTGRES_DB="$BANCO" ${1:+-v "$1"} "$IMG_NOVA" >/dev/null
  esperar "$TEMP_NOME" || erro "o Postgres $NOVO não subiu"
}

restaurar_e_conferir() { # $1 = arquivo do dump
  docker exec -i "$TEMP_NOME" pg_restore -h 127.0.0.1 -U "$USUARIO" -d "$BANCO" --exit-on-error --single-transaction <"$1"
  echo 'ANALYZE;' | sql "$TEMP_NOME"
  digital "$TEMP_NOME" >"$TRABALHO/depois"
  if ! diff "$TRABALHO/antes" "$TRABALHO/depois" >"$TRABALHO/diferenca"; then
    head -20 "$TRABALHO/diferenca" >&2
    erro "o banco restaurado NÃO é igual ao original"
  fi
  echo "    igual ao original: $(grep -c '^tabela ' "$TRABALHO/antes") tabelas, $(awk -F'|' '/^tabela /{n+=$2} END{print n+0}' "$TRABALHO/antes") linhas"
}

parar_temp() {
  docker stop -t 60 "$TEMP_NOME" >/dev/null 2>&1 || true
  while docker container inspect "$TEMP_NOME" >/dev/null 2>&1; do sleep 1; done
}

ao_sair() {
  local rc=$?
  trap - EXIT
  set +e
  parar_temp
  if [ "$rc" -ne 0 ] && [ "$FASE" = trocando ]; then
    passo "falhou: devolvendo o banco antigo"
    # O diretório novo só tem a cópia restaurada; o original é o que volta.
    no_volume "rm -rf $RAIZ/$NOVO/docker; [ ! -d $RAIZ/$ATUAL/docker-antes-do-$NOVO ] || mv $RAIZ/$ATUAL/docker-antes-do-$NOVO $RAIZ/$ATUAL/docker"
  fi
  if [ "$rc" -ne 0 ] && { [ "$FASE" = trocando ] || [ "$FASE" = parado ]; }; then
    if docker start "$DB" >/dev/null && esperar "$DB" && docker compose start "${PARADOS[@]}"; then
      echo "    app de volta no Postgres $ATUAL, sem perda de dados" >&2
    else
      echo "    ATENÇÃO: o app não religou sozinho; rode 'docker start $DB' e 'docker compose start'" >&2
    fi
  elif [ "$rc" -ne 0 ] && [ "$FASE" = trocado ]; then
    echo "    O banco já está no Postgres $NOVO e foi conferido. Veja 'docker compose logs';" >&2
    echo "    para desfazer, volte o docker-compose.yml à versão anterior e rode --voltar." >&2
  fi
  rm -rf "$TRABALHO"
  exit "$rc"
}
trap ao_sair EXIT
trap 'exit 130' INT TERM

parar_app() {
  local s
  while IFS= read -r s; do [ -z "$s" ] || [ "$s" = db ] || PARADOS+=("$s"); done < <(docker compose ps --services --status running)
  FASE=parado
  [ "${#PARADOS[@]}" -eq 0 ] || { passo "parando: ${PARADOS[*]}"; docker compose stop "${PARADOS[@]}"; }
}

religar() {
  [ "${#PARADOS[@]}" -gt 0 ] || return 0
  passo "religando: ${PARADOS[*]}"
  docker compose start "${PARADOS[@]}"
}

ATUAL="$(echo "SELECT current_setting('server_version_num')::int / 10000" | sql "$DB")"

# ---------------------------------------------------------------------------
if [ "$MODO" = --voltar ]; then
  [ "$NOVO" -lt "$ATUAL" ] || erro "o docker-compose.yml aponta para o Postgres $NOVO e o banco está no $ATUAL; volte o arquivo à versão anterior primeiro"
  GUARDADO="$RAIZ/$NOVO/docker-antes-do-$ATUAL"
  no_volume "test -s $GUARDADO/PG_VERSION" || erro "não há banco antigo guardado em $GUARDADO"
  parar_app
  FASE=voltando
  docker compose stop db
  no_volume "mv $RAIZ/$ATUAL/docker $RAIZ/$ATUAL/docker-desfeito-$CARIMBO; mv $GUARDADO $RAIZ/$NOVO/docker"
  docker compose up -d --no-deps db
  DB="$(docker compose ps -q db | head -1)"
  esperar "$DB" || erro "o Postgres $NOVO não subiu"
  religar
  passo "banco de volta no Postgres $NOVO"
  exit 0
fi

# ---------------------------------------------------------------------------
[ "$NOVO" -ne "$ATUAL" ] || { passo "o banco já está no Postgres $ATUAL; nada a fazer"; exit 0; }
[ "$NOVO" -gt "$ATUAL" ] || erro "o banco está no $ATUAL e o docker-compose.yml pede o $NOVO, mais antigo"
passo "Postgres $ATUAL -> $NOVO | banco $BANCO | volume $VOLUME"

[ "$(docker exec "$DB" printenv PGDATA)" = "$RAIZ/$ATUAL/docker" ] || erro "PGDATA fora do padrão da imagem 18+"
no_volume "test ! -e $RAIZ/$NOVO/docker && test ! -e $RAIZ/$ATUAL/docker-antes-do-$NOVO" ||
  erro "já existe um diretório de uma migração anterior no volume; confira antes de seguir"

# O dump leva UM banco. O que mora fora dele ficaria para trás em silêncio.
FORA="$(sql "$DB" <<'SQL'
SELECT 'banco ' || datname FROM pg_database WHERE NOT datistemplate AND datname NOT IN (current_database(), 'postgres')
UNION ALL SELECT 'usuário ' || rolname FROM pg_roles WHERE rolname NOT LIKE 'pg\_%' AND rolname <> current_user
UNION ALL SELECT 'ajuste por banco/usuário ' || setconfig::text FROM pg_db_role_setting
UNION ALL SELECT 'ajuste do servidor ' || name FROM pg_file_settings WHERE sourcefile LIKE '%postgresql.auto.conf';
SQL
)"
if [ -n "$FORA" ]; then
  echo "$FORA" | sed 's/^/    /' >&2
  [ "${IGNORAR_EXTRAS:-}" = 1 ] || erro "os itens acima não seriam migrados. Remova-os, ou rode com IGNORAR_EXTRAS=1 se não importam"
fi

# Cabem ao mesmo tempo: o dump, a cópia do ensaio e o banco novo.
USADO="$(docker exec "$DB" du -sk "$RAIZ/$ATUAL/docker" | cut -f1)"
LIVRE="$(docker exec "$DB" df -Pk "$RAIZ" | awk 'NR==2{print $4}')"
[ "$LIVRE" -gt $((USADO * 3)) ] || erro "espaço livre insuficiente: ${LIVRE} KB, preciso de $((USADO * 3)) KB"

mkdir -p "$DESTINO"
DUMP="$DESTINO/banco-pg$ATUAL-$CARIMBO.dump"
[ "$MODO" = --ensaio ] || parar_app

# Com o app no ar (ensaio) alguém pode gravar durante o dump. A comparação só
# vale se o banco era o mesmo antes e depois dele.
for tentativa in 1 2 3; do
  passo "dump em $DUMP"
  digital "$DB" >"$TRABALHO/antes"
  # O pg_dump é o da versão NOVA, como recomenda a documentação do Postgres.
  (umask 077; docker run --rm --network "container:$DB" --entrypoint pg_dump "$IMG_NOVA" \
    -h 127.0.0.1 -U "$USUARIO" -d "$BANCO" -Fc >"$DUMP")
  digital "$DB" >"$TRABALHO/confere"
  cmp -s "$TRABALHO/antes" "$TRABALHO/confere" && break
  [ "$tentativa" -lt 3 ] || erro "o banco recebeu gravações durante as três tentativas; tente num horário mais calmo"
done

passo "ensaio: restaurando num Postgres $NOVO descartável"
subir_novo ""
restaurar_e_conferir "$DUMP"
parar_temp
if [ "$MODO" = --ensaio ]; then
  passo "ensaio concluído. O banco em uso não foi alterado; o dump ficou em $DUMP"
  exit 0
fi

passo "trocando o banco (o antigo fica guardado no volume)"
docker exec "$DB" printenv POSTGRES_PASSWORD >"$TRABALHO/senha"
docker stop -t 60 "$DB" >/dev/null
FASE=trocando
no_volume "mv $RAIZ/$ATUAL/docker $RAIZ/$ATUAL/docker-antes-do-$NOVO"
subir_novo "$VOLUME:$RAIZ"
restaurar_e_conferir "$DUMP"
parar_temp

FASE=trocado
docker compose up -d --no-deps db
DB="$(docker compose ps -q db | head -1)"
esperar "$DB" || erro "o Postgres $NOVO não subiu pelo compose"
digital "$DB" | cmp -s "$TRABALHO/antes" - || erro "o banco no ar difere do original"
religar

passo "migração concluída: Postgres $NOVO no ar, dados conferidos"
echo "    dump:         $DUMP"
echo "    banco antigo: $RAIZ/$ATUAL/docker-antes-do-$NOVO (volume $VOLUME)"
echo "    Depois de alguns dias de uso, libere o espaço com:"
echo "    docker compose exec db rm -rf $RAIZ/$ATUAL"
