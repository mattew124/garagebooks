#!/usr/bin/env bash
# Builds, checks and gates a project's CBOM. The same script runs on a workstation and in CI.
#
#   tools/cbom/run.sh                      scan, write the CBOM named in the config, check it, apply the gate
#   tools/cbom/run.sh --check              as above, but write nothing: fail if the committed CBOM is out of date
#   tools/cbom/run.sh --update-baseline    rewrite the baseline of accepted findings (then write a justification for each new one)
#   tools/cbom/run.sh --image REF          also scan a container image (needs docker) and write a second CBOM that includes it
#   --config FILE                          the project's config (default cbom/config.json)
#
# Needs: python3 and CodeQL (CODEQL=/path/to/codeql, or `codeql` on PATH, or ~/.local/share/codeql/codeql/codeql).
# Optional: cyclonedx-cli (CYCLONEDX_CLI, or `cyclonedx` on PATH) to validate the file against the CycloneDX 1.7 schema.
# Scratch files go to $CBOM_WORK (default .dev/cbom). CBOM_RAM (MB) and CBOM_THREADS cap CodeQL.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tool="$here/cbom.py"
config=cbom/config.json check=0 update=0 image=""
while [ $# -gt 0 ]; do
  case "$1" in
    --config) config="$2"; shift 2 ;;
    --check) check=1; shift ;;
    --update-baseline) update=1; shift ;;
    --image) image="$2"; shift 2 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "cbom: unknown option $1" >&2; exit 2 ;;
  esac
done
cfg() { python3 -I "$tool" config-get --config "$config" "$1"; }

codeql="${CODEQL:-}"
[ -n "$codeql" ] || codeql="$(command -v codeql || true)"
[ -n "$codeql" ] || { [ -x "$HOME/.local/share/codeql/codeql/codeql" ] && codeql="$HOME/.local/share/codeql/codeql/codeql"; }
[ -n "$codeql" ] || { echo "cbom: CodeQL not found (set CODEQL, or install it)" >&2; exit 1; }
want="$(cfg tools.codeql)"; have="$("$codeql" version --format=terse)"
[ "$have" = "$want" ] || echo "cbom: note: CodeQL $have here, $want in the config; results can differ" >&2

work="${CBOM_WORK:-.dev/cbom}"
rm -rf "$work"; mkdir -p "$work"
language="$(cfg codeql.language)"
mapfile -t queries < <(cfg codeql.queries)
"$codeql" database create "$work/db" --language="$language" --source-root=. --threads="${CBOM_THREADS:-2}" \
  --ram="${CBOM_RAM:-2500}" --overwrite >"$work/database.log" 2>&1 || { tail -20 "$work/database.log" >&2; exit 1; }
"$codeql" database analyze "$work/db" "${queries[@]}" --format=sarif-latest --output="$work/codeql.sarif" \
  --threads="${CBOM_THREADS:-2}" --ram="${CBOM_RAM:-2500}" --quiet >"$work/analyze.log" 2>&1 || { tail -20 "$work/analyze.log" >&2; exit 1; }

committed="$(cfg output)"
fresh="$work/cbom.cdx.json"
python3 -I "$tool" build --config "$config" --sarif "$work/codeql.sarif" --output "$fresh"

image_args=()
if [ -n "$image" ]; then
  theia="$(cfg image.theia)"; script="$(cfg image.probe)"
  docker save "$image" -o "$work/image.tar"
  mkdir -p "$work/tmp"
  docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges -e HOME=/tmp \
    --memory 3g --memory-swap 3g --user "$(id -u):$(id -g)" --mount "type=bind,source=$PWD/$work,target=/scan,readonly" \
    --mount "type=bind,source=$PWD/$work/tmp,target=/tmp" "$theia" image /scan/image.tar --plugins certificates,opensslconf \
    >"$work/theia.json" 2>"$work/theia.log"
  python3 -I "$tool" image-fold --scan "$work/theia.json" --out "$work/image-fold.json"
  docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges -v "$PWD/$script:/probe.py:ro" \
    --entrypoint python "$image" /probe.py >"$work/probe.json"
  rm -f "$work/image.tar"
  python3 -I "$tool" build --config "$config" --sarif "$work/codeql.sarif" --output "$work/cbom-image.cdx.json" \
    --image-scan "$work/image-fold.json" --image-probe "$work/probe.json"
fi

python3 -I "$tool" check --config "$config" --sarif "$work/codeql.sarif"
if [ "$update" = 1 ]; then
  python3 -I "$tool" gate --config "$config" --cbom "$fresh" --sarif "$work/codeql.sarif" --update-baseline
  exit 0
fi
python3 -I "$tool" gate --config "$config" --cbom "$fresh" --sarif "$work/codeql.sarif"

validate="${CYCLONEDX_CLI:-$(command -v cyclonedx || true)}"
if [ -n "$validate" ]; then
  python3 -I "$tool" validate --file "$fresh" --cli "$validate"
  [ -z "$image" ] || python3 -I "$tool" validate --file "$work/cbom-image.cdx.json" --cli "$validate"
else
  echo "cbom: note: cyclonedx-cli not found, schema check skipped" >&2
fi

if [ "$check" = 1 ]; then
  diff -u "$committed" "$fresh" >"$work/cbom.diff" || { echo "cbom: $committed is out of date; run tools/cbom/run.sh and commit it" >&2; head -60 "$work/cbom.diff" >&2; exit 1; }
  echo "cbom: $committed is current"
else
  cp "$fresh" "$committed"
fi
