#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SeqStudio：基于 FASTA + PDB 的批量注释（核心能力之一）

两种输入布局（与 UniProt JSON 管线并列，见 `python -m seqstudio_pipeline`）：

1. **扁平目录**：`--dataset_root` 下每个子目录名对应 `--datasets` 中一项；子目录内按文件名 stem 配对 `*.fasta` + `*.pdb`。
2. **每蛋白一子目录（推荐）**：`--proteins_root` 指向父目录，其下每个子目录为一个蛋白，内含至少一个 `.fasta`/`.fa` 与一个 `.pdb`。

运行完整工具链：InterProScan、BLAST、Foldseek、TMHMM → GO 整合 → LLM（单轮或双轮）→ JSONL 分片输出
（primaryAccession / sequence / seqStudioComments / seqStudioSummary / toolResult）。

断点续跑：输出目录内 `checkpoint/batch_checkpoint.json`。
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from threading import Lock


# -----------------------------------------------------------------------------
# 路径与依赖导入
# -----------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from seqstudio_pipeline.config import PipelineConfig  # 复用默认配置与参数语义
from seqstudio_pipeline.output_handler import ShardedOutputWriter, MetadataGenerator, OutputFormatter, print_final_summary
from seqstudio_pipeline.tools import BLASTRunner, TMHMMRunner, InterProScanRunner
from seqstudio_pipeline.go_handler import GOIntegrator
from seqstudio_pipeline.llm_handler import PromptGenerator, LLMCaller, get_default_structured_prediction

from tools.foldseek import run_foldseek_analysis
from utils.parse_structured_prediction import (
    parse_structured_prediction_with_evidence,
    parse_single_round_response,
)

# -----------------------------------------------------------------------------
# stdout/stderr 刷新策略
# -----------------------------------------------------------------------------
#
# 在 srun/批处理环境通常没有 TTY，Python 默认对 stdout 进行块缓冲，
# 会出现“很久没有任何新输出”的错觉。这里强制行缓冲，并让本文件内的 print 默认 flush。
try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

print = functools.partial(print, flush=True)  # noqa: A001


# -----------------------------------------------------------------------------
# 数据结构
# -----------------------------------------------------------------------------

@dataclass
class FastaPdbRecord:
    protein_id: str
    fasta_path: Optional[Path]
    pdb_path: Optional[Path]
    sequence: str


# -----------------------------------------------------------------------------
# 工具函数
# -----------------------------------------------------------------------------

