#!/bin/bash
# One vLLM replica node on NYU HPC Burst (A100 or L4 GPU).
# Default: one 2x A100 node (c24m170-a100-2); the model is split over both GPUs (tensor parallel 2).
# That partition only accepts jobs that ask for both GPUs. For the 1x A100 partition, submit with
#   sbatch --partition=c12m85-a100-1 --gres=gpu:a100:1 hpc/vllm_replica.sbatch
# The tensor parallel size follows the number of GPUs Slurm gives the job.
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
PORT=$((20000 + RANDOM % 20000))
HOST=$(hostname)

export HF_HOME="/scratch/${NETID}/hf_cache"
export VLLM_CACHE_ROOT="/scratch/${NETID}/vllm_cache"
export HF_HUB_OFFLINE=1   # weights are pre-downloaded by hpc/download_model.sh

# Register this replica so the router can find it; the router also health checks it.
echo "${HOST}:${PORT}" > "${REGISTRY}/${SLURM_JOB_ID}"
cleanup() { rm -f "${REGISTRY}/${SLURM_JOB_ID}"; }
trap cleanup EXIT TERM INT

echo "job ${SLURM_JOB_ID} serving on ${HOST}:${PORT} at $(date -Is)"

# Load container runtime if not already in PATH
if ! command -v singularity &>/dev/null && ! command -v apptainer &>/dev/null; then
  module load singularity 2>/dev/null || module load apptainer 2>/dev/null || true
fi
CONTAINER_CMD=$(command -v singularity || command -v apptainer)

# One vLLM replica over all GPUs of this job: 1 GPU -> tp 1, 2 GPUs -> tp 2.
TP_SIZE=$(echo "${CUDA_VISIBLE_DEVICES:-0}" | awk -F, '{print NF}')
echo "tensor parallel size ${TP_SIZE} (CUDA_VISIBLE_DEVICES=${CUDA_VISIBLE_DEVICES:-unset})"

# Launch vLLM server
$CONTAINER_CMD exec --nv --bind "/scratch/${NETID}" "$HPC_SIF" \
  vllm serve "$HPC_MODEL_DIR" \
    --served-model-name "$MODEL_ID" \
    --host 0.0.0.0 --port "$PORT" \
    --max-model-len "$MAX_MODEL_LEN" \
    --tensor-parallel-size "$TP_SIZE"
