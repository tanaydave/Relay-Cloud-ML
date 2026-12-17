#!/bin/bash
# Submits every run of a study as a chain of Slurm control jobs that run one at a time.
# Usage (from the repo root, on the Burst login shell):
#   bash hpc/run_study.sh <study> [repeats]
#   studies: c2    (c2 on sharegpt and azure_conv, 720 s; compare with the original c runs)
#            hour  (a, b, c1, c2 on azure_conv_1h, azure_code_1h, sharegpt_1h; PATTERNS="..." picks some)
#            azure_code (a, b, c1, c2 on azure_code), azure (a, b, c on azure_conv and azure_code),
#            sharegpt (a, b, c), main, main3, sweep, warm (Locust patterns)
#   c1 = Strategy C with the round robin router, c2 = Strategy C with the central queue router.
# Override settings for the whole study on the command line, for example:
#   MAX_REPLICAS=10 COLD_START_S=60 CHAIN=sharegpt PATTERNS=sharegpt_1h bash hpc/run_study.sh hour
# Runs of one CHAIN (default: relay) go one at a time (--dependency=singleton on the job name relay-ctrl-<CHAIN>);
# different chains run side by side. You can log out after submitting.
# Runs whose folder already has requests.csv are skipped, so the script is safe to rerun.
set -euo pipefail
if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ] || [ $# -lt 1 ]; then
  sed -n '2,15p' "$0"; exit 0
fi
source hpc/relay_env.sh
mkdir -p logs

STUDY="$1"
REPEATS="${2:-}"

echo "=========================================================="
echo "Relay HPC Study Runner: $STUDY"
CHAIN="${CHAIN:-relay}"
echo "Replicas ${MIN_REPLICAS} to ${MAX_REPLICAS}, C horizon ${COLD_START_S} s, scale down window ${SCALE_DOWN_WINDOW_S} s"
echo "Routing for a, b, c: ${ROUTER_POLICY}; c1: rr; c2: central queue. Cancel on disconnect ${ROUTER_CANCEL_ON_DISCONNECT}"
echo "Chain relay-ctrl-${CHAIN}, results study ${RESULTS_STUDY:-$STUDY}"
echo "=========================================================="

SUBMITTED=()
CHECKED=" "
check_trace() {  # once per pattern: the trace file exists and every request fits in MAX_MODEL_LEN
  local pat="$1"
  case "$pat" in sharegpt*|azure_*) ;; *) return 0 ;; esac
  case "$CHECKED" in *" $pat "*) return 0 ;; esac
  if ! python3 loadtest/replay_azure.py --trace "$pat" --max-len "$MAX_MODEL_LEN" --check-only; then
    echo "[Stop] trace $pat is missing or too long; nothing submitted for it" >&2
    exit 1
  fi
  CHECKED="${CHECKED}${pat} "
}

run_one() {
  local strat="$1" pat="$2" rep="$3" thresh="${4:-}"
  local target_dir
  target_dir="$(relay_run_dir "$STUDY" "$strat" "$pat" "$rep" "$thresh")"
  check_trace "$pat"

  if [ -f "${target_dir}/requests.csv" ]; then
    echo "[Skip] ${target_dir} already has requests.csv"
    return 0
  fi

  local job_id
  job_id=$(sbatch --parsable --export=ALL --dependency=singleton --job-name="relay-ctrl-${CHAIN}" \
    hpc/control.sbatch "$STUDY" "$strat" "$pat" "$rep" "$thresh")
  echo "[Queued] job ${job_id}: ${strat} ${pat} r${rep} ${thresh:+t${thresh}} -> ${target_dir}"
  SUBMITTED+=("$job_id")
}

case "$STUDY" in
  c2)
    # Strategy C with the central queue router, on the two workloads of the original runs
    for pat in ${PATTERNS:-sharegpt azure_conv}; do check_trace "$pat"; done   # all checked before any submit
    for rep in $(seq 1 "${REPEATS:-1}"); do
      for pat in ${PATTERNS:-sharegpt azure_conv}; do run_one c2 "$pat" "$rep"; done
    done ;;
  hour)
    # 1 hour runs: A, B, C with round robin (c1) and C with the central queue (c2)
    for pat in ${PATTERNS:-azure_conv_1h azure_code_1h sharegpt_1h}; do check_trace "$pat"; done
    for rep in $(seq 1 "${REPEATS:-1}"); do
      for pat in ${PATTERNS:-azure_conv_1h azure_code_1h sharegpt_1h}; do
        for strat in a b c1 c2; do run_one "$strat" "$pat" "$rep"; done
      done
    done ;;
  azure_code)
    # Strategies A, B, C1 (round robin) and C2 (central queue) on the Azure 2024 code trace
    for rep in $(seq 1 "${REPEATS:-1}"); do
      for strat in a b c1 c2; do run_one "$strat" azure_code "$rep"; done
    done ;;
  azure)
    for rep in $(seq 1 "${REPEATS:-1}"); do
      for pat in azure_conv azure_code; do
        for strat in a b c; do run_one "$strat" "$pat" "$rep"; done
      done
    done ;;
  sharegpt)
    for rep in $(seq 1 "${REPEATS:-1}"); do
      for strat in a b c; do run_one "$strat" sharegpt "$rep"; done
    done ;;
  main)
    for rep in $(seq 1 "${REPEATS:-3}"); do
      for pat in steady ramp spike; do run_one a "$pat" "$rep"; run_one b "$pat" "$rep"; done
    done ;;
  main3)
    for rep in $(seq 1 "${REPEATS:-3}"); do
      for pat in steady ramp spike; do for strat in a b c; do run_one "$strat" "$pat" "$rep"; done; done
    done ;;
  sweep)
    for rep in 1 2; do for thresh in 2 5 10; do run_one b spike "$rep" "$thresh"; done; done ;;
  warm)
    for rep in 1 2 3; do run_one b spike "$rep"; done ;;
  *)
    echo "Unknown study: $STUDY. Run with --help for the list." >&2; exit 1 ;;
esac

echo "=========================================================="
if [ ${#SUBMITTED[@]} -eq 0 ]; then
  echo "Nothing to submit: every run already has results."
else
  echo "Queued ${#SUBMITTED[@]} runs, one at a time: ${SUBMITTED[*]}"
  echo "Watch: squeue -u \$USER     Logs: logs/control-<job>.out, logs/autoscaler-<job>.log, logs/router-<job>.log"
fi
echo "=========================================================="
