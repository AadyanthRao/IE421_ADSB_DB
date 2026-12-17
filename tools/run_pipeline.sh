#!/usr/bin/env bash
# Build, convert, load and rank, end to end. Run from WSL (Ubuntu) or Linux:
#
#   tools/run_pipeline.sh ARCHIVE_OR_DAT [OUT_DIR] [--no-db]
#
#   ARCHIVE_OR_DAT  the professor's 20261119093600_beast_binary.tar.bz2 (despite the
#                   name it is gzip; tar detects either), or an extracted .dat
#   OUT_DIR         where the Parquet tables go (default ./out_<capture name>);
#                   tables from an earlier run are replaced
#   --no-db         stop after Parquet + risk ranking (skip PostgreSQL)
#
# Environment: ADSB_DSN (default postgresql://postgres@localhost/postgres)
#              LOAD_ARGS (extra loader options, e.g. "--exclude-df 0,4,11,16")
#              G19_CORE (default: the external/IE421-G19-ADSB submodule, else
#                        ../IE421-G19-ADSB/core next to this project)
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
IN="${1:?usage: run_pipeline.sh ARCHIVE_OR_DAT [OUT_DIR] [--no-db]}"
NAME="$(basename "$IN")"; NAME="${NAME%%.*}"
OUT="${2:-$PWD/out_$NAME}"
[[ "${2:-}" == "--no-db" ]] && OUT="$PWD/out_$NAME"
NO_DB=0; for a in "$@"; do [[ "$a" == "--no-db" ]] && NO_DB=1; done
if [[ -z "${G19_CORE:-}" ]]; then
  if [[ -f "$HERE/external/IE421-G19-ADSB/core/include/adsb/modes/decoder.hpp" ]]; then
    G19_CORE="$HERE/external/IE421-G19-ADSB/core"      # git submodule
  else
    G19_CORE="$HERE/../IE421-G19-ADSB/core"            # clone next to this project
  fi
fi
DSN="${ADSB_DSN:-postgresql://postgres@localhost/postgres}"

echo "== build beast2parquet"
cmake -S "$HERE/converter" -B "$HERE/converter/build" -DCMAKE_BUILD_TYPE=Release -DG19_CORE="$G19_CORE" >/dev/null
cmake --build "$HERE/converter/build" -j"$(nproc)" >/dev/null
B2P="$HERE/converter/build/beast2parquet"

echo "== convert $IN -> $OUT"
case "$IN" in
  *.tar|*.tar.*|*.tgz)
    # Stream the capture out of the archive: nothing is extracted to disk.
    # The start time comes from the archive's name (YYYYMMDDhhmmss, US Central).
    START="$(echo "$NAME" | sed -E 's/^([0-9]{4})([0-9]{2})([0-9]{2})([0-9]{2})([0-9]{2})([0-9]{2}).*/\1-\2-\3T\4:\5:\6-06:00/')"
    tar -xOf "$IN" | "$B2P" - -o "$OUT" --force --start "$START"
    ;;
  *)
    "$B2P" "$IN" -o "$OUT" --force
    ;;
esac

if [[ $NO_DB == 0 ]]; then
  echo "== load into PostgreSQL ($DSN)"
  # LOAD_ARGS, e.g. "--exclude-df 0,4,11,16", is passed to the loader
  python3 "$HERE/db/load_parquet.py" "$OUT" --init --dsn "$DSN" --note "$NAME" ${LOAD_ARGS:-}
fi
# Last, and not fatal: a ranking problem must not undo the conversion or the load.
echo "== rank collision risk"
python3 "$HERE/risk/collision_risk.py" "$OUT" --top 20 || echo "!! ranking failed (the Parquet files and the database are fine); rerun: python3 risk/collision_risk.py $OUT"

echo "== done: $OUT"