def _now_ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _read_single_fasta_sequence(fasta_path: Path) -> Tuple[str, str]:
    """读取单条 fasta，返回 (header_id, sequence)。"""
    header = None
    seq_parts: List[str] = []
    with open(fasta_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if line.startswith(">"):
                if header is None:
                    header = line[1:].split()[0]
                continue
            seq_parts.append(line)
    seq = "".join(seq_parts).strip().upper()
    if not header:
        header = fasta_path.stem
    return header, seq


def _extract_sequence_from_pdb_ca(pdb_path: Path) -> str:
    """
    从 PDB 文件中用 CA 原子粗略抽取氨基酸序列（与 tools/foldseek.py 的方法一致思路）。
    用于缺失 fasta 的兜底；不追求多链/插入码精确处理。
    """
    aa_map = {
        "ALA": "A", "ARG": "R", "ASN": "N", "ASP": "D", "CYS": "C",
        "GLN": "Q", "GLU": "E", "GLY": "G", "HIS": "H", "ILE": "I",
        "LEU": "L", "LYS": "K", "MET": "M", "PHE": "F", "PRO": "P",
        "SER": "S", "THR": "T", "TRP": "W", "TYR": "Y", "VAL": "V",
    }
    residues: List[Tuple[int, str]] = []
    with open(pdb_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if line.startswith("ATOM") and line[12:16].strip() == "CA":
                res_name = line[17:20].strip()
                try:
                    res_num = int(line[22:26].strip())
                except Exception:
                    continue
                residues.append((res_num, res_name))
    residues.sort(key=lambda x: x[0])
    seq = "".join(aa_map.get(res, "") for _, res in residues)
    return seq


def _build_minimal_raw_entry(protein_id: str, sequence: str, source: str, pdb_path: Optional[Path]) -> Dict:
    """构造一个最小可评测的“类 UniProt”条目结构。"""
    entry = {
        "entryType": "OrphanProtein",
        "primaryAccession": protein_id,
        "sequence": {
            "value": sequence,
            "length": len(sequence),
        },
        # 保留一些常见字段，便于后续工具/脚本兼容
        "proteinDescription": {
            "recommendedName": {
                "fullName": {"value": "Orphan protein"}
            }
        },
        "organism": {
            "scientificName": "Unknown",
        },
        "orphanDataset": source,
    }
    if pdb_path:
        entry["structureFiles"] = [{"path": str(pdb_path)}]
    return entry


def _load_records_from_protein_folders(parent_dir: Path) -> List[FastaPdbRecord]:
    """
    从「每蛋白一个子目录」的结构收集记录（``--proteins_root`` 指向父目录）：
    - 遍历 parent_dir 下每个子目录
    - 每个子目录内取任意一个 .fasta/.fa 与任意一个 .pdb 配对，protein_id = 子目录名
    - 若无 fasta 则尝试从 PDB 抽序列；若无序列则跳过
    """
    records: List[FastaPdbRecord] = []
    for subdir in sorted(parent_dir.iterdir()):
        if not subdir.is_dir():
            continue
        protein_id = subdir.name
        fasta_files = sorted([p for p in subdir.iterdir() if p.is_file() and p.suffix.lower() in [".fasta", ".fa"]])
        pdb_files = sorted([p for p in subdir.iterdir() if p.is_file() and p.suffix.lower() == ".pdb"])
        fasta_path = fasta_files[0] if fasta_files else None
        pdb_path = pdb_files[0] if pdb_files else None

        seq = ""
        if fasta_path:
            _, seq = _read_single_fasta_sequence(fasta_path)
        if not seq and pdb_path:
            seq = _extract_sequence_from_pdb_ca(pdb_path)
        if not seq:
            print(f"[{_now_ts()}] ⚠️  跳过 {protein_id}: 无法从 FASTA/PDB 得到序列")
            continue
        if not pdb_path:
            print(f"[{_now_ts()}] ⚠️  {protein_id}: 缺失 PDB，将跳过 Foldseek")

        records.append(
            FastaPdbRecord(
                protein_id=protein_id,
                fasta_path=fasta_path,
                pdb_path=pdb_path,
                sequence=seq,
            )
        )
    return records


def _load_flat_layout_records(dataset_dir: Path) -> List[FastaPdbRecord]:
    """
    从数据集目录收集记录（扁平结构：同目录下 *.fasta 与 *.pdb 按 stem 配对）：
    - 首选以 .fasta 为主键
    - 对于只有 .pdb 没有 .fasta 的样本，尝试从 PDB 抽取序列并纳入
    - 对于缺失 PDB 的样本，会保留记录但 foldseek 会跳过该样本（同时给出警告）
    """
    fasta_files = sorted([p for p in dataset_dir.iterdir() if p.is_file() and p.suffix.lower() in [".fasta", ".fa"]])
    pdb_files = sorted([p for p in dataset_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdb"])

    fasta_by_stem = {p.stem: p for p in fasta_files}
    pdb_by_stem = {p.stem: p for p in pdb_files}

    stems = sorted(set(fasta_by_stem.keys()) | set(pdb_by_stem.keys()))
    records: List[FastaPdbRecord] = []

    for stem in stems:
        fasta_path = fasta_by_stem.get(stem)
        pdb_path = pdb_by_stem.get(stem)

        seq = ""
        protein_id = stem

        if fasta_path:
            header_id, seq = _read_single_fasta_sequence(fasta_path)
            # 以文件名 stem 为唯一 ID（避免 header 与文件名不一致导致配对失败）
            # 但若 header_id 为空，已默认 stem
            protein_id = stem
            if not seq and pdb_path:
                seq = _extract_sequence_from_pdb_ca(pdb_path)
        elif pdb_path:
            seq = _extract_sequence_from_pdb_ca(pdb_path)

        if not seq:
            print(f"[{_now_ts()}] ⚠️  跳过 {stem}: 无法从 FASTA/PDB 得到序列")
            continue

        if not pdb_path:
            print(f"[{_now_ts()}] ⚠️  {stem}: 缺失 PDB，将跳过 Foldseek，但其它工具仍可运行")

        records.append(
            FastaPdbRecord(
                protein_id=protein_id,
                fasta_path=fasta_path,
                pdb_path=pdb_path,
                sequence=seq,
            )
        )

    return records


def _load_checkpoint(checkpoint_file: Path) -> Optional[Dict]:
    if not checkpoint_file.exists():
        return None
    try:
        with open(checkpoint_file, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"[{_now_ts()}] ⚠️  读取检查点失败: {checkpoint_file} ({e})")
        return None


def _save_checkpoint(checkpoint_file: Path, payload: Dict) -> None:
    checkpoint_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = checkpoint_file.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(tmp, checkpoint_file)


# -----------------------------------------------------------------------------
# 主流程：单个数据集注释
# -----------------------------------------------------------------------------

def annotate_dataset(dataset_name: str, dataset_dir: Path, output_base_dir: Path, config: PipelineConfig,
                     temp_root: Optional[Path] = None, dry_run: bool = False,
                     records: Optional[List[FastaPdbRecord]] = None,
                     max_records: Optional[int] = None,
                     record_offset: int = 0) -> None:
    start_ts = _now_ts()
    output_base = f"{dataset_name}_annotated"
    output_dir = output_base_dir / output_base
    output_dir.mkdir(parents=True, exist_ok=True)

    shards_dir = output_dir / f"{output_base}_shards"
    shards_dir.mkdir(parents=True, exist_ok=True)

    index_file = output_dir / f"{output_base}_index.jsonl"
    metadata_file = output_dir / f"{output_base}_metadata.json"
    llm_calls_file = output_dir / f"{output_base}_llm_calls.jsonl"
    checkpoint_dir = output_dir / "checkpoint"
    checkpoint_file = checkpoint_dir / "batch_checkpoint.json"

    # 临时目录：默认放在输出目录内；若指定了 temp_root，则为每个数据集创建子目录，避免误删共享目录
    if temp_root is None:
        temp_root = output_dir / "temp"
    temp_root = temp_root / dataset_name
    temp_root.mkdir(parents=True, exist_ok=True)

    print("\n" + "═" * 80)
    print(f"🧬 SeqStudio FASTA+PDB 注释：{dataset_name}")
    print("═" * 80)
    print(f"📅 启动时间: {start_ts}")
    print(f"📥 数据集目录: {dataset_dir}")
    print(f"📤 输出目录: {output_dir}")
    print(f"📦 分片目录: {shards_dir}")
    print(f"📝 LLM 对话日志: {llm_calls_file}")
    print(f"🧩 批大小: {config.batch_size}")
    print(f"🤖 LLM 模式: {'单轮' if config.single_round_llm else '双轮'} | 并发 {config.llm_concurrency} | 内网API {config.use_internal_api}")
    print(f"🔧 工具: InterProScan={config.interproscan_path} | BLASTdb={config.blast_database} | Foldseek={'开' if config.use_foldseek else '关'} | TMHMM={config.tmhmm_path}")

    # 收集输入记录（若未传入则从 dataset_dir 按扁平结构加载）
    if records is None:
        records = _load_flat_layout_records(dataset_dir)
    if not records:
        print(f"[{_now_ts()}] ❌ 未找到可用的 FASTA/PDB 输入，跳过 {dataset_name}")
        return

    # 固定顺序：按 protein_id
    records.sort(key=lambda r: r.protein_id)
    if record_offset > 0:
        if record_offset >= len(records):
            print(f"[{_now_ts()}] ❌ record_offset={record_offset} 超出序列数 {len(records)}")
            return
        records = records[record_offset:]
        print(f"[{_now_ts()}] ⏭️  跳过前 {record_offset} 条，从 {records[0].protein_id} 开始")
    if max_records is not None and max_records > 0:
        records = records[:max_records]
    total = len(records)
    print(f"[{_now_ts()}] 📊 待注释序列数: {total}" + (f"（max_records={max_records}）" if max_records else ""))

    if dry_run:
        print(f"[{_now_ts()}] ✅ dry-run：仅完成输入扫描与路径创建，不运行工具与 LLM")
        return

    # 恢复检查点（按已写入条目数跳过）
    skip_records = 0
    saved_shard_tracker = None
    ckpt = _load_checkpoint(checkpoint_file)
    if ckpt:
        skip_records = int(ckpt.get("processed_records", 0) or 0)
        saved_shard_tracker = ckpt.get("shard_tracker")
        print(f"[{_now_ts()}] 📂 从检查点继续：已处理 {skip_records} 条")

    # LLM 调用日志（每条序列完整保留 prompt/messages/response，便于审计）
    llm_calls_lock = Lock()
    llm_calls_mode = "a" if skip_records > 0 else "w"
    with open(llm_calls_file, llm_calls_mode, encoding="utf-8") as _:
        pass

    def _append_llm_call(rec: Dict) -> None:
        with llm_calls_lock:
            with open(llm_calls_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    # 初始化输出写入器
    output_writer = ShardedOutputWriter(
        shards_dir=str(shards_dir),
        output_base=output_base,
        chunk_size=config.output_chunk_size,
        compress=config.compress_output,
        create_index=config.create_index,
        debug_mode=config.debug_mode,
    )

    if saved_shard_tracker:
        output_writer.restore_tracker_state(saved_shard_tracker)
        # 截断索引文件到检查点位置
        if config.create_index and index_file.exists():
            try:
                with open(index_file, "r", encoding="utf-8") as f:
                    lines = f.readlines()
                expected = output_writer.total_records
                if len(lines) > expected:
                    with open(index_file, "w", encoding="utf-8") as f:
                        f.writelines(lines[:expected])
                    print(f"[{_now_ts()}] 🔧 截断索引文件: {len(lines)} → {expected}")
            except Exception as e:
                print(f"[{_now_ts()}] ⚠️  截断索引文件失败: {e}")

    # 初始化工具/LLM组件
    blast_runner = BLASTRunner(
        database=config.blast_database,
        expect_value=config.expect_value,
        num_threads=config.blast_num_threads,
        parallel_processes=config.blast_parallel_processes,
        min_parallel_sequences=getattr(config, "blast_min_parallel_sequences", 256),
        debug_mode=config.debug_mode,
        debug_dir=None,
    )
    tmhmm_runner = TMHMMRunner(
        tmhmm_path=config.tmhmm_path,
        parallel_processes=config.tmhmm_parallel_processes,
        debug_mode=config.debug_mode,
        debug_dir=None,
    )
    interpro_runner = InterProScanRunner(
        interproscan_path=config.interproscan_path,
        libraries=config.interproscan_libraries,
        debug_mode=config.debug_mode,
        debug_dir=None,
    )
    go_integrator = GOIntegrator(
        go_topk=config.go_topk,
        use_foldseek=config.use_foldseek,
        foldseek_database=config.foldseek_database,
    )
    prompt_generator = PromptGenerator(
        pfam_descriptions_path=config.pfam_descriptions_path,
        go_info_path=config.go_info_path,
        debug_mode=config.debug_mode,
        n_process_prompt=config.n_process_prompt,
    )
    llm_caller = LLMCaller(
        use_internal_api=config.use_internal_api,
        internal_api_url=config.internal_api_url,
        internal_api_key=config.internal_api_key,
        internal_model_name=config.internal_model_name,
        external_api_url=config.external_api_url,
        external_api_key=config.external_api_key,
        external_model_name=config.external_model_name,
        concurrency=config.llm_concurrency,
        debug_mode=config.debug_mode,
    )

    # 统计
    total_start = time.time()
    step_times: Dict[str, float] = {}
    step_stats: Dict[str, Dict] = {}
    batch_stats = {
        "total_batches": 0,
        "completed_batches": 0,
        "pdb_stats": {"downloaded": 0, "skipped": 0, "failed": 0},  # 这里不做下载，仅占位保持格式一致
        "llm_completed": 0,
        "llm_failed": 0,
    }
    failed_ids_all: List[str] = []

    try:
        # 批处理
        start_idx = max(0, skip_records)
        for batch_start in range(start_idx, total, config.batch_size):
            batch_stats["total_batches"] += 1
            batch_idx = (batch_start // config.batch_size) + 1
            batch_records = records[batch_start: batch_start + config.batch_size]
            protein_ids = [r.protein_id for r in batch_records]

            print("\n" + "─" * 80)
            print(f"[{_now_ts()}] 🔄 批次 {batch_idx} | {len(batch_records)} 条 | 范围 {batch_start}:{batch_start + len(batch_records)}")
            print("─" * 80)

            batch_temp_dir = temp_root / f"batch_{batch_idx:04d}"
            if batch_temp_dir.exists():
                # 避免旧数据干扰
                for child in batch_temp_dir.iterdir():
                    if child.is_file():
                        child.unlink()
            batch_temp_dir.mkdir(parents=True, exist_ok=True)

            # 准备 batch 序列与 raw_entries
            batch_sequences: Dict[str, str] = {r.protein_id: r.sequence for r in batch_records}
            batch_raw_entries: Dict[str, Dict] = {
                r.protein_id: _build_minimal_raw_entry(
                    protein_id=r.protein_id,
                    sequence=r.sequence,
                    source=dataset_name,
                    pdb_path=r.pdb_path,
                )
                for r in batch_records
            }

            # 写 batch FASTA
            t0 = time.time()
            batch_fasta = batch_temp_dir / "batch.fasta"
            with open(batch_fasta, "w", encoding="utf-8") as f:
                for pid, seq in batch_sequences.items():
                    f.write(f">{pid}\n{seq}\n")
            step_times["创建FASTA文件"] = step_times.get("创建FASTA文件", 0) + (time.time() - t0)

            # Step 1: 工具运行（完整 SeqStudio：InterProScan / BLAST / Foldseek / TMHMM）
            print(f"[{_now_ts()}] 🔧 运行工具：InterProScan / BLAST / Foldseek / TMHMM")
            tool_start = time.time()

            interproscan_info: Dict = {}
            blast_info: Dict = {}
            tmhmm_results: Dict = {}
            foldseek_info: Dict = {}

            t1 = time.time()
            interproscan_info = interpro_runner.run_if_needed(
                fasta_path=str(batch_fasta),
                pfam_info={},  # 无预计算 Pfam，强制跑 InterProScan
                sequences=batch_sequences,
                temp_dir=str(batch_temp_dir),
                run_if_no_pfam=True,
            )
            step_times["InterProScan分析"] = step_times.get("InterProScan分析", 0) + (time.time() - t1)

            t2 = time.time()
            blast_info = blast_runner.run(str(batch_fasta), str(batch_temp_dir))
            step_times["BLAST分析"] = step_times.get("BLAST分析", 0) + (time.time() - t2)
            for pid in protein_ids:
                if pid not in blast_info:
                    blast_info[pid] = {"sequence": batch_sequences.get(pid, ""), "blast_results": []}

            t3 = time.time()
            tmhmm_results = tmhmm_runner.run(batch_sequences, str(batch_temp_dir))
            step_times["TMHMM预测"] = step_times.get("TMHMM预测", 0) + (time.time() - t3)

            if config.use_foldseek:
                t4 = time.time()
                batch_pdb_dir = batch_temp_dir / "batch_pdb"
                if batch_pdb_dir.exists():
                    for child in batch_pdb_dir.iterdir():
                        if child.is_file():
                            child.unlink()
                batch_pdb_dir.mkdir(parents=True, exist_ok=True)

                copied = 0
                for r in batch_records:
                    if not r.pdb_path or not r.pdb_path.exists():
                        continue
                    dst = batch_pdb_dir / f"{r.protein_id}.pdb"
                    try:
                        if dst.exists():
                            dst.unlink()
                        os.symlink(os.path.abspath(str(r.pdb_path)), str(dst))
                        copied += 1
                    except OSError:
                        import shutil
                        shutil.copy2(str(r.pdb_path), str(dst))
                        copied += 1

                if copied == 0:
                    print(f"[{_now_ts()}] ⚠️  本批次无 PDB 文件，跳过 Foldseek")
                    foldseek_info = {pid: {"sequence": batch_sequences.get(pid, ""), "foldseek_results": []} for pid in protein_ids}
                else:
                    foldseek_output = batch_temp_dir / "foldseek_results.m8"
                    foldseek_info = run_foldseek_analysis(
                        pdb_file=str(batch_pdb_dir),
                        database=config.foldseek_database,
                        evalue=config.expect_value,
                        num_threads=config.foldseek_num_threads,
                        output_file=str(foldseek_output),
                        temp_dir=str(batch_temp_dir / "foldseek_tmp"),
                    )
                    for pid in protein_ids:
                        if pid not in foldseek_info:
                            foldseek_info[pid] = {"sequence": batch_sequences.get(pid, ""), "foldseek_results": []}

                step_times["Foldseek分析"] = step_times.get("Foldseek分析", 0) + (time.time() - t4)
            else:
                foldseek_info = {
                    pid: {"sequence": batch_sequences.get(pid, ""), "foldseek_results": []}
                    for pid in protein_ids
                }

            step_times["工具分析总计"] = step_times.get("工具分析总计", 0) + (time.time() - tool_start)

            # Step 2: GO 整合（孤儿无 UniProt GO）
            print(f"[{_now_ts()}] 🧬 整合 GO 信息")
            t_go = time.time()
            protein_go_dict = go_integrator.integrate(interproscan_info, blast_info, foldseek_info, uniprot_go_info={})
            step_times["整合GO信息"] = step_times.get("整合GO信息", 0) + (time.time() - t_go)

            # Step 3-4: LLM
            if config.single_round_llm:
                print(f"[{_now_ts()}] 🤖 LLM 单轮推理（Summary + Structured）")
                t_llm = time.time()

                prompts_dict, tool_data_dict = prompt_generator.generate_batch_parallel_single_round(
                    protein_ids=protein_ids,
                    interproscan_info=interproscan_info,
                    protein_go_dict=protein_go_dict,
                    tmhmm_results=tmhmm_results,
                    shutdown_check=None,
                    return_tool_data=True,
                    batch_sequences=batch_sequences,
                    blast_info=blast_info,
                    foldseek_info=foldseek_info,
                )

                llm_results = llm_caller.batch_call(prompts_dict, checkpoint_manager=None, shutdown_check=None)

                llm_completed = 0
                llm_failed = 0
                for pid in protein_ids:
                    raw_entry = batch_raw_entries[pid]
                    result = llm_results.get(pid, {})
                    prompt_text = prompts_dict.get(pid, "")
                    response = result.get("answer", "")
                    ok = bool(result.get("success")) and response and response != "LLM generation failed"

                    if ok:
                        try:
                            llm_answer, structured_data = parse_single_round_response(response)
                        except Exception:
                            llm_answer = response
                            structured_data = get_default_structured_prediction()
                            ok = False
                    else:
                        llm_answer = "LLM generation failed"
                        structured_data = get_default_structured_prediction()

                    if ok:
                        llm_completed += 1
                    else:
                        llm_failed += 1
                        failed_ids_all.append(pid)

                    tool_data = tool_data_dict.get(pid) or prompt_generator._build_tool_data(
                        pid,
                        interproscan_info,
                        protein_go_dict,
                        tmhmm_results,
                        blast_info=blast_info,
                        foldseek_info=foldseek_info,
                    )

                    formatted = OutputFormatter.format_coke_entry(
                        raw_entry=raw_entry,
                        llm_answer=llm_answer,
                        structured_data=structured_data,
                        tool_data=tool_data,
                        prompts={
                            "mode": "single_round",
                            "single_round_prompt": prompt_text,
                            "single_round_response": response,
                        },
                        skip_tool_result=False,
                    )
                    output_writer.write_record(pid, formatted)

                    _append_llm_call(
                        {
                            "sequence_id": pid,
                            "mode": "single_round",
                            "prompt": prompt_text,
                            "response": response,
                        }
                    )

                step_times["LLM单轮推理"] = step_times.get("LLM单轮推理", 0) + (time.time() - t_llm)

            else:
                # 双轮模式
                print(f"[{_now_ts()}] 🤖 LLM 第一轮（Summary）")
                t_llm1 = time.time()
                prompts_dict = prompt_generator.generate_batch_parallel(
                    protein_ids=protein_ids,
                    interproscan_info=interproscan_info,
                    protein_go_dict=protein_go_dict,
                    tmhmm_results=tmhmm_results,
                    shutdown_check=None,
                    blast_info=blast_info,
                    foldseek_info=foldseek_info,
                )
                llm_round1 = llm_caller.batch_call(prompts_dict, checkpoint_manager=None, shutdown_check=None)
                step_times["LLM第一轮"] = step_times.get("LLM第一轮", 0) + (time.time() - t_llm1)

                # 第二轮 messages
                print(f"[{_now_ts()}] 🤖 LLM 第二轮（Structured）")
                t_llm2 = time.time()
                messages_dict: Dict[str, List[Dict]] = {}
                for pid in protein_ids:
                    r1 = llm_round1.get(pid, {})
                    prompt = r1.get("prompt", "") or prompts_dict.get(pid, "")
                    answer = r1.get("answer", "") or "LLM generation failed"
                    messages_dict[pid] = prompt_generator.generate_structured_messages(pid, prompt, answer)

                llm_round2 = llm_caller.batch_call_with_messages(messages_dict, checkpoint_manager=None, shutdown_check=None)

                llm_completed = 0
                llm_failed = 0
                for pid in protein_ids:
                    raw_entry = batch_raw_entries[pid]
                    r1 = llm_round1.get(pid, {})
                    prompt_round1 = prompts_dict.get(pid, "")
                    llm_answer = r1.get("answer", "") or "LLM generation failed"
                    r2 = llm_round2.get(pid, {})
                    response2 = r2.get("answer", "")
                    round2_messages = messages_dict.get(pid, [])
                    ok2 = bool(r2.get("success")) and response2 and response2 != "LLM generation failed"
                    if ok2:
                        try:
                            structured_data = parse_structured_prediction_with_evidence(response2)
                        except Exception:
                            structured_data = get_default_structured_prediction()
                            ok2 = False
                    else:
                        structured_data = get_default_structured_prediction()

                    # 以第二轮成功与否统计
                    if ok2:
                        llm_completed += 1
                    else:
                        llm_failed += 1
                        failed_ids_all.append(pid)

                    tool_data = prompt_generator._build_tool_data(
                        pid,
                        interproscan_info,
                        protein_go_dict,
                        tmhmm_results,
                        blast_info=blast_info,
                        foldseek_info=foldseek_info,
                    )

                    formatted = OutputFormatter.format_coke_entry(
                        raw_entry=raw_entry,
                        llm_answer=llm_answer,
                        structured_data=structured_data,
                        tool_data=tool_data,
                        prompts={
                            "mode": "two_round",
                            "round1_prompt": prompt_round1,
                            "round1_response": llm_answer,
                            "round2_messages": round2_messages,
                            "round2_response": response2,
                        },
                        skip_tool_result=False,
                    )
                    output_writer.write_record(pid, formatted)

                    _append_llm_call(
                        {
                            "sequence_id": pid,
                            "mode": "two_round",
                            "round1_prompt": prompt_round1,
                            "round1_response": llm_answer,
                            "round2_messages": round2_messages,
                            "round2_response": response2,
                        }
                    )

                step_times["LLM第二轮与输出"] = step_times.get("LLM第二轮与输出", 0) + (time.time() - t_llm2)

            # 写索引 + 保存检查点
            if config.create_index:
                output_writer.write_index(str(index_file))

            # 更新 batch stats
            batch_stats["completed_batches"] += 1
            batch_stats["llm_completed"] += llm_completed
            batch_stats["llm_failed"] += llm_failed

            shard_state = output_writer.get_tracker_state()
            _save_checkpoint(
                checkpoint_file,
                {
                    "processed_records": shard_state.get("total_records", 0),
                    "batch_size": config.batch_size,
                    "total_batches": batch_stats["total_batches"],
                    "completed_batches": batch_stats["completed_batches"],
                    "shard_tracker": shard_state,
                    "failed_protein_ids": failed_ids_all,
                    "last_update": datetime.now().isoformat(),
                },
            )

            print(f"[{_now_ts()}] ✅ 批次完成：累计写入 {output_writer.total_records} 条 | 当前分片 {output_writer.current_shard + 1}")

        # 收尾：关闭 writer + 写 metadata
        output_writer.close()

        total_time = time.time() - total_start
        end_ts = _now_ts()

        step_stats["PDB下载"] = batch_stats["pdb_stats"]
        step_stats["输出"] = {
            "total": output_writer.total_records,
            "llm_completed": batch_stats["llm_completed"],
            "llm_failed": batch_stats["llm_failed"],
        }

        MetadataGenerator.generate(
            metadata_file=str(metadata_file),
            input_file=str(dataset_dir),
            output_dir=str(output_dir),
            shards_dir=str(shards_dir),
            index_file=str(index_file) if config.create_index else None,
            shard_tracker=output_writer.get_tracker_state(),
            total_proteins=output_writer.total_records,
            batch_stats=batch_stats,
            step_times=step_times,
            start_timestamp=start_ts,
            end_timestamp=end_ts,
            total_time=total_time,
            config={
                "dataset": dataset_name,
                "use_foldseek": config.use_foldseek,
                "llm_concurrency": config.llm_concurrency,
                "single_round_llm": config.single_round_llm,
                "blast_database": config.blast_database,
                "foldseek_database": config.foldseek_database,
                "llm_calls_file": str(llm_calls_file),
            },
        )

        print_final_summary(
            total_time=total_time,
            step_times=step_times,
            step_stats=step_stats,
            total_proteins=output_writer.total_records,
            output_path=str(output_dir),
            debug_dir=None,
            start_time=start_ts,
            end_time=end_ts,
            debug_mode=config.debug_mode,
        )

    finally:
        # 保留 checkpoint；清理 temp（避免占空间）
        try:
            import shutil
            if temp_root.exists():
                shutil.rmtree(temp_root)
        except Exception:
            pass


# -----------------------------------------------------------------------------
# CLI
# -----------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="SeqStudio FASTA+PDB batch annotation (use: python -m seq_annotation; parallel to: python -m seqstudio_pipeline)."
    )

    p.add_argument(
        "--dataset_root",
        type=str,
        default=str(REPO_ROOT / "data" / "datasets"),
        help="扁平布局根目录：其下每个子目录名为 --datasets 中的一项，目录内按 stem 配对 fasta+pdb",
    )
    p.add_argument(
        "--datasets",
        nargs="*",
        default=[],
        help="扁平布局下要运行的子目录名列表；与 --proteins_root 互斥。未指定 --proteins_root 时必填至少一项",
    )
    p.add_argument(
        "--proteins_root",
        type=str,
        default=None,
        help="每蛋白一子目录时的父目录（推荐）；指定后只跑该树，输出目录名为 <父目录名>_annotated",
    )
    p.add_argument(
        "--output_base_dir",
        type=str,
        default=str(REPO_ROOT / "output" / "seq_annotation"),
        help="输出基目录（其下创建 <dataset>_annotated/）",
    )
    p.add_argument("--temp_root", type=str, default=None, help="临时目录根路径（默认输出目录内 temp/）")
    p.add_argument("--dry_run", action="store_true", help="只扫描输入，不运行工具与 LLM")
    p.add_argument(
        "--max_records",
        type=int,
        default=None,
        help="最多处理多少条序列（排序后截断；用于试跑）",
    )
    p.add_argument(
        "--record_offset",
        type=int,
        default=0,
        help="排序后跳过前 N 条再开始处理（与 --max_records 联用以选取非首条样本）",
    )

    # 复用 PipelineConfig 的常用参数（与既有 pipeline 保持一致）
    p.add_argument("--batch_size", type=int, default=64)
    p.add_argument("--output_chunk_size", type=int, default=2000)
    p.add_argument("--compress_output", action="store_true", default=False)
    p.add_argument("--create_index", action="store_true", default=True)
    p.add_argument("--debug_mode", action="store_true", default=False)

    # 工具参数
    p.add_argument("--blast_database", type=str, default="uniprot_swissprot")
    p.add_argument("--expect_value", type=float, default=0.01)
    p.add_argument("--blast_num_threads", type=int, default=256)
    p.add_argument("--blast_parallel_processes", type=int, default=4)

    p.add_argument("--interproscan_path", type=str, default="interproscan/interproscan-5.75-106.0/interproscan.sh")

    p.add_argument("--use_foldseek", action="store_true", default=True)
    p.add_argument("--foldseek_database", type=str, default="foldseek_db/sp")
    p.add_argument("--foldseek_num_threads", type=int, default=64)

    p.add_argument("--tmhmm_path", type=str, default="tmhmm")
    p.add_argument("--tmhmm_parallel_processes", type=int, default=16)
    p.add_argument("--go_topk", type=int, default=1)

    # 数据文件（用于 prompt：Pfam 描述、GO 定义）
    p.add_argument("--pfam_descriptions_path", type=str, default=str(REPO_ROOT / "data" / "raw_data" / "all_pfam_descriptions.json"))
    p.add_argument("--go_info_path", type=str, default=str(REPO_ROOT / "data" / "raw_data" / "go.json"))
    p.add_argument("--interpro_data_path", type=str, default=str(REPO_ROOT / "data" / "raw_data" / "interpro_data.json"))

    # LLM 参数
    p.add_argument("--llm_concurrency", type=int, default=50)
    p.add_argument("--single_round_llm", action="store_true", default=False)
    p.add_argument("--use_internal_api", action="store_true", default=False)
    p.add_argument("--internal_api_url", type=str, default=None)
    p.add_argument("--internal_api_key", type=str, default=None)
    p.add_argument("--internal_model_name", type=str, default=None)

    p.add_argument("--external_api_url", type=str, default=None)
    p.add_argument("--external_api_key", type=str, default=None)
    p.add_argument("--external_model_name", type=str, default=None)

    return p


def main():
    args = build_arg_parser().parse_args()

    if not args.proteins_root and not args.datasets:
        print(
            f"[{_now_ts()}] 错误：请指定 --proteins_root（推荐，例如父目录为 examples 且其下为各蛋白子目录）"
            f"，或使用扁平布局并传入至少一个 --datasets 子目录名（配合 --dataset_root）。"
        )
        return

    dataset_root = Path(args.dataset_root).resolve()
    output_base_dir = Path(args.output_base_dir).resolve()
    output_base_dir.mkdir(parents=True, exist_ok=True)

    temp_root = Path(args.temp_root).resolve() if args.temp_root else None

    # 构造 config（复用 PipelineConfig 以保持默认值一致）
    config = PipelineConfig(
        blast_database=args.blast_database,
        expect_value=args.expect_value,
        blast_num_threads=args.blast_num_threads,
        blast_parallel_processes=args.blast_parallel_processes,
        interproscan_path=args.interproscan_path,
        go_topk=args.go_topk,
        use_foldseek=args.use_foldseek,
        foldseek_database=args.foldseek_database,
        foldseek_num_threads=args.foldseek_num_threads,
        tmhmm_path=args.tmhmm_path,
        tmhmm_parallel_processes=args.tmhmm_parallel_processes,
        pfam_descriptions_path=args.pfam_descriptions_path,
        go_info_path=args.go_info_path,
        interpro_data_path=args.interpro_data_path,
        llm_concurrency=args.llm_concurrency,
        use_internal_api=args.use_internal_api,
        internal_api_url=args.internal_api_url,
        internal_api_key=args.internal_api_key,
        internal_model_name=args.internal_model_name,
        external_api_url=args.external_api_url,
        external_api_key=args.external_api_key,
        external_model_name=args.external_model_name,
        single_round_llm=args.single_round_llm,
        batch_size=args.batch_size,
        output_chunk_size=args.output_chunk_size,
        compress_output=args.compress_output,
        create_index=args.create_index,
        debug_mode=args.debug_mode,
        ablation_experiment=None,
    )

    # 若指定了 proteins_root：按子目录结构跑一档数据集（dataset_name 取目录名，便于匿名数据集输出到独立目录）
    if args.proteins_root:
        proteins_root = Path(args.proteins_root).resolve()
        if not proteins_root.exists():
            print(f"[{_now_ts()}] ❌ proteins 根目录不存在: {proteins_root}")
            return
        preloaded = _load_records_from_protein_folders(proteins_root)
        if not preloaded:
            print(f"[{_now_ts()}] ❌ 未在 {proteins_root} 下找到任何可用的蛋白子目录（每目录需至少 .fasta 或 .pdb）")
            return
        dataset_name = proteins_root.name  # e.g. "proteins" or "proteins_anonymous"
        annotate_dataset(
            dataset_name=dataset_name,
            dataset_dir=proteins_root,
            output_base_dir=output_base_dir,
            config=config,
            temp_root=temp_root,
            dry_run=args.dry_run,
            records=preloaded,
            max_records=args.max_records,
            record_offset=args.record_offset,
        )
        return

    # 逐数据集运行（扁平结构：dataset_root 下各子目录）
    for name in args.datasets:
        ds_dir = dataset_root / name
        if not ds_dir.exists():
            print(f"[{_now_ts()}] ❌ 数据集目录不存在: {ds_dir}")
            continue
        annotate_dataset(
            dataset_name=name,
            dataset_dir=ds_dir,
            output_base_dir=output_base_dir,
            config=config,
            temp_root=temp_root,
            dry_run=args.dry_run,
            max_records=args.max_records,
            record_offset=args.record_offset,
        )


if __name__ == "__main__":
    main()

