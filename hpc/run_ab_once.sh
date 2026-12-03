#!/bin/bash
# Runs Strategy A and Strategy B once (Spike traffic, Repeat 1) sequentially.
# Total time: ~26 minutes total (well within 1 hour 17 minutes).
set -euo pipefail
source config/relay.env

echo "=========================================================="
echo "Starting Quick A/B Comparison (Spike Traffic, 1 Repeat each)"
echo "Time limit safety: ~13 min per run"
echo "=========================================================="

run_test() {
  local strat="$1"
  echo ">>> Starting Strategy $strat (Spike)..."
  rm -f "${RELAY_SCRATCH}/registry/*" 2>/dev/null || true

  local job_id=$(sbatch --parsable hpc/control.sbatch main "$strat" spike 1)
  echo "Submitted Control Job $job_id. Monitoring progress..."

  while squeue -j "$job_id" 2>/dev/null | grep -q "$job_id"; do
    sleep 20
  done
  echo ">>> Strategy $strat Finished!"
  sleep 30
}

# 1. Run Strategy A
run_test "a"

# 2. Run Strategy B
run_test "b"

echo "=========================================================="
echo "BOTH Strategy A and Strategy B Runs Completed!"
echo "Results available in:"
echo "  results/hpc/main/a_spike_r1"
echo "  results/hpc/main/b_spike_r1"
echo "=========================================================="
