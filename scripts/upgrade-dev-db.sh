#!/bin/bash
# Upgrade a dev stack's test database to a newer PostgreSQL major, keeping its data.
#
#   scripts/upgrade-dev-db.sh [--needed] <volume> <major>
#
# Raising compat.POSTGRES_NEWEST moves the dev database to a new postgres image, and the 18+ images refuse to
# start while an older major's cluster sits in the volume (/var/lib/postgresql/<major>/docker). This runs
# pg_upgrade in the new image, with the old major's binaries added from the image's own PostgreSQL apt source
# (so it needs network access), copying the cluster as it is: a dump can't be loaded back, because the dev seed
# copies TeslaMate's rows without the rows their foreign keys point at. The old cluster is then moved aside to
# <old>/pre-upgrade (`make reset` removes it with the volume). On a failure the old cluster is left where it was
# and the half-made new one is removed. Nothing to do (no volume, or already on <major>) exits 0 silently.
# --needed only answers: exit 0 if an upgrade is needed, 1 if not. It refuses while any container, even a
# stopped one, uses the volume.
# Called by scripts/dev.sh before it starts the database; tests/test_upgrade_dev_db.py runs it on real images.
set -euo pipefail

needed_only=0
[ "${1:-}" = --needed ] && { needed_only=1; shift; }
[ "$#" -eq 2 ] || { echo "usage: $0 [--needed] <volume> <major>" >&2; exit 2; }
vol="$1"; want="$2"
user="${DB_USER:-teslamate}"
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
# Runs as root to install the old binaries, then as postgres. Its output is shown only on a failure.
if ! out="$(docker run --rm -v "$vol:/var/lib/postgresql" -e "OLD=$old" -e "NEW=$want" -e "SUPERUSER=$user" \
        --entrypoint bash "$new_image" -c '
    set -euo pipefail
    root=/var/lib/postgresql; old_dir="$root/$OLD/docker"; new_dir="$root/$NEW/docker"
    sed -i "s/\$/ $OLD/" /etc/apt/sources.list.d/pgdg.list
    apt-get update -qq && apt-get install -y -qq --no-install-recommends "postgresql-$OLD" >/dev/null
    mkdir -p "$root/$NEW" && chown postgres "$root/$NEW"
    cd "$root/$NEW"
    remove_new() { rm -rf "$new_dir"; }
    trap remove_new ERR
    gosu postgres "/usr/lib/postgresql/$NEW/bin/initdb" -D "$new_dir" -U "$SUPERUSER" >/dev/null
    gosu postgres "/usr/lib/postgresql/$NEW/bin/pg_upgrade" -b "/usr/lib/postgresql/$OLD/bin" \
        -B "/usr/lib/postgresql/$NEW/bin" -d "$old_dir" -D "$new_dir" -U "$SUPERUSER"
    cp -p "$old_dir/pg_hba.conf" "$new_dir/pg_hba.conf"   # the image lets the stack in over the network
    trap - ERR
    mv "$old_dir" "$root/$OLD/pre-upgrade"
' 2>&1)"; then
    echo "$out" | tail -20 >&2
    echo "upgrade-dev-db: the upgrade failed; nothing was changed (the PostgreSQL $old cluster is still in $vol)" >&2
    exit 1
fi
echo "dev: upgraded to PostgreSQL $want; the old cluster stays in the volume as $old/pre-upgrade until make reset"
