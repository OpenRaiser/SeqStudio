#!/bin/bash
#
# 【示例脚本】基于 gzip 压缩的 UniProt 风格 JSON（*.json.gz）分片批量注释
# 改编自大规模生产编排逻辑：脱敏、可移植路径；勿将 API Key 写入文件。
#
# 原 TrEMBL 分片场景：对某目录下多个 part_XXXX.json.gz 顺序跑 pipeline
#
# 功能:
#   - 对 Uniprot/trembl1_remainder_splits 下所有分片进行注释（不划分奇偶，全部处理）
#   - 自动检测已完成的分片，支持断点续传
#   - 逐个处理分片，每个分片约 5 万条蛋白质
#
# 用法:
#   1. 数据目录: Uniprot/trembl1_remainder_splits
#      文件格式: trembl1selected_part_XXXX.json.gz
#
#   2. 直接运行（处理所有未完成的分片）:
#      bash scripts/run_uniprot_json_gz_shards.example.sh
#
#   3. 处理指定范围: bash scripts/run_uniprot_json_gz_shards.example.sh 0 9
#   4. 从指定分片到最后: bash scripts/run_uniprot_json_gz_shards.example.sh 10
#
#   5. 使用 srun 提交（示例）:
#      srun ... bash scripts/run_uniprot_json_gz_shards.example.sh
#

set -e

# ============================================================
# 环境配置（示例：无个人路径、无密钥；请按需 export）
#   CONDA_SH      conda 的 conda.sh 路径（可选，否则尝试 conda info --base）
#   CONDA_ENV     默认 bioanalysis
#   JAVA_HOME     JDK 11（InterProScan 必需）
#   SEQSTUDIO_ROOT 仓库根目录（默认：本脚本所在仓库根）
#   EXTERNAL_API_KEY / EXTERNAL_API_URL / EXTERNAL_MODEL_NAME  LLM 调用
# ============================================================

SEQSTUDIO_ROOT="${SEQSTUDIO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")"/.. && pwd)}"
WORK_DIR="${SEQSTUDIO_ROOT}"

if [ -n "${CONDA_SH}" ]; then
  # shellcheck disable=SC1090
  source "${CONDA_SH}"
else
  if command -v conda >/dev/null 2>&1; then
    # shellcheck disable=SC1091
    source "$(conda info --base)/etc/profile.d/conda.sh"
  else
    echo "未找到 conda：请设置 CONDA_SH 指向 conda.sh" >&2
    exit 1
  fi
fi
conda activate "${CONDA_ENV:-bioanalysis}"

if [ -z "${JAVA_HOME:-}" ]; then
  echo "请设置 JAVA_HOME 为 JDK 11 根目录（InterProScan 需要）" >&2
  exit 1
fi
export PATH="${JAVA_HOME}/bin:${PATH}"

echo "🔧 验证环境..."
echo "   Python: $(which python)"
echo "   Java: $(java -version 2>&1 | head -1)"
which blastp > /dev/null 2>&1 && echo "   BLAST: $(which blastp)" || echo "   ⚠️  BLAST 未找到"
which foldseek > /dev/null 2>&1 && echo "   Foldseek: $(which foldseek)" || echo "   ⚠️  Foldseek 未找到"

# ============================================================
# 配置区域
# ============================================================

# 数据目录 - TrEMBL-1 剩余序列（与 trembl1_3m_splits 互补）
SPLITS_DIR="Uniprot/trembl1_remainder_splits"
OUTPUT_BASE_DIR="output/trembl1_remainder_production"
LOG_DIR="logs/trembl1_remainder_production"
PROGRESS_FILE="${OUTPUT_BASE_DIR}/progress.json"

# 资源配置
BLAST_THREADS=256
BLAST_PARALLEL_PROCESSES=4
FOLDSEEK_THREADS=128
PDB_DOWNLOAD_THREADS=64
TMHMM_PARALLEL_PROCESSES=32
LLM_CONCURRENCY=50

