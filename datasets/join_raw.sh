#!/usr/bin/env bash
# Rebuild the full raw dataset files from the pieces in datasets/raw_parts/. Safe to rerun. Uses no network.
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: bash datasets/join_raw.sh [--out DIR]

GitHub refuses files over 100 MB, so each raw download is stored gzip compressed and split into
pieces of at most 95 MiB in datasets/raw_parts/. This script joins and unzips them into
datasets/raw/ (or --out DIR) and checks each result against datasets/raw_parts/SHA256SUMS:
  AzureLLMInferenceTrace_conv_1week.csv      1.1 GB   Azure LLM Inference Trace 2024, conversation
  AzureLLMInferenceTrace_code_1week.csv      692 MB   Azure LLM Inference Trace 2024, coding
  ShareGPT_V3_unfiltered_cleaned_split.json  673 MB   ShareGPT v3
Files that already exist with the right checksum are skipped.
Success ends with "all 3 files OK".
USAGE
}
for a in "$@"; do [[ "$a" == "-h" || "$a" == "--help" ]] && { usage; exit 0; }; done

HERE="$(cd "$(dirname "$0")" && pwd)"
PARTS="${HERE}/raw_parts"
OUT="${HERE}/raw"
[[ "${1:-}" == "--out" ]] && OUT="${2:?--out needs a directory}"
mkdir -p "$OUT"

sha() { if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }

ok=0
while read -r expected name; do
  target="${OUT}/${name}"
  if [[ -f "$target" && "$(sha "$target")" == "$expected" ]]; then
    echo "skip  ${name} (already there, checksum OK)"
    ok=$((ok + 1)); continue
  fi
  pieces=("${PARTS}/${name}.gz.part"*)
  [[ -e "${pieces[0]}" ]] || { echo "ERROR: no pieces for ${name} in ${PARTS}" >&2; exit 1; }
  echo "join  ${name} from ${#pieces[@]} piece(s)"
  cat "${pieces[@]}" | gzip -dc > "${target}.tmp"
  got="$(sha "${target}.tmp")"
  if [[ "$got" != "$expected" ]]; then
    rm -f "${target}.tmp"
    echo "ERROR: ${name} checksum ${got}, expected ${expected}" >&2; exit 1
  fi
  mv -f "${target}.tmp" "$target"
  ok=$((ok + 1))
done < "${PARTS}/SHA256SUMS"
echo "all ${ok} files OK in ${OUT}"
