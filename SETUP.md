# Relay NYU HPC Burst Setup (Zero-to-Running)

Step-by-step setup for any team member on **NYU HPC Burst (Open OnDemand)** using `Qwen/Qwen2.5-7B-Instruct` on A100 GPUs (`c12m85-a100-1`).

---

## 1. One-Time Setup (CPU Terminal)

Open an OOD terminal (**Clusters -> >_Burst Shell Access** or a CPU Jupyter session on `n2c48m24`) and run:

```bash
# 1. Clone repo in $HOME
cd ~
git clone https://github.com/tanaydave/Relay-Cloud-ML.git
cd Relay-Cloud-ML

# 2. Configure relay.env (auto-fills your NetID; already 7B + 8192 ctx + MAX_REPLICAS=5)
cp config/relay.env.example config/relay.env
sed -i "s/REPLACE_WITH_YOUR_NETID/$USER/g" config/relay.env
sed -i 's/REPLACE_WITH_PINNED_VERSION/v0.6.3.post1/g' config/relay.env
chmod +x hpc/*.sh

# 3. Create Python venv in /scratch and install dependencies
python3 -m venv /scratch/$USER/relay_env
source /scratch/$USER/relay_env/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

# 4. Pull vLLM Singularity image (.sif) & Qwen2.5-7B-Instruct weights to /scratch
bash hpc/download_model.sh
```

---

## 2. Run Experiments (Strategies A, B, C)

```bash
cd ~/Relay-Cloud-ML
source /scratch/$USER/relay_env/bin/activate
rm -f /scratch/$USER/relay/registry/*

# Run ShareGPT v3 (Strategies A, B, C)
nohup bash hpc/run_study.sh sharegpt > logs/study_sharegpt.log 2>&1 &

# Or run Azure 2024 traces (azure_conv & azure_code × A, B, C)
# nohup bash hpc/run_study.sh azure > logs/study_azure.log 2>&1 &
```

---

## 3. Monitor & Clean Up

```bash
# Watch Slurm jobs & live vLLM metrics
watch -n 5 'squeue -u $USER; echo "---"; for f in /scratch/$USER/relay/registry/*; do [ -e "$f" ] || continue; ep=$(cat "$f"); echo "=== $(basename "$f") @ $ep ==="; curl -s "http://${ep}/metrics" | grep -E "^vllm:(gpu_cache_usage_perc|num_requests_running|num_requests_waiting)"; done'

# Emergency stop (releases all GPU hours)
scancel -u $USER -n relay-ctrl
scancel -u $USER -n relay-vllm
rm -f /scratch/$USER/relay/registry/*
```