BATCH_SIZE=2000
OUTPUT_CHUNK_SIZE=2000

PDB_DIR="pdb_trembl1_remainder"

# API 配置
USE_INTERNAL_API=false
INTERNAL_API_URL=""
INTERNAL_API_KEY=""
INTERNAL_MODEL_NAME=""

EXTERNAL_API_URL="${EXTERNAL_API_URL:-}"
EXTERNAL_API_KEY="${EXTERNAL_API_KEY:?请设置 EXTERNAL_API_KEY（勿写入脚本或提交 git）}"
EXTERNAL_MODEL_NAME="${EXTERNAL_MODEL_NAME:-gpt-4o-mini}"

PAUSE_BETWEEN_SPLITS=false
PAUSE_SECONDS=10

USE_SINGLE_ROUND_LLM=true

TIMEOUT_MINUTES=10
MAX_RETRIES=10

# ============================================================
# 函数定义
# ============================================================

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1"
}

log_error() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] ❌ ERROR: $1" >&2
}

log_success() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] ✅ $1"
}

# 检查分片是否已完成
is_split_completed() {
    local split_idx=$1
    local split_name=$(printf "trembl1selected_part_%04d" $split_idx)
    local output_dir="${OUTPUT_BASE_DIR}/${split_name}_annotated"
    local metadata_file="${output_dir}/${split_name}_annotated_metadata.json"

    if [ -f "$metadata_file" ]; then
        local completed_batches=$(python3 -c "
import json
with open('$metadata_file') as f:
    data = json.load(f)
    print(data.get('processing', {}).get('completed_batches', 0))
" 2>/dev/null || echo "0")

        local total_batches=$(python3 -c "
import json
with open('$metadata_file') as f:
    data = json.load(f)
    print(data.get('processing', {}).get('total_batches', -1))
" 2>/dev/null || echo "-1")

        if [ "$completed_batches" = "$total_batches" ] && [ "$total_batches" != "-1" ] && [ "$total_batches" != "0" ]; then
            return 0
        fi
    fi

    return 1
}

# 获取分片文件列表
get_split_files() {
    ls -1 "${WORK_DIR}/${SPLITS_DIR}"/trembl1selected_part_*.json.gz 2>/dev/null | sort
}

get_split_count() {
    get_split_files | wc -l
}

# 清理 PDB 文件
cleanup_pdb_files() {
    local split_idx=$1
    if [ -n "$split_idx" ] && [ "$split_idx" != "exit" ]; then
        log "🧹 开始清理分片 ${split_idx} 的 PDB 文件..."
    else
        log "🧹 开始清理 PDB 文件..."
    fi

    if [ -d "${PDB_DIR}" ]; then
        local pdb_size_before=$(du -sh "${PDB_DIR}" 2>/dev/null | cut -f1)
        local pdb_file_count=$(find "${PDB_DIR}" -type f 2>/dev/null | wc -l)
        log "   PDB 目录: ${PDB_DIR}  文件数: ${pdb_file_count}  大小: ${pdb_size_before}"

        find "${PDB_DIR}" -type f -delete 2>/dev/null || true
        find "${PDB_DIR}" -type d -empty -delete 2>/dev/null || true

        if [ -n "$split_idx" ] && [ "$split_idx" != "exit" ]; then
            log_success "分片 ${split_idx} 的 PDB 文件清理完成"
        else
            log_success "PDB 文件清理完成"
        fi
    fi
}

# 处理单个分片
process_split() {
    local split_idx=$1
    local split_file=$2
    local current_num=$3
    local total_pending=$4
    local split_name=$(printf "trembl1selected_part_%04d" $split_idx)
    local output_dir="${OUTPUT_BASE_DIR}/${split_name}_annotated"
    local temp_dir="temp_${split_name}"
    local log_file="${LOG_DIR}/${split_name}.log"
    local retry_count=0

    echo ""
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    log "🔄 [进度: ${current_num}/${total_pending}] 开始处理分片 ${split_idx}: ${split_name}"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    log "   输入文件: ${split_file}"
    log "   输出目录: ${output_dir}"
    log "   日志文件: ${log_file}"
    log "   超时设置: ${TIMEOUT_MINUTES} 分钟无输出将自动重试"

    mkdir -p "${output_dir}"
    mkdir -p "${LOG_DIR}"

    API_ARGS=""
    if [ "$USE_INTERNAL_API" = true ]; then
        API_ARGS="--use_internal_api"
        [ -n "$INTERNAL_API_URL" ] && API_ARGS="${API_ARGS} --internal_api_url \"${INTERNAL_API_URL}\""
        [ -n "$INTERNAL_API_KEY" ] && API_ARGS="${API_ARGS} --internal_api_key \"${INTERNAL_API_KEY}\""
        [ -n "$INTERNAL_MODEL_NAME" ] && API_ARGS="${API_ARGS} --internal_model_name \"${INTERNAL_MODEL_NAME}\""
    else
        [ -n "$EXTERNAL_API_URL" ] && API_ARGS="${API_ARGS} --external_api_url \"${EXTERNAL_API_URL}\""
        [ -n "$EXTERNAL_API_KEY" ] && API_ARGS="${API_ARGS} --external_api_key \"${EXTERNAL_API_KEY}\""
        [ -n "$EXTERNAL_MODEL_NAME" ] && API_ARGS="${API_ARGS} --external_model_name \"${EXTERNAL_MODEL_NAME}\""
    fi

    [ "$USE_SINGLE_ROUND_LLM" = true ] && API_ARGS="${API_ARGS} --single_round_llm"

    while [ $retry_count -lt $MAX_RETRIES ]; do
        if [ $retry_count -gt 0 ]; then
            log "🔁 第 ${retry_count} 次重试分片 ${split_idx}..."
            [ -d "${temp_dir}" ] && rm -rf "${temp_dir}"
            cleanup_pdb_files $split_idx
            sleep 5
        fi

        > "${log_file}"

        eval python -m seqstudio_pipeline \
            --input_json_gz "${split_file}" \
            --output_dir "${output_dir}" \
            --temp_dir "${temp_dir}" \
            --pdb_dir "${PDB_DIR}" \
            --blast_num_threads ${BLAST_THREADS} \
            --blast_parallel_processes ${BLAST_PARALLEL_PROCESSES} \
            --foldseek_num_threads ${FOLDSEEK_THREADS} \
            --pdb_download_processes ${PDB_DOWNLOAD_THREADS} \
            --tmhmm_parallel_processes ${TMHMM_PARALLEL_PROCESSES} \
            --llm_concurrency ${LLM_CONCURRENCY} \
            --batch_size ${BATCH_SIZE} \
            --output_chunk_size ${OUTPUT_CHUNK_SIZE} \
            ${API_ARGS} \
            > >(tee -a "${log_file}") 2>&1 &

        local pipeline_pid=$!
        log "   Pipeline PID: ${pipeline_pid}"

        local timeout_seconds=$((TIMEOUT_MINUTES * 60))
        local last_size=0
        local stall_start_time=$(date +%s)
        local timed_out=false
        local check_count=0

        while kill -0 $pipeline_pid 2>/dev/null; do
            sleep 10
            ((check_count++)) || true
            if [ $((check_count % 3)) -eq 0 ]; then
                log "   ⏳ 分片 ${split_idx} 处理中... (已运行 $((check_count * 10 / 60)) 分钟)"
            fi

            local current_size=0
            [ -f "${log_file}" ] && current_size=$(stat -c%s "${log_file}" 2>/dev/null || echo "0")

            if [ "$current_size" -gt "$last_size" ]; then
                last_size=$current_size
                stall_start_time=$(date +%s)
            else
                local current_time=$(date +%s)
                local stall_duration=$((current_time - stall_start_time))
                if [ $stall_duration -ge $timeout_seconds ]; then
                    log_error "⏰ 超时！已 ${TIMEOUT_MINUTES} 分钟无新输出"
                    timed_out=true
                    pkill -P $pipeline_pid 2>/dev/null || true
                    kill -9 $pipeline_pid 2>/dev/null || true
                    wait $pipeline_pid 2>/dev/null || true
                    cleanup_pdb_files $split_idx
                    break
                fi
            fi
        done

        if [ "$timed_out" = false ]; then
            wait $pipeline_pid
            local exit_code=$?
            if [ $exit_code -eq 0 ]; then
                log_success "[进度: ${current_num}/${total_pending}] 分片 ${split_idx} 处理完成"
                cleanup_pdb_files $split_idx
                return 0
            else
                log_error "分片 ${split_idx} 处理失败 (exit code: ${exit_code})"
                cleanup_pdb_files $split_idx
            fi
        fi

        ((retry_count++)) || true
    done

    log_error "分片 ${split_idx} 在 ${MAX_RETRIES} 次尝试后仍然失败"
    cleanup_pdb_files $split_idx
    return 1
}

update_progress() {
    local total=$1
    local completed=$2
    local current=$3
    local status=$4

    python3 -c "
import json
import os
from datetime import datetime

progress = {
    'total_splits': $total,
    'completed_splits': $completed,
    'current_split': $current,
    'status': '$status',
    'last_update': datetime.now().isoformat(),
    'completion_rate': round($completed / $total * 100, 2) if $total > 0 else 0
}

os.makedirs(os.path.dirname('$PROGRESS_FILE'), exist_ok=True)
with open('$PROGRESS_FILE', 'w') as f:
    json.dump(progress, f, indent=2)
"
}

show_progress_summary() {
    local total=$1
    local completed=$2
    local failed=$3

    echo ""
    echo "╔════════════════════════════════════════════════════════════╗"
    echo "║                    📊 运行进度摘要                          ║"
    echo "╠════════════════════════════════════════════════════════════╣"
    printf "║  总分片数: %-10d                                      ║\n" $total
    printf "║  已完成:   %-10d (%.1f%%)                              ║\n" $completed $(echo "scale=1; $completed * 100 / $total" | bc)
    printf "║  待处理:   %-10d                                      ║\n" $((total - completed))
    [ $failed -gt 0 ] && printf "║  失败:     %-10d ⚠️                                   ║\n" $failed
    echo "╚════════════════════════════════════════════════════════════╝"
    echo ""
}

# ============================================================
# 主程序
# ============================================================

cleanup_on_exit() {
    local exit_code=$?
    log "🛑 脚本退出，清理 PDB 文件..."
    cleanup_pdb_files "exit"
    exit $exit_code
}

trap cleanup_on_exit EXIT INT TERM

main() {
    cd "${WORK_DIR}"

    START_SPLIT=${1:-0}
    END_SPLIT=${2:--1}

    echo ""
    echo "╔════════════════════════════════════════════════════════════╗"
    echo "║   🧬 TrEMBL-1 Remainder 大规模生产运行（全部分片）         ║"
    echo "╚════════════════════════════════════════════════════════════╝"
    echo ""
    log "工作目录: ${WORK_DIR}"
    log "数据目录: ${SPLITS_DIR}"
    log "输出目录: ${OUTPUT_BASE_DIR}"

    if [ "$USE_SINGLE_ROUND_LLM" = true ]; then
        log "LLM 模式: 单轮推理"
    else
        log "LLM 模式: 双轮推理"
    fi

    if [ ! -d "${SPLITS_DIR}" ]; then
        log_error "分片目录不存在: ${SPLITS_DIR}"
        exit 1
    fi

    SPLIT_FILES=($(get_split_files))
    TOTAL_SPLITS=${#SPLIT_FILES[@]}

    if [ $TOTAL_SPLITS -eq 0 ]; then
        log_error "未找到分片文件"
        exit 1
    fi

    log "找到 ${TOTAL_SPLITS} 个分片文件（每个分片约 5 万条序列）"

    if [ $END_SPLIT -eq -1 ]; then
        END_SPLIT=$((TOTAL_SPLITS - 1))
    fi

    log "处理范围: 分片 ${START_SPLIT} 到 ${END_SPLIT}（全部）"

    mkdir -p "${OUTPUT_BASE_DIR}"
    mkdir -p "${LOG_DIR}"
    mkdir -p "${PDB_DIR}"
    log "PDB 临时目录: ${PDB_DIR}"

    # 统计已完成与待处理（全部分片，不区分奇偶）
    COMPLETED_COUNT=0
    PENDING_SPLITS=()

    log "📊 检查已完成的分片..."
    for ((i=START_SPLIT; i<=END_SPLIT; i++)); do
        if is_split_completed $i; then
            ((COMPLETED_COUNT++)) || true
            log "   ✓ 分片 $i 已完成"
        else
            PENDING_SPLITS+=($i)
        fi
    done

    show_progress_summary $TOTAL_SPLITS $COMPLETED_COUNT 0

    if [ ${#PENDING_SPLITS[@]} -eq 0 ]; then
        log_success "所有分片都已完成！"
        exit 0
    fi

    log "📋 待处理的分片: ${PENDING_SPLITS[*]}"

    FAILED_SPLITS=()
    PROCESSED_COUNT=0

    for split_idx in "${PENDING_SPLITS[@]}"; do
        update_progress $TOTAL_SPLITS $COMPLETED_COUNT $split_idx "processing"

        CURRENT_NUM=$((PROCESSED_COUNT + 1))
        TOTAL_PENDING=${#PENDING_SPLITS[@]}
        split_file="${SPLIT_FILES[$split_idx]}"

        if process_split $split_idx "$split_file" $CURRENT_NUM $TOTAL_PENDING; then
            ((COMPLETED_COUNT++)) || true
            ((PROCESSED_COUNT++)) || true
        else
            FAILED_SPLITS+=($split_idx)
            ((PROCESSED_COUNT++)) || true
            log_error "分片 $split_idx 失败，继续处理下一个..."
        fi

        show_progress_summary $TOTAL_SPLITS $COMPLETED_COUNT ${#FAILED_SPLITS[@]}

        if [ "$PAUSE_BETWEEN_SPLITS" = true ] && [ $split_idx -lt $END_SPLIT ]; then
            log "⏸️  暂停 ${PAUSE_SECONDS} 秒..."
            sleep $PAUSE_SECONDS
        fi
    done

    update_progress $TOTAL_SPLITS $COMPLETED_COUNT -1 "completed"

    echo ""
    echo "╔════════════════════════════════════════════════════════════╗"
    echo "║                    🎉 运行完成                             ║"
    echo "╚════════════════════════════════════════════════════════════╝"

    show_progress_summary $TOTAL_SPLITS $COMPLETED_COUNT ${#FAILED_SPLITS[@]}

    if [ ${#FAILED_SPLITS[@]} -gt 0 ]; then
        log_error "以下分片处理失败: ${FAILED_SPLITS[*]}"
        log "可重新处理失败分片:"
        for failed_idx in "${FAILED_SPLITS[@]}"; do
            log "  bash run_trembl1_remainder_production.sh $failed_idx $failed_idx"
        done
        exit 1
    fi

    log_success "所有分片处理完成！"
    log "输出目录: ${OUTPUT_BASE_DIR}"
    log "日志目录: ${LOG_DIR}"
    log ""
    log "合并结果示例:"
    log "  python scripts/merge_swiss_results.py --input_dir output/trembl1_remainder_production --output_file output/trembl1_remainder_annotated.jsonl"
}

main "$@"
