#!/bin/bash
# Tests hpc/router.py (rr) and hpc/router_jsq.py (jsq) without a GPU: two fake vLLM servers
# (loadtest/mock_server.py) and a throwaway registry. For each router it checks that
#   1. the router finds both replicas through the registry and /health,
#   2. 20 streamed /v1/completions requests, sent at once, all get an answer,
#   3. a request whose client gives up after 1 s is dropped on the replica, and every in-flight count returns to 0.
# Usage (repo root, venv active, on a CPU node; takes about 30 s):
#   srun --account=csci_ga_3033_085-2026fa --partition=n2c48m24 --cpus-per-task=2 --time=00:10:00 bash hpc/router_selftest.sh
# Prints PASS or FAIL per check; exit code 0 only if everything passed. Never touches the real registry.
set -euo pipefail
if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then sed -n '2,10p' "$0"; exit 0; fi

T="$(mktemp -d)"
REG="$T/registry"
mkdir -p "$REG"
PIDS=()
cleanup() {
  for p in ${PIDS[@]+"${PIDS[@]}"}; do kill "$p" 2>/dev/null || true; done
  rm -rf "$T"
}
trap cleanup EXIT

FAILS=0
check() {  # check <description> <1 for pass>
  if [ "$2" = "1" ]; then echo "PASS  $1"; else echo "FAIL  $1"; FAILS=$((FAILS + 1)); fi
}
json_get() {  # json_get <url> <python expression on d>
  curl -s --max-time 3 "$1" | python3 -c "import sys, json; d = json.load(sys.stdin); print($2)" 2>/dev/null || echo "?"
}
mock_running() {
  curl -s --max-time 3 "http://127.0.0.1:$1/metrics" | awk '/^vllm:num_requests_running/ {s += $NF} END {print s + 0}'
}
send() {  # send <router port> <max_tokens> <curl max time> <output file>
  curl -s -N --max-time "$3" -H 'Content-Type: application/json' \
    -d "{\"model\": \"m\", \"prompt\": \"hello\", \"max_tokens\": $2, \"stream\": true, \"ignore_eos\": true}" \
    "http://127.0.0.1:$1/v1/completions" > "$4" 2>/dev/null || true
}

BASE=$((30000 + RANDOM % 20000))
M1=$BASE
M2=$((BASE + 1))
for p in "$M1" "$M2"; do
  python3 loadtest/mock_server.py --port "$p" --max-seqs 4 --token-delay 0.05 --prefill-delay 0.01 > "$T/mock-$p.log" 2>&1 &
  PIDS+=($!)
  echo "127.0.0.1:$p" > "$REG/$p"
done

PORT=$((BASE + 10))
for policy in rr jsq; do
  PORT=$((PORT + 1))
  script=hpc/router.py
  if [ "$policy" = "jsq" ]; then script=hpc/router_jsq.py; fi
  ROUTER_POLICY="$policy" ROUTER_CANCEL_ON_DISCONNECT=1 \
    python3 "$script" --port "$PORT" --registry "$REG" > "$T/router-$policy.log" 2>&1 &
  RP=$!
  PIDS+=("$RP")
  STATUS="http://127.0.0.1:$PORT/router/status"

  # 1. both replicas found
  seen=0
  for _ in $(seq 1 30); do
    if [ "$(json_get "$STATUS" 'd["count"]')" = "2" ]; then seen=1; break; fi
    sleep 1
  done
  check "$policy: router sees both replicas ($script)" "$seen"
  if [ "$seen" != "1" ]; then echo "      router log:"; sed 's/^/      /' "$T/router-$policy.log" | tail -20; kill "$RP" 2>/dev/null || true; continue; fi

  # 2. 20 requests at once
  CP=()
  for i in $(seq 1 20); do send "$PORT" 5 30 "$T/out-$policy-$i" & CP+=($!); done
  for p in "${CP[@]}"; do wait "$p" || true; done
  answered=$(grep -l '^data: ' "$T"/out-"$policy"-* 2>/dev/null | wc -l | tr -d ' ')
  check "$policy: 20 streamed /v1/completions requests answered ($answered of 20)" "$([ "$answered" = "20" ] && echo 1 || echo 0)"

  # 3. a client that gives up: 400 tokens take 20 s, the client stops after 1 s
  send "$PORT" 400 1 /dev/null
  sleep 3
  inflight=$(json_get "$STATUS" 'sum(d["active_requests"].values())')
  running=$(( $(mock_running "$M1") + $(mock_running "$M2") ))
  check "$policy: abandoned request dropped (router in flight $inflight, replicas running $running; want 0 and 0)" \
    "$([ "$inflight" = "0" ] && [ "$running" = "0" ] && echo 1 || echo 0)"
  grep -h "cancel on client disconnect" "$T/router-$policy.log" | sed 's/^/      /' || true

  kill "$RP" 2>/dev/null || true
done

echo
if [ "$FAILS" -eq 0 ]; then echo "ALL PASSED"; else echo "$FAILS CHECK(S) FAILED"; fi
exit "$FAILS"
