#!/bin/bash
# Submits every run of a study as a chain of Slurm control jobs that run one at a time.
# Usage (from the repo root, on the Burst login shell):
#   bash hpc/run_study.sh <study> [repeats]
#   studies: azure_code (a, b, c1, c2 on azure_code), azure (a, b, c on azure_conv and azure_code),
#            sharegpt (a, b, c), main, main3, sweep, warm (Locust patterns)
# Override settings for the whole study on the command line, for example:
#   MAX_REPLICAS=3 ROUTER_POLICY=rr bash hpc/run_study.sh azure_code
# The chain uses --dependency=singleton on the job name relay-ctrl, so you can log out after submitting.
# Runs whose folder already has requests.csv are skipped, so the script is safe to rerun.
set -euo pipefail
if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ] || [ $# -lt 1 ]; then
  sed -n '2,10p' "$0"; exit 0
fi
source hpc/relay_env.sh
mkdir -p logs

STUDY="$1"
REPEATS="${2:-}"

echo "=========================================================="
echo "Relay HPC Study Runner: $STUDY"
echo "Routing ${ROUTER_POLICY}, cancel on disconnect ${ROUTER_CANCEL_ON_DISCONNECT}, replicas ${MIN_REPLICAS} to ${MAX_REPLICAS}"
echo "C horizon ${COLD_START_S:-180} s, C1 ${C1_COLD_START_S} s, C2 ${C2_COLD_START_S} s, results study ${RESULTS_STUDY:-$STUDY}"
echo "=========================================================="

SUBMITTED=()
run_one() {
  local strat="$1" pat="$2" rep="$3" thresh="${4:-}"
  local target_dir
  target_dir="$(relay_run_dir "$STUDY" "$strat" "$pat" "$rep" "$thresh")"

  if [ -f "${target_dir}/requests.csv" ]; then
    echo "[Skip] ${target_dir} already has requests.csv"
    return 0
  fi

  local job_id
  job_id=$(sbatch --parsable --export=ALL --dependency=singleton \
    hpc/control.sbatch "$STUDY" "$strat" "$pat" "$rep" "$thresh")
  echo "[Queued] job ${job_id}: ${strat} ${pat} r${rep} ${thresh:+t${thresh}} -> ${target_dir}"
  SUBMITTED+=("$job_id")
}

case "$STUDY" in
  azure_code)
    # Strategies A, B and Strategy C with two prediction horizons, on the Azure 2024 code trace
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
  echo "Watch: squeue -u \$USER     Logs: logs/control-<job>.out"
fi
echo "=========================================================="
