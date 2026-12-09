#!/bin/bash
# Relay warm GPU pool: collects POOL_SIZE single A100 replicas, keeps the idle ones busy with filler requests,
# runs a study from the pool once all are healthy, then releases every replica. See hpc/pool.py.
#
# Usage (host prompt, repo root):
#   sbatch hpc/pool.sbatch [study]        # default study: jsq
#   POOL_SIZE=3 sbatch --export=ALL hpc/pool.sbatch jsq
# Watch: tail -f logs/pool-<job id>.out     Stop everything: scancel -n relay-poolmgr,relay-pool,relay-ctrl
#SBATCH --job-name=relay-poolmgr
#SBATCH --account=csci_ga_3033_085-2026fa
#SBATCH --partition=n2c48m24
#SBATCH --cpus-per-task=2
#SBATCH --mem=8GB
#SBATCH --time=24:00:00
#SBATCH --output=logs/pool-%j.out

set -euo pipefail
if [ "${1:-}" = "--help" ]; then sed -n 2,8p "$0"; exit 0; fi
source config/relay.env
if [ -f "/scratch/${NETID}/relay_env/bin/activate" ]; then
  source "/scratch/${NETID}/relay_env/bin/activate"
fi

STUDY="${1:-jsq}"
export MODEL_ID RELAY_SCRATCH NETID
export POOL=1

# If this job ends for any reason (time limit, scancel, error), do not leave GPUs running.
cleanup() { scancel -u "$USER" -n relay-pool 2>/dev/null || true; }
trap cleanup EXIT

echo "[Pool job] $(date -Is) pool size ${POOL_SIZE:-5}, study ${STUDY}"
python3 -u hpc/pool.py serve --study "$STUDY"
