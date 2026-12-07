#!/bin/bash
# Runs every experiment for a study in sequence on NYU HPC.
# Usage:
#   bash hpc/run_study.sh <main|main3|azure|sharegpt|jsq|sweep|warm> [repeats]
#   ROUTING=jsq bash hpc/run_study.sh azure   # any study with the join-the-shortest-queue router
#   CHAIN=1 bash hpc/run_study.sh jsq         # submit every run at once; Slurm runs them one after another
#                                             # (--dependency=singleton), so you can log off. Watch: squeue -u $USER
#
set -euo pipefail
source config/relay.env

STUDY="${1:-main}"
REPEATS="${2:-}"

echo "=========================================================="
echo "Relay HPC Study Runner: $STUDY"
echo "=========================================================="

run_one() {
  local strat="$1"
  local pat="$2"
  local rep="$3"
  local thresh="${4:-}"

  local target_dir="results/hpc/${STUDY}/${strat}_${pat}_r${rep}"
  if [ -n "$thresh" ]; then
    target_dir="${target_dir}_t${thresh}"
  fi
  if [ "${ROUTING:-rr}" != "rr" ]; then
    target_dir="${target_dir}_${ROUTING}"
  fi

  if [ -f "${target_dir}/requests.csv" ]; then
    echo "[Skip] Run ${strat}_${pat}_r${rep} already completed in ${target_dir}"
    return 0
  fi

  if [ "${CHAIN:-0}" = "1" ]; then
    # Slurm runs jobs named relay-ctrl one at a time (singleton), so nothing has to wait and poll.
    local chained=$(ROUTING="${ROUTING:-rr}" sbatch --parsable --export=ALL --dependency=singleton hpc/control.sbatch "$STUDY" "$strat" "$pat" "$rep" "$thresh")
    echo ">>> Chained job ${chained}: ${target_dir}"
    return 0
  fi

  echo ">>> Submitting Job: Study=$STUDY Strategy=$strat Pattern=$pat Repeat=$rep Threshold=$thresh"
  local job_id=$(ROUTING="${ROUTING:-rr}" sbatch --parsable --export=ALL hpc/control.sbatch "$STUDY" "$strat" "$pat" "$rep" "$thresh")
  echo "Job ID: $job_id queued. Waiting for completion..."

  while squeue -j "$job_id" 2>/dev/null | grep -q "$job_id"; do
    sleep 30
  done
  echo "Job $job_id finished!"
  sleep 60
}

if [ "$STUDY" == "main" ]; then
  # 18 runs: strategies a and b, patterns steady ramp spike, 3 repeats each
  for rep in $(seq 1 "${REPEATS:-3}"); do
    for pat in steady ramp spike; do
      run_one "a" "$pat" "$rep"
      run_one "b" "$pat" "$rep"
    done
  done

elif [ "$STUDY" == "main3" ]; then
  # 3-strategy comparison (a, b, c) across steady, ramp, spike
  for rep in $(seq 1 "${REPEATS:-3}"); do
    for pat in steady ramp spike; do
      run_one "a" "$pat" "$rep"
      run_one "b" "$pat" "$rep"
      run_one "c" "$pat" "$rep"
    done
  done

elif [ "$STUDY" == "azure" ]; then
  # 3-strategy comparison (a, b, c) on real Azure LLM Inference Trace 2024 (conv & code)
  for rep in $(seq 1 "${REPEATS:-1}"); do
    for pat in azure_conv azure_code; do
      run_one "a" "$pat" "$rep"
      run_one "b" "$pat" "$rep"
      run_one "c" "$pat" "$rep"
    done
  done

elif [ "$STUDY" == "jsq" ]; then
  # Queue-aware routing: Strategy C with round robin vs join the shortest queue, on ShareGPT and both Azure traces
  for rep in $(seq 1 "${REPEATS:-1}"); do
    for pat in sharegpt azure_conv azure_code; do
      ROUTING=rr run_one "c" "$pat" "$rep"
      ROUTING=jsq run_one "c" "$pat" "$rep"
    done
  done

elif [ "$STUDY" == "sharegpt" ]; then
  # 3-strategy comparison (a, b, c) on ShareGPT v3 prompts
  for rep in $(seq 1 "${REPEATS:-1}"); do
    run_one "a" "sharegpt" "$rep"
    run_one "b" "sharegpt" "$rep"
    run_one "c" "sharegpt" "$rep"
  done

elif [ "$STUDY" == "sweep" ]; then
  # Threshold sweep: strategy b, spike, thresholds 2, 5, 10, 2 repeats each
  for rep in 1 2; do
    for thresh in 2 5 10; do
      run_one "b" "spike" "$rep" "$thresh"
    done
  done

elif [ "$STUDY" == "warm" ]; then
  # Warm spare comparison: strategy b, spike, 3 repeats
  for rep in 1 2 3; do
    run_one "b" "spike" "$rep"
  done

else
  echo "Unknown study: $STUDY. Expected main, main3, azure, sharegpt, jsq, sweep or warm."
  exit 1
fi

echo "=========================================================="
echo "Study $STUDY completed successfully!"
echo "=========================================================="
