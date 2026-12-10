#!/bin/bash
# vLLM replicas on one NYU HPC Burst node: one independent replica per GPU (no tensor parallelism).
# Default node: c24m170-a100-2 (2x A100 40 GB; that partition only accepts jobs that ask for both GPUs),
# so one job gives two single A100 replicas, registered as <job id>_0 and <job id>_1 for the router.
# Submitted by hpc/control.sbatch (first node) and hpc/autoscaler.py (scale ups; REPLICAS_PER_JOB=2).
# One replica on the 1x A100 partition: sbatch --partition=c12m85-a100-1 --gres=gpu:a100:1 hpc/vllm_replica.sbatch
#SBATCH --job-name=relay-vllm
#SBATCH --account=csci_ga_3033_085-2026fa
#SBATCH --partition=c24m170-a100-2
#SBATCH --gres=gpu:a100:2
#SBATCH --cpus-per-task=8
#SBATCH --mem=64GB
#SBATCH --time=02:00:00
#SBATCH --output=logs/vllm-%j.out

set -euo pipefail
source config/relay.env

REGISTRY="${RELAY_SCRATCH}/registry"
mkdir -p "$REGISTRY" logs
HOST=$(hostname)

export HF_HOME="/scratch/${NETID}/hf_cache"
export VLLM_CACHE_ROOT="/scratch/${NETID}/vllm_cache"
export HF_HUB_OFFLINE=1   # weights are pre-downloaded by hpc/download_model.sh

# Load container runtime if not already in PATH
if ! command -v singularity &>/dev/null && ! command -v apptainer &>/dev/null; then
  module load singularity 2>/dev/null || module load apptainer 2>/dev/null || true
fi
CONTAINER_CMD=$(command -v singularity || command -v apptainer)

IFS=',' read -r -a GPU_IDS <<< "${CUDA_VISIBLE_DEVICES:-0}"
echo "job ${SLURM_JOB_ID} on ${HOST}: ${#GPU_IDS[@]} GPU(s) (${CUDA_VISIBLE_DEVICES:-unset}) at $(date -Is)"

PIDS=()
NAMES=()
cleanup() {
  for n in "${NAMES[@]}"; do rm -f "${REGISTRY}/${n}"; done
  kill "${PIDS[@]}" 2>/dev/null || true
}
trap cleanup EXIT TERM INT

BASE_PORT=$((20000 + RANDOM % 20000))
for i in "${!GPU_IDS[@]}"; do
  gpu="${GPU_IDS[$i]}"
  port=$((BASE_PORT + i))
  name="${SLURM_JOB_ID}_${i}"
  # One vLLM server pinned to one GPU.
  SINGULARITYENV_CUDA_VISIBLE_DEVICES="$gpu" APPTAINERENV_CUDA_VISIBLE_DEVICES="$gpu" CUDA_VISIBLE_DEVICES="$gpu" \
    "$CONTAINER_CMD" exec --nv --bind "/scratch/${NETID}" "$HPC_SIF" \
      vllm serve "$HPC_MODEL_DIR" \
        --served-model-name "$MODEL_ID" \
        --host 0.0.0.0 --port "$port" \
        --max-model-len "$MAX_MODEL_LEN" \
      > "logs/vllm-${name}.log" 2>&1 &
  PIDS+=($!)
  # Register it; the router only sends to it once /health answers (after the model loads).
  echo "${HOST}:${port}" > "${REGISTRY}/${name}"
  NAMES+=("$name")
  echo "replica ${name}: GPU ${gpu}, ${HOST}:${port}, log logs/vllm-${name}.log"
done

# If either server stops, end the job, so the router never keeps a dead replica of a half-working node.
while true; do
  for p in "${PIDS[@]}"; do
    if ! kill -0 "$p" 2>/dev/null; then
      echo "a vLLM server ended at $(date -Is); stopping job ${SLURM_JOB_ID}"
      exit 1
    fi
  done
  sleep 5
done
