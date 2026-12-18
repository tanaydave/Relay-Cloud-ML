#!/bin/bash
# Tests the HPC routers without a GPU, using fake vLLM servers (loadtest/mock_server.py) and a throwaway registry.
# Part 1, for rr (hpc/router.py), jsq and score (hpc/router_jsq.py, the C2 router):
#   1. the router finds both replicas  2. 20 streamed /v1/completions requests all get an answer
#   3. a request whose client gives up after 1 s is dropped on the replica; every in-flight count returns to 0
# Part 2, the C2 router (score) only:
#   4. with every replica full, requests wait in the router (reported as queued) and start in arrival order
#   5. a waiting request whose client gives up leaves the queue, and no slot is lost
#   6. a replica that joins later gets the lowest score and takes the new requests
#   7. the router reads each replica's KV cache use
# Usage (repo root, venv active; about 2 minutes): bash hpc/router_selftest.sh
# Prints PASS or FAIL per check; exit code 0 only if everything passed. Never touches the real registry.
set -euo pipefail
if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then sed -n '2,12p' "$0"; exit 0; fi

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
json_get() {  # json_get <router port> <python expression on d>
  curl -s --max-time 3 "http://127.0.0.1:$1/router/status" \
    | python3 -c "import sys, json; d = json.load(sys.stdin); print($2)" 2>/dev/null || echo "?"
}
mock_running() {
  curl -s --max-time 3 "http://127.0.0.1:$1/metrics" | awk '/^vllm:num_requests_running/ {s += $NF} END {print s + 0}'
}
send() {  # send <router port> <max_tokens> <curl max time> <output file> [timing file]
  local timing="${5:-/dev/null}"
  if [ "$timing" != "/dev/null" ]; then date +%s.%N > "$timing.launch"; fi
  curl -s -N --max-time "$3" -H 'Content-Type: application/json' -w '%{time_starttransfer}' -o "$4" \
    -d "{\"model\": \"m\", \"prompt\": \"hello\", \"max_tokens\": $2, \"stream\": true, \"ignore_eos\": true}" \
    "http://127.0.0.1:$1/v1/completions" > "$timing" 2>/dev/null || true
}
start_mock() {  # start_mock <port>: a fake replica, registered in the registry
  python3 loadtest/mock_server.py --port "$1" --max-seqs 4 --token-delay 0.05 --prefill-delay 0.01 > "$T/mock-$1.log" 2>&1 &
  PIDS+=($!)
  echo "127.0.0.1:$1" > "$REG/$1"
}
start_router() {  # start_router <policy> <port> [VAR=value ...]; echoes nothing, sets RP
  local policy="$1" port="$2"; shift 2
  local cmd=(hpc/router_jsq.py --policy "$policy")
  if [ "$policy" = "rr" ]; then cmd=(hpc/router.py --routing rr); fi
  env ROUTER_CANCEL_ON_DISCONNECT=1 C2_KV_INTERVAL_S=1 "$@" \
    python3 -u "${cmd[@]}" --port "$port" --registry "$REG" > "$T/router-$policy-$port.log" 2>&1 &
  RP=$!
  PIDS+=("$RP")
}
wait_count() {  # wait_count <router port> <n>: 1 if the router sees n replicas within 30 s
  for _ in $(seq 1 30); do
    if [ "$(json_get "$1" 'd["count"]')" = "$2" ]; then echo 1; return; fi
    sleep 1
  done
  echo 0
}

BASE=$((30000 + RANDOM % 20000))
M1=$BASE
M2=$((BASE + 1))
M3=$((BASE + 2))
start_mock "$M1"
start_mock "$M2"
PORT=$((BASE + 10))

# ---------------- Part 1: all three routing modes ----------------
for policy in rr jsq score; do
  PORT=$((PORT + 1))
  start_router "$policy" "$PORT"
  seen=$(wait_count "$PORT" 2)
  check "$policy: router sees both replicas" "$seen"
  if [ "$seen" != "1" ]; then sed 's/^/      /' "$T"/router-"$policy"-*.log | tail -20; kill "$RP" 2>/dev/null || true; continue; fi

  CP=()
  for i in $(seq 1 20); do send "$PORT" 5 30 "$T/out-$policy-$i" & CP+=($!); done
  for p in "${CP[@]}"; do wait "$p" || true; done
  answered=$(grep -l '^data: ' "$T"/out-"$policy"-* 2>/dev/null | wc -l | tr -d ' ')
  check "$policy: 20 streamed /v1/completions requests answered ($answered of 20)" "$([ "$answered" = "20" ] && echo 1 || echo 0)"

  send "$PORT" 400 1 /dev/null   # 400 tokens take 20 s; the client stops after 1 s
  sleep 3
  inflight=$(json_get "$PORT" 'sum(d["active_requests"].values())')
  running=$(( $(mock_running "$M1") + $(mock_running "$M2") ))
  check "$policy: abandoned request dropped (router in flight $inflight, replicas running $running; want 0 and 0)" \
    "$([ "$inflight" = "0" ] && [ "$running" = "0" ] && echo 1 || echo 0)"
  kill "$RP" 2>/dev/null || true
