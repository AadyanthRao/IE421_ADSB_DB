#!/usr/bin/env bash
# Build, convert, load and rank, end to end. Run from WSL (Ubuntu) or Linux:
#
#   tools/run_pipeline.sh ARCHIVE_OR_DAT [OUT_DIR] [--no-db] [--no-rank]
#
#   ARCHIVE_OR_DAT  a Beast capture: the professor's 20261119093600_beast_binary.tar.bz2
#                   (despite the name it is gzip; tar detects either), or an extracted file
#   OUT_DIR         where the Parquet tables go (default ./out_<capture name>);
#                   tables from an earlier run are replaced
#   --no-db         skip PostgreSQL
#   --no-rank       skip the collision-risk ranking (for held-out recordings that
#                   must not be scored before verify/fresh_test.py's plan says so)
#
# The start time is read from the file name, as US Central time (UTC-6 in
# winter): 20261119093600_... or 20261214T192114.916818175_... (fraction kept).
# The conversion summary is saved as OUT_DIR/conversion_stats.json.
#
# Environment: ADSB_DSN (default postgresql://postgres@localhost/postgres)
#              LOAD_ARGS (extra loader options, e.g. "--exclude-df 0,4,11,16")
#              UTC_OFFSET (hours, default -6) for the file-name time
#              START (ISO 8601 with a zone, e.g. 2026-12-09T18:00:00.0065Z): the UTC time
#                     of the first frame, instead of the file name (tools/recordings.py sets
#                     it for files named rx2_20261130_192146.sc16 and for demodulated IQ)
#              G19_CORE (default: the external/IE421-G19-ADSB submodule, else
#                        ../IE421-G19-ADSB/core next to this project)
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
USAGE="usage: run_pipeline.sh ARCHIVE_OR_DAT [OUT_DIR] [--no-db] [--no-rank]"
NO_DB=0; NO_RANK=0; POS=()
for a in "$@"; do
  case "$a" in
    --no-db) NO_DB=1 ;;
    --no-rank) NO_RANK=1 ;;
    -h|--help) echo "$USAGE"; exit 0 ;;
    -*) echo "unknown option $a" >&2; echo "$USAGE" >&2; exit 2 ;;
    *) POS+=("$a") ;;
  esac
done
[[ ${#POS[@]} -ge 1 && ${#POS[@]} -le 2 ]] || { echo "$USAGE" >&2; exit 2; }
IN="${POS[0]}"
BASE="$(basename "$IN")"
OUT="${POS[1]:-$PWD/out_${BASE%%.*}}"
UTC_OFFSET="${UTC_OFFSET:--6}"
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
    # beast2parquet cannot see the archive's name on stdin, so the start time
    # is worked out here from it (same rules as for a file name).
    if [[ -n "${START:-}" ]]; then
      :
    elif [[ "$BASE" =~ ^([0-9]{4})([0-9]{2})([0-9]{2})T?([0-9]{2})([0-9]{2})([0-9]{2})(\.[0-9]+)? ]]; then
      R=("${BASH_REMATCH[@]}")
      OFF="$(python3 -c "import sys; h=float(sys.argv[1]); m=round(abs(h)*60); print(('-' if h<0 else '+')+'%02d:%02d'%divmod(m,60))" "$UTC_OFFSET")"
      START="${R[1]}-${R[2]}-${R[3]}T${R[4]}:${R[5]}:${R[6]}${R[7]}${OFF}"
    else
      echo "!! no start time in the name $BASE; set one by converting with beast2parquet --start" >&2
      exit 2
    fi
    tar -xOf "$IN" | "$B2P" - -o "$OUT" --force --start "$START" --stats-json "$OUT.stats.json.tmp"
    ;;
  *)
    if [[ -n "${START:-}" ]]; then
      "$B2P" "$IN" -o "$OUT" --force --start "$START" --stats-json "$OUT.stats.json.tmp"
    else
      "$B2P" "$IN" -o "$OUT" --force --utc-offset "$UTC_OFFSET" --stats-json "$OUT.stats.json.tmp"
    fi
    ;;
esac
mv "$OUT.stats.json.tmp" "$OUT/conversion_stats.json"

if [[ $NO_DB == 0 ]]; then
  echo "== load into PostgreSQL ($DSN)"
  # LOAD_ARGS, e.g. "--exclude-df 0,4,11,16", is passed to the loader
  python3 "$HERE/db/load_parquet.py" "$OUT" --init --dsn "$DSN" --note "${BASE%%.*}" ${LOAD_ARGS:-}
fi
# Last, and not fatal: a ranking problem must not undo the conversion or the load.
if [[ $NO_RANK == 0 ]]; then
  echo "== rank collision risk"
  python3 "$HERE/risk/collision_risk.py" "$OUT" --top 20 || echo "!! ranking failed (the Parquet files and the database are fine); rerun: python3 risk/collision_risk.py $OUT"
else
  echo "== ranking skipped (--no-rank)"
fi

echo "== done: $OUT"
