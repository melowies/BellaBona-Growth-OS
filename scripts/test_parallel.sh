#!/usr/bin/env bash
# Runs the whole suite as independent parts at the same time, each with its own temp directory. Same tests, less waiting.
# Every collected test is dealt to exactly one part. Usage: scripts/test_parallel.sh [parts, default 10] [pytest targets]
PY=./.venv/Scripts/python.exe
WORK=$(mktemp -d)
WIN=$(cygpath -m "$WORK")
PARTS=${1:-10}
shift
OPTS="-o addopts= -q -p no:warnings -p no:cacheprovider"
$PY -m pytest $OPTS --collect-only "${@:-tests}" > "$WORK/collect.txt" 2>&1
tr -d '\r' < "$WORK/collect.txt" | grep '^tests/.*::' > "$WORK/all.txt"
if [ ! -s "$WORK/all.txt" ] || grep -q '^ERROR' "$WORK/collect.txt"; then
  tail -20 "$WORK/collect.txt"
  exit 1
fi
split -n "r/$PARTS" -d "$WORK/all.txt" "$WORK/part"
rc=0
pids=()
for part in "$WORK"/part??; do
  name=$(basename "$part")
  $PY -m pytest $OPTS --basetemp "$WIN/tmp_$name" "@$WIN/$name" > "$WORK/$name.log" 2>&1 &
  pids+=($!)
done
for pid in "${pids[@]}"; do wait "$pid" || rc=1; done
for log in "$WORK"/part??.log; do
  grep -E "^FAILED|^ERROR|^E  | passed| failed" "$log" | head -15 | sed "s|^|$(basename "$log" .log): |"
done
passed=$(cat "$WORK"/part??.log | grep -oE '[0-9]+ passed' | awk '{ s += $1 } END { print s + 0 }')
echo "collected $(wc -l < "$WORK/all.txt"), passed $passed"
exit $rc