done

# ---------------- Part 2: the C2 router ----------------
# 4. Two slots per replica, so 4 requests fill both replicas. 8 requests of about 2 s each, sent 0.3 s apart:
#    requests 5 to 8 must wait in the router and then start in the order they arrived.
PORT=$((PORT + 1))
start_router score "$PORT" C2_SLOTS=2
check "score: router with 2 slots per replica sees both replicas" "$(wait_count "$PORT" 2)"
( for _ in $(seq 1 40); do json_get "$PORT" 'd["queued"]'; sleep 0.1; done > "$T/queued-samples" ) &
SAMPLER=$!
CP=()
for i in $(seq 1 8); do send "$PORT" 40 30 "$T/fifo-out-$i" "$T/fifo-time-$i" & CP+=($!); sleep 0.3; done
for p in "${CP[@]}"; do wait "$p" || true; done
wait "$SAMPLER" || true
max_queued=$(grep -E '^[0-9]+$' "$T/queued-samples" | sort -n | tail -1)
check "score: requests wait in the router when every replica is full (max queued ${max_queued:-?}; want 2 or more)" \
  "$([ "${max_queued:-0}" -ge 2 ] && echo 1 || echo 0)"
order=$(python3 - "$T" <<'EOF'
import sys
t = sys.argv[1]
starts = []
for i in range(1, 9):
    launch = float(open(f"{t}/fifo-time-{i}.launch").read().strip() or 0)
    ttfb = float(open(f"{t}/fifo-time-{i}").read().strip() or 0)
    starts.append((launch + ttfb, i))
waited = [i for _, i in sorted(starts) if i >= 5]
print("1" if waited == [5, 6, 7, 8] else "0", " ".join(map(str, waited)))
EOF
)
check "score: waiting requests start in arrival order (order ${order#* }; want 5 6 7 8)" "${order%% *}"

# 5. Fill all 4 slots for about 5 s, then send one request that gives up after 1 s while it waits in the router.
CP=()
for i in $(seq 1 4); do send "$PORT" 100 30 /dev/null & CP+=($!); done
sleep 0.5
send "$PORT" 5 1 /dev/null
sleep 1.5
q=$(json_get "$PORT" 'd["queued"]')
cancelled=$(json_get "$PORT" 'd["queue_cancelled"]')
for p in "${CP[@]}"; do wait "$p" || true; done
sleep 1
inflight=$(json_get "$PORT" 'sum(d["active_requests"].values())')
check "score: a waiting request whose client gives up leaves the queue (queued $q, cancelled $cancelled; want 0 and 1+)" \
  "$([ "$q" = "0" ] && [ "${cancelled:-0}" != "?" ] && [ "${cancelled:-0}" -ge 1 ] && echo 1 || echo 0)"
check "score: no slot lost after the queue drains (in flight $inflight; want 0)" "$([ "$inflight" = "0" ] && echo 1 || echo 0)"
kill "$RP" 2>/dev/null || true

# 6 and 7. A third replica joins after the first two are no longer new, and must win the next requests.
#    The bonus window is 20 s here (120 s in runs) so the first two age out quickly: a fresh router sees every
#    replica as new, which is why the old ones must age before the third joins.
PORT=$((PORT + 1))
start_router score "$PORT" C2_NEW_WINDOW_S=20
wait_count "$PORT" 2 > /dev/null
sleep 21
start_mock "$M3"
check "score: router sees the replica that joined later" "$(wait_count "$PORT" 3)"
new_lowest=$(json_get "$PORT" "int(min(d['scores'], key=d['scores'].get) == '127.0.0.1:$M3')")
check "score: the new replica has the lowest score ($(json_get "$PORT" 'd["scores"]'))" "$new_lowest"
CP=()
for i in $(seq 1 6); do send "$PORT" 40 30 /dev/null & CP+=($!); done
sleep 0.7
on_new=$(json_get "$PORT" "d['active_requests'].get('127.0.0.1:$M3', 0)")
check "score: the new replica takes the new requests ($on_new of 6 on it; want 5 or more)" \
  "$([ "$on_new" != "?" ] && [ "$on_new" -ge 5 ] && echo 1 || echo 0)"
sleep 1.5
kv_ok=$(json_get "$PORT" "int(all(v is not None for v in d['kv_cache'].values()) and len(d['kv_cache']) == 3)")
check "score: KV cache use read from every replica ($(json_get "$PORT" 'd["kv_cache"]'))" "$kv_ok"
for p in "${CP[@]}"; do wait "$p" || true; done
grep -h "cancel on client disconnect" "$T"/router-*.log | sort -u | sed 's/^/      /' || true

echo
if [ "$FAILS" -eq 0 ]; then echo "ALL PASSED"; else echo "$FAILS CHECK(S) FAILED"; fi
exit "$FAILS"
