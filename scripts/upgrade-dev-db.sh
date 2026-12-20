#!/bin/bash
# Upgrade a dev stack's test database to a newer PostgreSQL major, keeping its data.
#
#   scripts/upgrade-dev-db.sh [--needed] <volume> <major>
#
# Raising compat.POSTGRES_NEWEST moves the dev database to a new postgres image, and the 18+ images refuse to
# start while an older major's cluster sits in the volume (/var/lib/postgresql/<major>/docker). This starts the
# old major on the volume, dumps it with the new major's pg_dumpall (over a shared socket, no network), moves the
# old cluster aside to <old>/pre-upgrade (`make reset` removes it with the volume), and loads the dump into a new
# cluster. Nothing to do (no volume, or already on <major>) exits 0 silently. --needed only answers: exit 0 if
# an upgrade is needed, 1 if not. It refuses while any container, even a stopped one, uses the volume.
# Called by scripts/dev.sh before it starts the database; tests/test_upgrade_dev_db.py runs it on real images.
set -euo pipefail

needed_only=0
[ "${1:-}" = --needed ] && { needed_only=1; shift; }
[ "$#" -eq 2 ] || { echo "usage: $0 [--needed] <volume> <major>" >&2; exit 2; }
vol="$1"; want="$2"
user="${DB_USER:-teslamate}"; db="${DB_NAME:-teslamate}"
new_image="postgres:$want-trixie"

# The newest older major with a cluster in the volume, when the wanted one has none yet.
old=""
if docker volume inspect "$vol" >/dev/null 2>&1; then
    old="$(docker run --rm --network none -v "$vol:/v:ro" --entrypoint sh "$new_image" -c \
        '[ -s "/v/$1/docker/PG_VERSION" ] && exit 0
         for f in /v/*/docker/PG_VERSION; do [ -s "$f" ] && cat "$f"; done; true' sh "$want" | sort -n | tail -1)"
fi
if [ "$needed_only" = 1 ]; then [ -n "$old" ]; exit; fi
[ -n "$old" ] || exit 0

if [ -n "$(docker ps -aq --filter "volume=$vol")" ]; then
    echo "upgrade-dev-db: volume $vol is in use by a container; remove it first" >&2
    exit 1
fi

echo "dev: the test database is PostgreSQL $old; upgrading it to $want, with its data..."
tag="$$-$RANDOM"
old_c="gb-pg-upgrade-old-$tag"; new_c="gb-pg-upgrade-new-$tag"; sock="gb-pg-upgrade-sock-$tag"
umask 077
dump="$(mktemp)"
cleanup() {
    docker rm -f -v "$old_c" "$new_c" >/dev/null 2>&1 || true
    docker volume rm -f "$sock" >/dev/null 2>&1 || true
}
trap cleanup EXIT

wait_ready() {   # <container> [init]: its server answers; with init, only once the first-run setup has finished
    for _ in $(seq 120); do
        if docker exec "$1" pg_isready -q -U "$user" 2>/dev/null \
           && { [ "${2:-}" != init ] || docker logs "$1" 2>&1 | grep -q 'PostgreSQL init process complete'; }; then
            return 0
        fi
        sleep 1
    done
    echo "upgrade-dev-db: $1 didn't start:" >&2
    docker logs --tail 20 "$1" >&2
    return 1
}

docker volume create "$sock" >/dev/null
docker run -d --name "$old_c" --network none -v "$vol:/var/lib/postgresql" -v "$sock:/var/run/postgresql" \
    "postgres:$old-trixie" >/dev/null
wait_ready "$old_c"
if ! docker run --rm --network none -v "$sock:/var/run/postgresql" "$new_image" \
        pg_dumpall -h /var/run/postgresql -U "$user" --clean --if-exists > "$dump"; then
    echo "upgrade-dev-db: the dump failed; nothing was changed" >&2
    rm -f "$dump"; exit 1
fi
docker stop "$old_c" >/dev/null
docker rm -v "$old_c" >/dev/null

docker run --rm --network none -v "$vol:/v" --entrypoint sh "$new_image" -c \
    '[ ! -e "/v/$1/pre-upgrade" ] && mv "/v/$1/docker" "/v/$1/pre-upgrade"' sh "$old"

docker run -d --name "$new_c" --network none -e "POSTGRES_USER=$user" -e "POSTGRES_DB=$db" \
    -e "POSTGRES_PASSWORD=$(openssl rand -hex 16)" -v "$vol:/var/lib/postgresql" "$new_image" >/dev/null
wait_ready "$new_c" init
# The new cluster already has its superuser; the dump's ALTER ROLE gives it back its old password.
if ! grep -vxE "(DROP ROLE IF EXISTS|CREATE ROLE) $user;" "$dump" \
        | docker exec -i "$new_c" psql -X -q -v ON_ERROR_STOP=1 -U "$user" -d postgres >/dev/null; then
    echo "upgrade-dev-db: loading the dump failed. The PostgreSQL $old cluster is in $vol as $old/pre-upgrade," >&2
    echo "  and the dump is $dump." >&2
    exit 1
fi
docker stop "$new_c" >/dev/null
rm -f "$dump"
echo "dev: upgraded to PostgreSQL $want; the old cluster stays in the volume as $old/pre-upgrade until make reset"
