#!/bin/bash
# SeqStudio：FASTA + PDB 批量注释（核心能力，与 UniProt JSON 管线并列）
#
# 环境变量（可选）：
#   SEQSTUDIO_ROOT  本仓库根目录（默认：本脚本所在仓库根）
#   CONDA_SH / CONDA_ENV / JAVA_HOME
#   EXTERNAL_API_KEY / EXTERNAL_API_URL / EXTERNAL_MODEL_NAME
#
# 示例（与仓库内 examples/ 布局一致）：
#   PROTEINS_ROOT=examples bash scripts/run_fasta_pdb_annotation.sh
# 等价：python -m seq_annotation ...
#
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SEQSTUDIO_ROOT="${SEQSTUDIO_ROOT:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
cd "${SEQSTUDIO_ROOT}"

if [ -n "${CONDA_SH:-}" ]; then
  # shellcheck disable=SC1090
  source "${CONDA_SH}"
else
  if command -v conda >/dev/null 2>&1; then
    # shellcheck disable=SC1091
    source "$(conda info --base)/etc/profile.d/conda.sh"
  else
    echo "未找到 conda，请设置 CONDA_SH" >&2
    exit 1
  fi
fi
conda activate "${CONDA_ENV:-bioanalysis}"

if [ -n "${JAVA_HOME:-}" ]; then
  export PATH="${JAVA_HOME}/bin:${PATH}"
else
  echo "警告: 未设置 JAVA_HOME，InterProScan 可能失败（需要 JDK 11）" >&2
fi

export PYTHONUNBUFFERED=1

OUTPUT_BASE_DIR="${OUTPUT_BASE_DIR:-output/seq_annotation}"
PROTEINS_ROOT="${PROTEINS_ROOT:-}"

EXTERNAL_API_URL="${EXTERNAL_API_URL:-}"
EXTERNAL_API_KEY="${EXTERNAL_API_KEY:-}"
EXTERNAL_MODEL_NAME="${EXTERNAL_MODEL_NAME:-gpt-4o-mini}"

if [ -n "${PROTEINS_ROOT}" ]; then
  echo "====== FASTA+PDB（每蛋白子目录）: PROTEINS_ROOT=${PROTEINS_ROOT} ======"
  exec python -u -m seq_annotation \
    --proteins_root "${PROTEINS_ROOT}" \
    --output_base_dir "${OUTPUT_BASE_DIR}" \
    --external_api_url "${EXTERNAL_API_URL}" \
    --external_api_key "${EXTERNAL_API_KEY}" \
    --external_model_name "${EXTERNAL_MODEL_NAME}" \
    "$@"
else
  exec python -u -m seq_annotation \
    --output_base_dir "${OUTPUT_BASE_DIR}" \
    --external_api_url "${EXTERNAL_API_URL}" \
    --external_api_key "${EXTERNAL_API_KEY}" \
    --external_model_name "${EXTERNAL_MODEL_NAME}" \
    "$@"
fi
