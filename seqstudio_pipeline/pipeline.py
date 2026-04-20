"""
UniProt 蛋白质注释 Pipeline 主类

整合所有模块，提供完整的蛋白质注释流程
"""

import copy
import os
import sys
import json
import signal
import time
import gc
import concurrent.futures
from datetime import datetime
from threading import Lock, Semaphore
from typing import Dict, Optional, List

# 添加项目根目录到路径
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(root_path)

from utils.progress_monitor import format_duration, ProgressMonitor
from utils.checkpoint import (
    CheckpointManager, 
    FailedTaskRetryManager
)
from utils.parse_structured_prediction import parse_structured_prediction_with_evidence, parse_single_round_response

from .config import PipelineConfig
from .parsers import UniProtParser, create_temp_fasta
from .tools import BLASTRunner, FoldseekRunner, TMHMMRunner
from .pdb_downloader import PDBDownloader
from .go_handler import GOAnnotationExtractor, GOIntegrator
from .llm_handler import PromptGenerator, LLMCaller, get_default_structured_prediction
from .output_handler import (
    ShardedOutputWriter, MetadataGenerator, OutputFormatter, 
    print_final_summary
)


class UniProtPipeline:
    """UniProt 蛋白质注释 Pipeline 主类"""
    
    def __init__(self, config: PipelineConfig):
        """
        初始化 Pipeline
        
        Args:
            config: Pipeline 配置
        """
        self.config = config
        
        # 初始化各模块
        self.parser = UniProtParser()
        self.go_extractor = GOAnnotationExtractor(
            max_go_per_protein=config.max_go_per_protein,
            min_reliability_level=config.min_go_reliability_level,
            go_source_filter=config.go_source_filter
        )
        self.go_integrator = GOIntegrator(
            go_topk=config.go_topk,
            use_foldseek=config.use_foldseek,
            foldseek_database=config.foldseek_database
        )
        # 根据消融实验配置选择 prompt 生成器
        if config.ablation_experiment:
            # 使用消融实验专用的 prompt 生成器
            from ablation.ablation_prompt_generator import create_ablation_prompt_generator
            self.prompt_generator = create_ablation_prompt_generator(
                config.ablation_experiment,
                use_single_round=config.single_round_llm,
                pfam_descriptions_path=config.pfam_descriptions_path,
                go_info_path=config.go_info_path,
                debug_mode=config.debug_mode,
                debug_dir=None,  # 稍后在 _setup_debug_dirs 中设置
                n_process_prompt=config.n_process_prompt
            )
            self.use_ablation_prompt = True
        else:
            # 使用默认的 prompt 生成器
            self.prompt_generator = PromptGenerator(
                pfam_descriptions_path=config.pfam_descriptions_path,
                go_info_path=config.go_info_path,
                debug_mode=config.debug_mode,
                n_process_prompt=config.n_process_prompt
            )
            self.use_ablation_prompt = False
        self.llm_caller = LLMCaller(
            use_internal_api=config.use_internal_api,
            internal_api_url=config.internal_api_url,
            internal_api_key=config.internal_api_key,
            internal_model_name=config.internal_model_name,
            external_api_url=config.external_api_url,
            external_api_key=config.external_api_key,
            external_model_name=config.external_model_name,
            concurrency=config.llm_concurrency,
            debug_mode=config.debug_mode
        )
        
        # 运行时组件（在 run() 中初始化）
        self.checkpoint_manager = None
        self.retry_manager = None
        
        # 工具数据缓存（用于消融实验）
        self.tool_results_cache = None
        if config.tool_results_cache and config.skip_tool_run:
            self._load_tool_results_cache(config.tool_results_cache)
        
        # 调试目录
        self.debug_dir = None
        self.debug_tool_results_dir = None
        self.debug_prompts_dir = None
        self.debug_llm_responses_dir = None
        
        # LLM 对话 JSONL（save_llm_calls 时在 run() 中设置路径）
        self._llm_calls_path = None
        self._llm_calls_lock = Lock()
        
        # 中断信号
        self._shutdown_requested = False
    
    def _load_tool_results_cache(self, cache_file: str):
        """加载工具结果缓存"""
        import gzip
        print(f"\n📖 加载工具结果缓存: {cache_file}")
        
        if not os.path.exists(cache_file):
            raise FileNotFoundError(f"工具结果缓存文件不存在: {cache_file}")
        
        self.tool_results_cache = {}
        count = 0
        
        with gzip.open(cache_file, 'rt', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                
                try:
                    entry = json.loads(line)
                    protein_id = entry.get('protein_id')
                    if protein_id:
                        self.tool_results_cache[protein_id] = entry
                        count += 1
                except Exception as e:
                    print(f"   ⚠️  解析缓存条目失败: {e}")
                    continue
        
        print(f"   ✅ 加载 {count} 个蛋白质的工具数据")
    
    def _setup_signal_handlers(self):
        """设置信号处理器，支持优雅退出"""
        def signal_handler(signum, frame):
            if not self._shutdown_requested:
                self._shutdown_requested = True
                print("\n\n⚠️  收到中断信号，正在优雅退出...")
                print("   （再次按 Ctrl+C 强制退出）")
                if self.checkpoint_manager:
                    print("   正在保存检查点...")
                    self.checkpoint_manager.save(force=True)
                    self.checkpoint_manager.save_failed_tasks_report()
                    print("   ✓ 检查点已保存，下次运行将从断点继续")
            else:
                print("\n强制退出...")
                sys.exit(1)
        
        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)
    
    def _setup_debug_dirs(self, output_dir: str):
        """设置调试目录"""
        if not self.config.debug_mode:
            return
        
        self.debug_dir = os.path.join(output_dir, "debug")
        self.debug_tool_results_dir = os.path.join(self.debug_dir, "tool_results")
        self.debug_prompts_dir = os.path.join(self.debug_dir, "prompts")
        self.debug_llm_responses_dir = os.path.join(self.debug_dir, "llm_responses")
        
        os.makedirs(self.debug_tool_results_dir, exist_ok=True)
        os.makedirs(os.path.join(self.debug_tool_results_dir, "blast"), exist_ok=True)
        os.makedirs(os.path.join(self.debug_tool_results_dir, "interproscan"), exist_ok=True)
        os.makedirs(os.path.join(self.debug_tool_results_dir, "foldseek"), exist_ok=True)
        os.makedirs(os.path.join(self.debug_tool_results_dir, "tmhmm"), exist_ok=True)
        os.makedirs(os.path.join(self.debug_prompts_dir, "step3_prompts"), exist_ok=True)
        os.makedirs(os.path.join(self.debug_prompts_dir, "step5_prompts"), exist_ok=True)
        os.makedirs(os.path.join(self.debug_llm_responses_dir, "step4_answers"), exist_ok=True)
        os.makedirs(os.path.join(self.debug_llm_responses_dir, "step5_responses"), exist_ok=True)
        
        print(f"\n📁 调试目录已创建: {self.debug_dir}")
        
        # 更新各模块的调试目录
        self.prompt_generator.debug_dir = self.debug_prompts_dir
        self.llm_caller.debug_dir = self.debug_llm_responses_dir
    
    def _append_llm_call(self, record: dict) -> None:
        """追加一行 JSON 到 {output_base}_llm_calls.jsonl（线程安全）。"""
        if not getattr(self.config, "save_llm_calls", True) or not self._llm_calls_path:
            return
        with self._llm_calls_lock:
            with open(self._llm_calls_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
    
    def _print_startup_info(self, input_json_gz: str, output_jsonl: str, temp_dir: str):
        """打印启动信息"""
        start_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        config = self.config
        
        print("\n" + "═" * 80)
        print("🧬 UniProt 蛋白质注释 Pipeline (批处理模式)")
        print("═" * 80)
        print(f"📅 启动时间: {start_timestamp}")
        print(f"📥 输入文件: {input_json_gz}")
        print(f"📤 输出文件: {output_jsonl}")
        print(f"📁 临时目录: {temp_dir}")
        print(f"🔧 配置:")
        print(f"   - 批处理大小: {config.batch_size} 序列/批")
        print(f"   - BLAST 线程数: {config.blast_num_threads} (每进程)")
        print(f"   - BLAST 并行进程数: {config.blast_parallel_processes}")
        print(f"   - Foldseek: {'启用' if config.use_foldseek else '禁用'}")
        if config.use_foldseek:
            print(f"   - Foldseek 线程数: {config.foldseek_num_threads}")
            print(f"   - PDB 下载线程数: {config.pdb_download_processes}")
        print(f"   - LLM 并发数: {config.llm_concurrency}")
        print(f"   - LLM 推理模式: {'单轮（加速）' if config.single_round_llm else '双轮（高质量）'}")
        print(f"   - 使用内网 API: {'是' if config.use_internal_api else '否'}")
        print(f"🛡️  稳定性配置:")
        print(f"   - 断点续传: {'启用' if config.enable_checkpoint else '禁用'}")
        print(f"   - 失败重试: {'启用' if config.enable_retry else '禁用'} (最多 {config.max_retry_rounds} 轮)")
        print(f"📦 输出配置:")
        print(f"   - 分片大小: {config.output_chunk_size} 条/文件")
        print(f"   - 压缩输出: {'启用 (gzip)' if config.compress_output else '禁用'}")
        print(f"   - 生成索引: {'是' if config.create_index else '否'}")
        if config.debug_mode:
            print(f"🐛 调试模式: 已启用")
        if not self.parser.has_ijson:
            print(f"⚠️  流式解析: 未安装 ijson（建议安装: pip install ijson）")
        else:
            print(f"✅ 流式解析: 已启用")
        print("═" * 80)
        
        return start_timestamp
    
    def run(self, input_json_gz: str, output_jsonl: str, temp_dir: str = "temp_uniprot"):
        """
        运行完整的 UniProt 注释流程
        
        Args:
            input_json_gz: 输入的 UniProt JSON.gz 文件
            output_jsonl: 输出的 JSONL 文件
            temp_dir: 临时目录
        """
        config = self.config
        
        # 设置信号处理
        self._setup_signal_handlers()
        
        # 打印启动信息
        start_timestamp = self._print_startup_info(input_json_gz, output_jsonl, temp_dir)
        
        # 创建临时目录
        os.makedirs(temp_dir, exist_ok=True)
        
        # 设置输出目录
        output_dir = os.path.dirname(output_jsonl) or '.'
        output_base = os.path.splitext(os.path.basename(output_jsonl))[0]
        
        # 设置调试目录
        self._setup_debug_dirs(output_dir)
        
        # 初始化检查点管理器
        checkpoint_dir = config.checkpoint_dir or os.path.join(output_dir, "checkpoint")
        if config.enable_checkpoint:
            self.checkpoint_manager = CheckpointManager(
                checkpoint_dir=checkpoint_dir,
                input_file=input_json_gz,
                auto_save_interval=60
            )
            if self.checkpoint_manager.load():
                print(f"📂 将从检查点继续运行")
        
        # 初始化失败重试管理器
        if config.enable_retry:
            self.retry_manager = FailedTaskRetryManager(
                max_retry_rounds=config.max_retry_rounds,
                retry_delay=15.0
            )
        
        # 记录开始时间
        total_start_time = time.time()
        step_times = {}
        step_stats = {}
        
        # 分片输出目录
        shards_dir = os.path.join(output_dir, f"{output_base}_shards")
        os.makedirs(shards_dir, exist_ok=True)
        
        # 索引文件路径
        index_file = os.path.join(output_dir, f"{output_base}_index.jsonl")
        
        # 元数据文件路径
        metadata_file = os.path.join(output_dir, f"{output_base}_metadata.json")
        
        # Naive LLM 简化流程：跳过所有工具运行，直接读取序列、生成 prompt、调用 LLM
        if config.ablation_experiment == "naive_llm":
            return self._run_naive_llm_simplified(
                input_json_gz=input_json_gz,
                output_jsonl=output_jsonl,
                output_dir=output_dir,
                shards_dir=shards_dir,
                index_file=index_file,
                metadata_file=metadata_file,
                output_base=output_base,
                start_timestamp=start_timestamp,
                total_start_time=total_start_time
            )
        
        # 加载批次检查点
        completed_batches = set()
        saved_shard_tracker = None
        skip_records = 0  # 要跳过的记录数
        saved_batch_size = None  # 保存的批大小
        batch_checkpoint_file = os.path.join(checkpoint_dir, "batch_checkpoint.json")
        if os.path.exists(batch_checkpoint_file):
            try:
                with open(batch_checkpoint_file, 'r') as f:
                    batch_checkpoint = json.load(f)
                    completed_batches = set(batch_checkpoint.get('completed_batches', []))
                    saved_shard_tracker = batch_checkpoint.get('shard_tracker')
                    saved_batch_size = batch_checkpoint.get('batch_size')
                    
                    # 获取已处理的记录数
                    if saved_shard_tracker:
                        skip_records = saved_shard_tracker.get('total_records', 0)
                    
                    print(f"   📂 检查点信息:")
                    print(f"      - 已处理记录数: {skip_records}")
                    print(f"      - 保存的批大小: {saved_batch_size}")
                    print(f"      - 当前批大小: {config.batch_size}")
                    
                    # 检查批大小是否变化
                    if saved_batch_size and saved_batch_size != config.batch_size:
                        print(f"   ⚠️  批大小已变化: {saved_batch_size} → {config.batch_size}")
                        print(f"      将基于已处理记录数 ({skip_records}) 继续运行")
                        # 清空旧的批次完成记录，因为批大小变了，批次号不再有意义
                        completed_batches = set()
                    
            except Exception as e:
                print(f"   ⚠️  加载批次检查点失败: {str(e)}")
        
        # LLM 对话 JSONL（与 orphan SeqStudio 脚本字段一致）
        if getattr(config, "save_llm_calls", True):
            self._llm_calls_path = os.path.join(output_dir, f"{output_base}_llm_calls.jsonl")
            if skip_records > 0 and os.path.isfile(self._llm_calls_path):
                print(f"   📝 LLM 对话日志（续跑追加）: {self._llm_calls_path}")
            else:
                with open(self._llm_calls_path, "w", encoding="utf-8"):
                    pass
                print(f"   📝 LLM 对话日志: {self._llm_calls_path}")
        else:
            self._llm_calls_path = None
        
        # 初始化输出写入器
        output_writer = ShardedOutputWriter(
            shards_dir=shards_dir,
            output_base=output_base,
            chunk_size=config.output_chunk_size,
            compress=config.compress_output,
            create_index=config.create_index,
            debug_mode=config.debug_mode
        )
        
        if saved_shard_tracker:
            output_writer.restore_tracker_state(saved_shard_tracker)
            print(f"   📂 恢复分片状态: 分片 {output_writer.current_shard}, 已写入 {output_writer.total_records} 条")
            
            # 截断索引文件到检查点位置
            if config.create_index and os.path.exists(index_file):
                try:
                    with open(index_file, 'r', encoding='utf-8') as f:
                        lines = f.readlines()
                    expected_lines = output_writer.total_records
                    if len(lines) > expected_lines:
                        print(f"   🔧 截断索引文件: {len(lines)} → {expected_lines} 条记录")
                        with open(index_file, 'w', encoding='utf-8') as f:
                            f.writelines(lines[:expected_lines])
                except Exception as e:
                    print(f"   ⚠️  截断索引文件失败: {str(e)}")
        
        try:
            # 批处理统计
            batch_stats = {
                'total_batches': 0,
                'completed_batches': 0,  # 本次运行完成的批次数
                'pdb_stats': {'downloaded': 0, 'skipped': 0, 'failed': 0},
                'llm_completed': 0,
                'llm_failed': 0
            }
            
            total_proteins = skip_records  # 从已处理的记录数开始计数
            total_pfam_count = 0
            total_go_count = 0
            all_failed_protein_ids = []  # 收集所有失败的序列 ID
            
            # 创建批次迭代器（跳过已处理的记录）
            if skip_records > 0:
                print(f"\n📂 从记录 {skip_records} 继续处理...")
            batch_iterator = self.parser.create_batch_iterator(
                input_json_gz, config.batch_size, skip_records=skip_records
            )
            
            for batch_idx, batch_sequences, batch_raw_entries in batch_iterator:
                batch_size_actual = len(batch_sequences)
                total_proteins += batch_size_actual
                batch_stats['total_batches'] = batch_idx + 1
                
                # 注意：由于我们使用 skip_records 跳过了已处理的记录，
                # 这里的 batch_idx 是从跳过后开始计数的相对批次号
                # 不再需要检查 completed_batches
                
                # 检查是否请求中断
                if self._shutdown_requested:
                    print(f"\n⚠️  收到中断信号，已完成 {len(completed_batches)} 批次")
                    break
                
                print("\n" + "═" * 80)
                print(f"🔄 处理批次 {batch_idx + 1}")
                print(f"   ⏰ 开始时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
                print(f"   当前批次序列数: {batch_size_actual} 个")
                print(f"   累计序列数: {total_proteins}")
                print("═" * 80)
                
                # 处理批次
                batch_result = self._process_batch(
                    batch_idx=batch_idx,
                    batch_sequences=batch_sequences,
                    batch_raw_entries=batch_raw_entries,
                    temp_dir=temp_dir,
                    output_writer=output_writer,
                    index_file=index_file,
                    step_times=step_times,
                    step_stats=step_stats
                )
                
                # 更新统计
                if batch_result:
                    batch_stats['pdb_stats']['downloaded'] += batch_result.get('pdb_downloaded', 0)
                    batch_stats['pdb_stats']['skipped'] += batch_result.get('pdb_skipped', 0)
                    batch_stats['pdb_stats']['failed'] += batch_result.get('pdb_failed', 0)
                    batch_stats['llm_completed'] += batch_result.get('llm_completed', 0)
                    batch_stats['llm_failed'] += batch_result.get('llm_failed', 0)
                    total_pfam_count += batch_result.get('pfam_count', 0)
                    total_go_count += batch_result.get('go_count', 0)
                    # 收集失败的序列 ID
                    failed_ids = batch_result.get('failed_protein_ids', [])
                    if failed_ids:
                        all_failed_protein_ids.extend(failed_ids)
                        print(f"   ⚠️  本批次失败序列: {len(failed_ids)} 个")
                
                # 更新批次统计
                batch_stats['completed_batches'] += 1
                
                # 保存批次检查点（基于已处理记录数，而非批次号）
                try:
                    os.makedirs(checkpoint_dir, exist_ok=True)
                    shard_tracker_state = output_writer.get_tracker_state()
                    with open(batch_checkpoint_file, 'w') as f:
                        json.dump({
                            'processed_records': shard_tracker_state.get('total_records', 0),
                            'total_batches': batch_stats['total_batches'],
                            'batch_size': config.batch_size,
                            'shard_tracker': shard_tracker_state,
                            'failed_protein_ids': all_failed_protein_ids,
                            'last_update': datetime.now().isoformat(),
                            # 保留 completed_batches 兼容旧版本（但不再用于恢复）
                            'completed_batches': [],
                        }, f, indent=2)
                except Exception as e:
                    print(f"   ⚠️  保存批次检查点失败: {str(e)}")
                
                # 写入索引
                output_writer.write_index(index_file)
                
                print(f"\n   ✅ 批次 {batch_idx + 1} 完成")
                print(f"   📊 累计处理: {batch_stats['completed_batches']} 批次, {total_proteins} 个序列")
                print(f"   📄 分片状态: 当前分片 {output_writer.current_shard + 1}, 已写入 {output_writer.total_records} 条")
                
                # 释放内存
                del batch_sequences, batch_raw_entries
                gc.collect()
            
            # 保存失败序列报告
            if all_failed_protein_ids and not self._shutdown_requested:
                failed_report_file = os.path.join(checkpoint_dir, "failed_proteins.json")
                try:
                    with open(failed_report_file, 'w') as f:
                        json.dump({
                            'total_failed': len(all_failed_protein_ids),
                            'failed_protein_ids': all_failed_protein_ids,
                            'generated_at': datetime.now().isoformat()
                        }, f, indent=2)
                    print(f"\n📄 失败序列报告已保存: {failed_report_file}")
                    print(f"   失败序列数: {len(all_failed_protein_ids)}")
                except Exception as e:
                    print(f"   ⚠️  保存失败序列报告失败: {str(e)}")
            
            # 关闭输出写入器
            output_writer.close()
            
            # 计算总耗时
            total_time = time.time() - total_start_time
            end_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            
            # 更新统计
            step_stats['注释提取'] = {'pfam': total_pfam_count, 'go': total_go_count}
            step_stats['PDB下载'] = batch_stats['pdb_stats']
            step_stats['输出'] = {
                'total': total_proteins,
                'llm_completed': batch_stats['llm_completed'],
                'llm_failed': batch_stats['llm_failed']
            }
            
            # 生成元数据文件
            if not self._shutdown_requested:
                MetadataGenerator.generate(
                    metadata_file=metadata_file,
                    input_file=input_json_gz,
                    output_dir=output_dir,
                    shards_dir=shards_dir,
                    index_file=index_file if config.create_index else None,
                    shard_tracker=output_writer.get_tracker_state(),
                    total_proteins=total_proteins,
                    batch_stats=batch_stats,
                    step_times=step_times,
                    start_timestamp=start_timestamp,
                    end_timestamp=end_timestamp,
                    total_time=total_time,
                    config={
                        'use_foldseek': config.use_foldseek,
                        'use_internal_api': config.use_internal_api,
                        'llm_concurrency': config.llm_concurrency,
                        'blast_num_threads': config.blast_num_threads,
                        'foldseek_num_threads': config.foldseek_num_threads if config.use_foldseek else None,
                        'save_llm_calls': getattr(config, 'save_llm_calls', True),
                        'llm_calls_file': self._llm_calls_path,
                        'single_round_llm': config.single_round_llm,
                    }
                )
            
            # 打印最终统计
            print_final_summary(
                total_time, step_times, step_stats,
                total_proteins, output_jsonl, self.debug_dir,
                start_timestamp, end_timestamp,
                debug_mode=config.debug_mode
            )
            
            # 打印输出文件信息
            print(f"\n📁 输出文件:")
            print(f"   分片目录: {shards_dir}")
            print(f"   分片数量: {output_writer.current_shard + 1}")
            if config.create_index:
                print(f"   索引文件: {index_file}")
            print(f"   元数据文件: {metadata_file}")
            if getattr(config, 'save_llm_calls', True) and self._llm_calls_path:
                print(f"   LLM 对话日志: {self._llm_calls_path}")
            
            # 清理检查点（只在完成全部处理后清理）
            if not self._shutdown_requested:
                try:
                    if os.path.exists(batch_checkpoint_file):
                        os.remove(batch_checkpoint_file)
                        print(f"\n🗑️  已清理批次检查点文件")
                except Exception as e:
                    print(f"   ⚠️  清理批次检查点失败: {str(e)}")
                    
        except Exception as e:
            print(f"\n❌ Pipeline 运行失败: {str(e)}")
            import traceback
            traceback.print_exc()
            
            if self.checkpoint_manager:
                print("\n💾 保存检查点用于恢复...")
                self.checkpoint_manager.save(force=True)
                self.checkpoint_manager.save_failed_tasks_report()
                print(f"   检查点已保存: {checkpoint_dir}")
            raise
            
        finally:
            if self.checkpoint_manager and not self._shutdown_requested:
                self.checkpoint_manager.cleanup()
            
            # 清理临时文件
            if not self._shutdown_requested:
                print(f"\n🗑️  清理临时目录: {temp_dir}")
                if os.path.exists(temp_dir):
                    import shutil
                    shutil.rmtree(temp_dir)
            else:
                print(f"\n⚠️  保留临时目录（中断退出）: {temp_dir}")
    
    def _process_batch(self, batch_idx: int, batch_sequences: Dict[str, str],
                      batch_raw_entries: Dict[str, dict], temp_dir: str,
                      output_writer: ShardedOutputWriter, index_file: str,
                      step_times: Dict, step_stats: Dict) -> Dict:
        """处理单个批次"""
        config = self.config
        batch_start_time = time.time()  # 记录批次开始时间
        
        batch_result = {
            'pdb_downloaded': 0,
            'pdb_skipped': 0,
            'pdb_failed': 0,
            'llm_completed': 0,
            'llm_failed': 0,
            'pfam_count': 0,
            'go_count': 0,
            'failed_protein_ids': []
        }
        
        batch_temp_dir = os.path.join(temp_dir, f"batch_{batch_idx}")
        os.makedirs(batch_temp_dir, exist_ok=True)
        
        try:
            # 步骤 1: 提取 UniProt 注释（包含完整的 InterProScan 相关数据库信息）
            print(f"\n   🧬 步骤 1: 提取 UniProt 注释 (含 InterProScan 预计算信息)")
            step_start = time.time()
            # 使用新方法提取完整的 InterProScan 相关信息
            batch_pfam_info, batch_go_info, batch_interproscan_info = self.go_extractor.extract_all_from_uniprot(batch_raw_entries)
            extract_time = time.time() - step_start
            step_times['提取UniProt注释'] = step_times.get('提取UniProt注释', 0) + extract_time
            batch_pfam_count = sum(1 for v in batch_pfam_info.values() if v['pfam_ids'])
            batch_go_count = sum(1 for v in batch_go_info.values() if v['go_ids'])
            batch_ipr_count = sum(1 for v in batch_interproscan_info.values() if v.get('interproscan_results'))
            batch_result['pfam_count'] = batch_pfam_count
            batch_result['go_count'] = batch_go_count
            print(f"      ✓ 提取完成 ({format_duration(extract_time)}) - Pfam: {batch_pfam_count}, GO: {batch_go_count}, InterProScan: {batch_ipr_count}")
            
            # 步骤 2: 创建 FASTA 文件
            print(f"\n   📄 步骤 2: 创建 FASTA 文件")
            step_start = time.time()
            temp_fasta = create_temp_fasta(batch_sequences, batch_temp_dir)
            fasta_time = time.time() - step_start
            step_times['创建FASTA文件'] = step_times.get('创建FASTA文件', 0) + fasta_time
            print(f"      ✓ 完成 ({format_duration(fasta_time)})")
            
            # 步骤 3: 运行工具分析（InterProScan 已从 UniProt JSON 提取，跳过实际运行）
            print(f"\n   🔧 步骤 3: 运行工具分析")
            step3_start = time.time()
            
            # 使用从 UniProt JSON 提取的 InterProScan 信息（已在步骤 1 中获取）
            interproscan_info = batch_interproscan_info
            print(f"      📊 InterProScan: 使用 UniProt 预计算信息 ({len(interproscan_info)} 个蛋白质)")
            
            # 检查是否从工具数据缓存中读取
            if config.skip_tool_run and self.tool_results_cache:
                print(f"      📖 从工具数据缓存中读取工具结果（跳过工具运行）")
                tmhmm_results = {}
                blast_info = {}
                foldseek_info = {}
                pdb_stats = {'downloaded': 0, 'skipped': 0, 'failed': 0}
                
                # 获取消融实验配置（如果启用）
                ablation_config = None
                if config.ablation_experiment:
                    from ablation.ablation_runner import ABLATION_EXPERIMENTS
                    for exp in ABLATION_EXPERIMENTS:
                        if exp.name == config.ablation_experiment:
                            ablation_config = exp
                            break
                
                # 从缓存中提取工具数据（根据消融实验配置过滤）
                for protein_id in batch_sequences.keys():
                    cache_entry = self.tool_results_cache.get(protein_id)
                    if cache_entry:
                        tool_data = cache_entry.get('tool_data', {})
                        sequence = cache_entry.get('sequence', batch_sequences.get(protein_id, ''))
                        
                        # 根据消融实验配置提取工具数据
                        # 提取 TMHMM 结果（如果启用）
                        if (not ablation_config or ablation_config.enable_tmhmm) and \
                           'TMHMM' in tool_data and tool_data['TMHMM'].get('prediction'):
                            tmhmm_results[protein_id] = {'prediction': tool_data['TMHMM']['prediction']}
                        
                        # 提取 BLAST 结果（如果启用，需要包含 sequence 字段）
                        if (not ablation_config or ablation_config.enable_blast) and \
                           'BLAST' in tool_data and tool_data['BLAST'].get('go_terms'):
                            blast_info[protein_id] = {
                                'sequence': sequence,
                                'go_terms': tool_data['BLAST']['go_terms'],
                                'blast_results': []  # 空列表，因为只使用 GO terms
                            }
                        
                        # 提取 Foldseek 结果（如果启用，需要包含必要的字段）
                        if (not ablation_config or ablation_config.enable_foldseek) and \
                           'Foldseek' in tool_data and tool_data['Foldseek'].get('go_terms'):
                            foldseek_info[protein_id] = {
                                'go_terms': tool_data['Foldseek']['go_terms'],
                                'foldseek_results': []  # 空列表，因为只使用 GO terms
                            }
                
                step3_time = time.time() - step3_start
                step_times['工具分析'] = step_times.get('工具分析', 0) + step3_time
                print(f"      ✓ 从缓存加载完成 ({format_duration(step3_time)})")
                print(f"         - TMHMM: {len(tmhmm_results)} 个")
                print(f"         - BLAST: {len(blast_info)} 个")
                print(f"         - Foldseek: {len(foldseek_info)} 个")
            else:
                # 正常运行工具
                # 初始化工具运行器（不再需要 InterProScanRunner）
                blast_runner = BLASTRunner(
                    database=config.blast_database,
                    expect_value=config.expect_value,
                    num_threads=config.blast_num_threads,
                    parallel_processes=config.blast_parallel_processes,
                    min_parallel_sequences=getattr(config, 'blast_min_parallel_sequences', 256),
                    debug_mode=config.debug_mode,
                    debug_dir=self.debug_tool_results_dir
                )
                
                tmhmm_runner = TMHMMRunner(
                    tmhmm_path=config.tmhmm_path,
                    parallel_processes=config.tmhmm_parallel_processes,
                    debug_mode=config.debug_mode,
                    debug_dir=self.debug_tool_results_dir
                )
                
                pdb_downloader = PDBDownloader(
                    pdb_dir=config.pdb_dir,
                    download_timeout=config.pdb_download_timeout,
                    download_processes=config.pdb_download_processes,
                    use_hierarchical=config.use_hierarchical_pdb
                )
                
                foldseek_runner = FoldseekRunner(
                    database=config.foldseek_database,
                    expect_value=config.expect_value,
                    num_threads=config.foldseek_num_threads,
                    debug_mode=config.debug_mode,
                    debug_dir=self.debug_tool_results_dir
                ) if config.use_foldseek else None
                
                # 并行执行工具（移除 InterProScan，因为已使用预计算信息）
                task_submit_times = {}
                
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
                    futures = {}
                    
                    # TMHMM
                    print("      📊 3.1 TMHMM 跨膜螺旋预测")
                    task_submit_times['tmhmm'] = time.time()
                    futures['tmhmm'] = executor.submit(tmhmm_runner.run, batch_sequences, batch_temp_dir)
                    
                    # PDB 下载
                    pdb_stats = {'downloaded': 0, 'skipped': 0, 'failed': 0}
                    if config.use_foldseek and config.auto_download_pdb:
                        print("      📊 3.2 下载 PDB 文件")
                        task_submit_times['pdb'] = time.time()
                        futures['pdb'] = executor.submit(pdb_downloader.download, list(batch_sequences.keys()))
                    
                    # BLAST
                    print("      📊 3.3 BLAST 序列比对")
                    task_submit_times['blast'] = time.time()
                    futures['blast'] = executor.submit(blast_runner.run, temp_fasta, batch_temp_dir)
                    
                    # 收集结果
                    tmhmm_results = {}
                    blast_info = {}
                    foldseek_info = {}
                
                for future in concurrent.futures.as_completed(futures.values()):
                    for task_name, task_future in futures.items():
                        if task_future == future:
                            elapsed = time.time() - task_submit_times[task_name]
                            
                            if task_name == 'tmhmm':
                                tmhmm_results = future.result()
                                step_times['TMHMM预测'] = step_times.get('TMHMM预测', 0) + elapsed
                                print(f"         ✓ TMHMM 完成 ({format_duration(elapsed)})")
                            elif task_name == 'pdb':
                                pdb_stats = future.result()
                                batch_result['pdb_downloaded'] = pdb_stats.get('downloaded', 0)
                                batch_result['pdb_skipped'] = pdb_stats.get('skipped', 0)
                                batch_result['pdb_failed'] = pdb_stats.get('failed', 0)
                                step_times['下载PDB文件'] = step_times.get('下载PDB文件', 0) + elapsed
                                print(f"         ✓ PDB 下载完成 ({format_duration(elapsed)})")
                            elif task_name == 'blast':
                                blast_info = future.result()
                                step_times['BLAST分析'] = step_times.get('BLAST分析', 0) + elapsed
                                print(f"         ✓ BLAST 完成 ({format_duration(elapsed)})")
                            break
            
            # Foldseek（需要 PDB 下载完成）
            if not config.skip_tool_run:
                foldseek_info = {}
                if config.use_foldseek and foldseek_runner:
                    print("      📊 3.5 Foldseek 结构比对")
                    step_start = time.time()
                    # 传入当前批次的蛋白质 ID 列表，只分析当前批次的 PDB 文件
                    batch_protein_ids = list(batch_sequences.keys())
                    foldseek_info = foldseek_runner.run(config.pdb_dir, batch_temp_dir, protein_ids=batch_protein_ids)
                    foldseek_time = time.time() - step_start
                    step_times['Foldseek分析'] = step_times.get('Foldseek分析', 0) + foldseek_time
                    print(f"         ✓ Foldseek 完成 ({format_duration(foldseek_time)})")
            
            step3_time = time.time() - step3_start
            step_times['工具分析总计'] = step_times.get('工具分析总计', 0) + step3_time
            print(f"      ⏱️  工具分析耗时: {format_duration(step3_time)}")
            
            # 步骤 4: 整合 GO 信息
            print(f"\n   🧬 步骤 4: 整合 GO 信息")
            step_start = time.time()
            protein_go_dict = self.go_integrator.integrate(
                interproscan_info, blast_info, foldseek_info, batch_go_info
            )
            go_time = time.time() - step_start
            step_times['整合GO信息'] = step_times.get('整合GO信息', 0) + go_time
            print(f"      ✓ 完成 ({format_duration(go_time)})")
            
            # tools_only：仅写回 toolResult 到原条目，不调用 LLM
            if config.tools_only:
                print(f"\n   📎 步骤 5: 写入 toolResult（跳过 LLM）")
                step_start = time.time()
                self.prompt_generator.preload_go_definitions(protein_go_dict)
                written = 0
                for protein_id in list(batch_raw_entries.keys()):
                    raw_entry = batch_raw_entries.get(protein_id)
                    if not raw_entry:
                        continue
                    tool_data = self.prompt_generator._build_tool_data(
                        protein_id, interproscan_info, protein_go_dict, tmhmm_results,
                        blast_info=blast_info,
                        foldseek_info=foldseek_info,
                    )
                    out_entry = copy.deepcopy(raw_entry)
                    out_entry['toolResult'] = tool_data
                    if output_writer.write_record(protein_id, out_entry):
                        written += 1
                step_times['写入toolResult'] = step_times.get('写入toolResult', 0) + (time.time() - step_start)
                batch_result['llm_completed'] = written
                batch_result['llm_failed'] = 0
                batch_result['failed_protein_ids'] = []
                print(f"      ✓ 写入 {written} 条 ({format_duration(time.time() - step_start)})")
            # 步骤 5-6: LLM 推理（根据配置选择单轮或双轮模式）
            elif config.single_round_llm:
                # 单轮模式：一次 LLM 调用同时生成功能描述和结构化预测
                print(f"\n   🤖 步骤 5-6: LLM 单轮推理（功能描述 + 结构化预测）")
                step_start = time.time()
                output_stats = self._generate_batch_output_single_round(
                    interproscan_info=interproscan_info,
                    protein_go_dict=protein_go_dict,
                    tmhmm_results=tmhmm_results,
                    raw_entries=batch_raw_entries,
                    output_writer=output_writer,
                    batch_sequences=batch_sequences,
                    blast_info=blast_info,
                    foldseek_info=foldseek_info
                )
                llm_time = time.time() - step_start
                step_times['LLM单轮推理'] = step_times.get('LLM单轮推理', 0) + llm_time
                
                batch_result['llm_completed'] = output_stats.get('llm_completed', 0)
                batch_result['llm_failed'] = output_stats.get('llm_failed', 0)
                batch_result['failed_protein_ids'] = output_stats.get('failed_protein_ids', [])
                print(f"      ✓ 完成 ({format_duration(llm_time)})")
                
                # 用于后续时间统计
                llm1_time = llm_time
                llm2_time = 0
            else:
                # 双轮模式：两次 LLM 调用，质量更高
                # 步骤 5: LLM 第一轮
                print(f"\n   🤖 步骤 5: LLM 功能描述生成")
                step_start = time.time()
                llm_answers = self._generate_llm_answers(
                    interproscan_info, protein_go_dict, tmhmm_results,
                    batch_sequences=batch_sequences,
                    blast_info=blast_info,
                    foldseek_info=foldseek_info
                )
                llm1_time = time.time() - step_start
                step_times['LLM第一轮'] = step_times.get('LLM第一轮', 0) + llm1_time
                print(f"      ✓ 完成 ({format_duration(llm1_time)})")
                
                # 两轮 LLM 调用之间的冷却时间，避免连接被拒绝
                cooldown_seconds = 10
                print(f"\n   ⏳ 等待 {cooldown_seconds} 秒后开始第二轮 LLM 调用...")
                time.sleep(cooldown_seconds)
                
                # 步骤 6: 结构化预测与输出
                print(f"\n   📝 步骤 6: 结构化预测与输出")
                step_start = time.time()
                output_stats = self._generate_batch_output(
                    llm_answers=llm_answers,
                    raw_entries=batch_raw_entries,
                    interproscan_info=interproscan_info,
                    protein_go_dict=protein_go_dict,
                    tmhmm_results=tmhmm_results,
                    output_writer=output_writer,
                    blast_info=blast_info,
                    foldseek_info=foldseek_info,
                )
                llm2_time = time.time() - step_start
                step_times['LLM第二轮与输出'] = step_times.get('LLM第二轮与输出', 0) + llm2_time
                
                batch_result['llm_completed'] = output_stats.get('llm_completed', 0)
                batch_result['llm_failed'] = output_stats.get('llm_failed', 0)
                batch_result['failed_protein_ids'] = output_stats.get('failed_protein_ids', [])
                print(f"      ✓ 完成 ({format_duration(llm2_time)})")
            
            # 计算批次总耗时并打印时间分析
            batch_total_time = time.time() - batch_start_time
            batch_size = len(batch_sequences)
            
            print(f"\n   ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            print(f"   📊 批次 {batch_idx + 1} 耗时分析 ({batch_size} 条序列)")
            print(f"   ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            print(f"   {'步骤':<20} {'耗时':>12} {'占比':>8}")
            print(f"   {'-'*42}")
            
            # 各步骤时间
            if config.tools_only:
                write_tr_time = step_times.get('写入toolResult', 0)
                batch_step_times = [
                    ('提取UniProt注释', extract_time),
                    ('创建FASTA文件', fasta_time),
                    ('工具分析', step3_time),
                    ('整合GO信息', go_time),
                    ('写入toolResult', write_tr_time),
                ]
            elif config.single_round_llm:
                batch_step_times = [
                    ('提取UniProt注释', extract_time),
                    ('创建FASTA文件', fasta_time),
                    ('工具分析', step3_time),
                    ('整合GO信息', go_time),
                    ('LLM单轮推理', llm1_time),
                ]
            else:
                batch_step_times = [
                    ('提取UniProt注释', extract_time),
                    ('创建FASTA文件', fasta_time),
                    ('工具分析', step3_time),
                    ('整合GO信息', go_time),
                    ('LLM功能描述', llm1_time),
                    ('LLM结构化预测', llm2_time),
                ]
            
            for step_name, step_time in batch_step_times:
                pct = (step_time / batch_total_time * 100) if batch_total_time > 0 else 0
                print(f"   {step_name:<20} {format_duration(step_time):>12} {pct:>7.1f}%")
            
            print(f"   {'-'*42}")
            print(f"   {'总计':<20} {format_duration(batch_total_time):>12} {'100.0%':>8}")
            print(f"   ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            
            # 处理速度
            speed = batch_size / batch_total_time if batch_total_time > 0 else 0
            print(f"   ⚡ 处理速度: {speed:.2f} 序列/秒")
            
            return batch_result
            
        finally:
            # 清理批次临时目录
            if os.path.exists(batch_temp_dir):
                import shutil
                try:
                    shutil.rmtree(batch_temp_dir)
                except Exception as e:
                    print(f"      ⚠️  清理批次临时目录失败: {str(e)}")
    
    def _generate_ablation_prompts(self, protein_ids: List[str], batch_sequences: Dict,
                                   interproscan_info: Dict, protein_go_dict: Dict,
                                   tmhmm_results: Dict, blast_info: Dict,
                                   foldseek_info: Dict) -> Dict[str, str]:
        """
        生成消融实验的 prompts
        
        根据消融实验配置过滤工具数据，只添加启用的工具信息
        """
        from ablation.ablation_runner import (
            filter_tool_data_for_ablation, calculate_sequence_features
        )
        from ablation.ablation_runner import ABLATION_EXPERIMENTS
        
        # 查找消融实验配置
        ablation_config = None
        for exp in ABLATION_EXPERIMENTS:
            if exp.name == self.config.ablation_experiment:
                ablation_config = exp
                break
        
        if not ablation_config:
            raise ValueError(f"未找到消融实验配置: {self.config.ablation_experiment}")
        
        # 构建完整的 tool_data（先构建所有工具数据，然后根据配置过滤）
        prompts_dict = {}
        filtered_tool_data_dict = {}  # 保存过滤后的 tool_data，用于后续输出
        
        # 使用默认的 PromptGenerator 来构建 tool_data
        default_prompt_gen = PromptGenerator(
            pfam_descriptions_path=self.config.pfam_descriptions_path,
            go_info_path=self.config.go_info_path,
            debug_mode=self.config.debug_mode,
            n_process_prompt=self.config.n_process_prompt
        )
        
        # 为每个蛋白质生成 prompt
        for protein_id in protein_ids:
            if self._shutdown_requested:
                break
            
            try:
                # 构建完整的 tool_data
                tool_data = default_prompt_gen._build_tool_data(
                    protein_id=protein_id,
                    interproscan_info=interproscan_info,
                    protein_go_dict=protein_go_dict,
                    tmhmm_results=tmhmm_results,
                    go_definitions_cache=default_prompt_gen._go_definitions_cache,
                    blast_info=blast_info,
                    foldseek_info=foldseek_info,
                )
                
                # 添加 BLAST 和 Foldseek 的 GO terms
                if protein_id in blast_info:
                    blast_go = blast_info[protein_id].get('go_terms', [])
                    if blast_go:
                        tool_data["BLAST"]["go_terms"] = blast_go
                
                if protein_id in foldseek_info:
                    foldseek_go = foldseek_info[protein_id].get('go_terms', [])
                    if foldseek_go:
                        tool_data["Foldseek"]["go_terms"] = foldseek_go
                
                # 获取序列
                sequence = batch_sequences.get(protein_id, "")
                
                # 检查是否有任何工具数据（在过滤之前检查原始数据）
                has_any_tool_data = any([
                    tool_data["InterProScan"]["interpro_entries"],
                    tool_data["InterProScan"]["pfam_domains"],
                    tool_data["InterProScan"]["go_terms"],
                    tool_data["BLAST"]["go_terms"],
                    tool_data["Foldseek"]["go_terms"],
                    tool_data["TMHMM"]["prediction"]
                ])
                
                # 计算序列基本特征（如果是 llm_only 或工具没有结果）
                sequence_features = None
                if ablation_config.name == "llm_only" or not has_any_tool_data:
                    if sequence:
                        sequence_features = calculate_sequence_features(sequence)
                
                # 根据消融配置过滤工具数据
                filtered_tool_data = filter_tool_data_for_ablation(
                    tool_data=tool_data,
                    config=ablation_config,
                    sequence_features=sequence_features
                )
                
                # 生成 prompt（传入序列，以便在需要时添加到 prompt 中）
                prompt, final_filtered_tool_data = self.prompt_generator.generate_prompt(
                    protein_id=protein_id,
                    sequence=sequence,
                    tool_data=filtered_tool_data
                )
                
                prompts_dict[protein_id] = prompt
                # 保存过滤后的 tool_data，用于后续输出（确保输出中只包含启用的工具信息）
                filtered_tool_data_dict[protein_id] = final_filtered_tool_data
                
            except Exception as e:
                print(f"生成消融实验 prompt 时出错 ({protein_id}): {str(e)}")
                # 继续处理下一个蛋白质
        
        return prompts_dict
    
    def _generate_llm_answers(self, interproscan_info: Dict, protein_go_dict: Dict,
                             tmhmm_results: Dict, batch_sequences: Dict = None,
                             blast_info: Dict = None, foldseek_info: Dict = None) -> Dict:
        """生成 LLM 第一轮答案（优化版本：并行生成 prompts + 批量预加载 GO 定义）"""
        protein_ids = list(interproscan_info.keys())
        total = len(protein_ids)
        
        print(f"   生成 prompts 并调用 LLM...")
        
        # 如果使用消融实验，使用不同的 prompt 生成逻辑
        if self.use_ablation_prompt:
            prompt_start_time = time.time()
            prompts_dict = self._generate_ablation_prompts(
                protein_ids=protein_ids,
                batch_sequences=batch_sequences or {},
                interproscan_info=interproscan_info,
                protein_go_dict=protein_go_dict,
                tmhmm_results=tmhmm_results,
                blast_info=blast_info or {},
                foldseek_info=foldseek_info or {}
            )
            prompt_elapsed = time.time() - prompt_start_time
            print(f"   ⏱️  Prompt 生成耗时: {format_duration(prompt_elapsed)}")
        else:
            # 使用优化的并行批量生成方法
            prompt_start_time = time.time()
            prompts_dict = self.prompt_generator.generate_batch_parallel(
                protein_ids=protein_ids,
                interproscan_info=interproscan_info,
                protein_go_dict=protein_go_dict,
                tmhmm_results=tmhmm_results,
                shutdown_check=lambda: self._shutdown_requested,
                blast_info=blast_info or {},
                foldseek_info=foldseek_info or {},
            )
            prompt_elapsed = time.time() - prompt_start_time
            print(f"   ⏱️  Prompt 生成耗时: {format_duration(prompt_elapsed)}")
        
        # 保存调试 prompts（并行写入以提高效率）
        if self.config.debug_mode and self.debug_prompts_dir:
            def save_debug_prompt(protein_id, prompt):
                prompt_file = os.path.join(self.debug_prompts_dir, "step3_prompts", f"{protein_id}.txt")
                with open(prompt_file, 'w', encoding='utf-8') as f:
                    f.write(prompt)
            
            with concurrent.futures.ThreadPoolExecutor(max_workers=32) as executor:
                list(executor.map(lambda item: save_debug_prompt(item[0], item[1]), prompts_dict.items()))
        
        # 批量调用 LLM
        results = self.llm_caller.batch_call(
            prompts_dict,
            checkpoint_manager=self.checkpoint_manager,
            shutdown_check=lambda: self._shutdown_requested
        )
        
        # 转换结果格式
        llm_answers = {}
        for protein_id, result in results.items():
            llm_answers[protein_id] = {
                'prompt': result.get('prompt', ''),
                'answer': result.get('answer', '')
            }
        
        return llm_answers
    
    def _generate_batch_output(self, llm_answers: Dict, raw_entries: Dict,
                              interproscan_info: Dict, protein_go_dict: Dict,
                              tmhmm_results: Dict, output_writer: ShardedOutputWriter,
                              blast_info: Dict = None,
                              foldseek_info: Dict = None) -> Dict:
        """生成批次输出（双轮模式）"""
        protein_ids = list(llm_answers.keys())
        total = len(protein_ids)
        
        # 空检查：如果没有任务，直接返回空结果
        if total == 0:
            print(f"   ⚠️  没有需要处理的任务，跳过第二轮 LLM 调用")
            return {'success_count': 0, 'failed_count': 0}
        
        current_concurrency = max(1, self.config.llm_concurrency)  # 确保至少为 1
        
        # 生成第二轮 messages
        messages_dict = {}
        for protein_id in protein_ids:
            if self._shutdown_requested:
                break
            llm_answer_data = llm_answers[protein_id]
            messages = self.prompt_generator.generate_structured_messages(
                protein_id, llm_answer_data['prompt'], llm_answer_data['answer']
            )
            messages_dict[protein_id] = messages
            
            # 保存调试 messages
            if self.config.debug_mode and self.debug_prompts_dir:
                msg_file = os.path.join(self.debug_prompts_dir, "step5_prompts", f"{protein_id}.json")
                with open(msg_file, 'w', encoding='utf-8') as f:
                    json.dump(messages, f, indent=2, ensure_ascii=False)
        
        # 调用第二轮 LLM（结构化预测）
        # 第二轮使用较低的并发数，避免连接被拒绝
        current_concurrency = min(current_concurrency, 100)  # 限制最大并发为 100
        print(f"🤖 第二轮 LLM 调用（结构化预测）...")
        print(f"   总数: {total} | 并发数: {current_concurrency}")
        
        results_dict = {}
        results_lock = Lock()
        completed_count = 0
        failed_count = 0
        failed_protein_ids = []  # 记录失败的序列 ID
        failed_ids_lock = Lock()
        
        def call_structured_llm(protein_id):
            if self._shutdown_requested:
                return {
                    'protein_id': protein_id,
                    'structured_data': get_default_structured_prediction(),
                    'raw_response': '',
                    'success': False,
                    'time': 0
                }
            
            messages = messages_dict.get(protein_id)
            if not messages:
                return {
                    'protein_id': protein_id,
                    'structured_data': get_default_structured_prediction(),
                    'raw_response': '',
                    'success': False,
                    'time': 0
                }
            
            start_time = time.time()
            
            try:
                response = self.llm_caller.call_with_messages(messages)
                elapsed = time.time() - start_time
                
                # 保存调试响应
                if self.config.debug_mode and self.debug_llm_responses_dir:
                    resp_file = os.path.join(self.debug_llm_responses_dir, "step5_responses", f"{protein_id}.txt")
                    with open(resp_file, 'w', encoding='utf-8') as f:
                        f.write(response if response else "")
                
                success = response is not None and response != ""
                raw_response = response if response is not None else ""
                if success:
                    try:
                        structured_data = parse_structured_prediction_with_evidence(response)
                    except Exception:
                        structured_data = get_default_structured_prediction()
                        success = False
                else:
                    structured_data = get_default_structured_prediction()
                
                return {
                    'protein_id': protein_id,
                    'structured_data': structured_data,
                    'raw_response': raw_response,
                    'success': success,
                    'time': elapsed
                }
            except Exception as e:
                return {
                    'protein_id': protein_id,
                    'structured_data': get_default_structured_prediction(),
                    'raw_response': '',
                    'success': False,
                    'time': time.time() - start_time
                }
        
        # 并行调用，使用进度监控器
        concurrency_semaphore = Semaphore(current_concurrency)
        
        def call_with_semaphore(protein_id):
            with concurrency_semaphore:
                return call_structured_llm(protein_id)
        
        # 创建进度监控器
        progress = ProgressMonitor(
            total=total,
            desc="   LLM 结构化预测",
            show_speed=True,
            show_eta=True,
            show_stats=True
        )
        
        executor_workers = max(1, min(total, current_concurrency * 2))
        with concurrent.futures.ThreadPoolExecutor(max_workers=executor_workers) as executor:
            futures = {executor.submit(call_with_semaphore, pid): pid for pid in protein_ids}
            
            for future in concurrent.futures.as_completed(futures):
                if self._shutdown_requested:
                    break
                
                result = future.result()
                protein_id = result['protein_id']
                
                with results_lock:
                    results_dict[protein_id] = result
                
                if result['success']:
                    completed_count += 1
                else:
                    failed_count += 1
                    with failed_ids_lock:
                        failed_protein_ids.append(protein_id)
                
                # 更新进度条
                progress.update(success=result['success'], task_time=result.get('time'))
        
        # 完成进度显示
        progress.finish()
        
        # 打印统计
        summary = progress.get_summary()
        print(f"\n   📊 结构化预测统计: 成功 {summary['completed']}/{total}")
        if summary['failed'] > 0:
            print(f"   ⚠️  失败: {summary['failed']} 个")
        
        # 写入输出
        # 检查键是否匹配
        llm_keys = set(protein_ids)
        raw_keys = set(raw_entries.keys())
        missing_keys = llm_keys - raw_keys
        if missing_keys:
            print(f"      ⚠️  警告: {len(missing_keys)} 个蛋白质 ID 在 raw_entries 中找不到")
            if len(missing_keys) <= 5:
                print(f"         缺失的 ID: {list(missing_keys)}")
            else:
                print(f"         前 5 个缺失的 ID: {list(missing_keys)[:5]}")
        
        written_count = 0
        skipped_count = 0
        for protein_id in protein_ids:
            raw_entry = raw_entries.get(protein_id)
            if not raw_entry:
                skipped_count += 1
                continue
            
            llm_answer = llm_answers.get(protein_id, {}).get('answer', '')
            result = results_dict.get(protein_id, {})
            structured_data = result.get('structured_data', get_default_structured_prediction())
            
            # 构建工具数据（用于保存 toolResult）
            # 对于消融实验，使用过滤后的 tool_data，确保只包含启用的工具信息
            if self.use_ablation_prompt and hasattr(self, '_ablation_filtered_tool_data'):
                # 使用过滤后的 tool_data（只包含启用的工具信息）
                tool_data = self._ablation_filtered_tool_data.get(protein_id, {})
            else:
                # 非消融实验模式，使用完整的 tool_data
                tool_data = self.prompt_generator._build_tool_data(
                    protein_id, interproscan_info, protein_go_dict, tmhmm_results,
                    blast_info=blast_info,
                    foldseek_info=foldseek_info,
                )
            
            # 准备两轮对话的prompt信息（消融实验专用）
            prompts_info = None
            if self.use_ablation_prompt:
                llm_answer_data = llm_answers.get(protein_id, {})
                round2_messages = messages_dict.get(protein_id)
                if llm_answer_data or round2_messages:
                    prompts_info = {
                        'round1_prompt': llm_answer_data.get('prompt', ''),
                        'round1_answer': llm_answer_data.get('answer', ''),
                        'round2_messages': round2_messages if round2_messages else []
                    }
            
            formatted_entry = OutputFormatter.format_coke_entry(
                raw_entry, llm_answer, structured_data, 
                tool_data=tool_data, prompts=prompts_info,
                skip_tool_result=self.use_ablation_prompt  # 消融实验不保存 toolResult
            )
            
            if output_writer.write_record(protein_id, formatted_entry):
                written_count += 1
            
            if getattr(self.config, "save_llm_calls", True):
                r1 = llm_answers.get(protein_id, {})
                r2 = results_dict.get(protein_id, {})
                self._append_llm_call({
                    "sequence_id": protein_id,
                    "mode": "two_round",
                    "round1_prompt": r1.get("prompt", ""),
                    "round1_response": r1.get("answer", ""),
                    "round2_messages": messages_dict.get(protein_id, []),
                    "round2_response": r2.get("raw_response", ""),
                })
        
        # 打印写入统计
        if skipped_count > 0:
            print(f"      ⚠️  跳过 {skipped_count} 个蛋白质（在 raw_entries 中找不到）")
        print(f"      ✓ 成功写入 {written_count} 条记录")
        
        return {
            'total': total,
            'llm_completed': completed_count,
            'llm_failed': failed_count,
            'failed_protein_ids': failed_protein_ids
        }
    
    def _generate_batch_output_single_round(self, interproscan_info: Dict, protein_go_dict: Dict,
                                           tmhmm_results: Dict, raw_entries: Dict,
                                           output_writer: ShardedOutputWriter,
                                           batch_sequences: Dict = None,
                                           blast_info: Dict = None,
                                           foldseek_info: Dict = None) -> Dict:
        """
        单轮模式：生成批次输出（一次 LLM 调用同时生成功能描述和结构化预测）
        
        Args:
            interproscan_info: InterProScan 信息
            protein_go_dict: GO 信息字典
            tmhmm_results: TMHMM 结果
            raw_entries: 原始 UniProt 条目
            output_writer: 输出写入器
            batch_sequences: 批次序列字典（消融实验需要）
            blast_info: BLAST 信息（消融实验需要）
            foldseek_info: Foldseek 信息（消融实验需要）
            
        Returns:
            处理统计信息
        """
        protein_ids = list(interproscan_info.keys())
        total = len(protein_ids)
        
        # 空检查
        if total == 0:
            print(f"   ⚠️  没有需要处理的任务，跳过单轮 LLM 调用")
            return {'total': 0, 'llm_completed': 0, 'llm_failed': 0, 'failed_protein_ids': []}
        
        current_concurrency = max(1, self.config.llm_concurrency)
        
        # 生成单轮 prompts 和工具数据（用于保存 toolResult）
        print(f"   生成单轮 prompts 并调用 LLM...")
        prompt_start_time = time.time()
        
        # 对于消融实验，使用专门的 prompt 生成方法
        if self.use_ablation_prompt:
            # 使用消融实验的 prompt 生成方法（会正确过滤工具数据）
            prompts_dict = self._generate_ablation_prompts(
                protein_ids=protein_ids,
                batch_sequences=batch_sequences or {},
                interproscan_info=interproscan_info,
                protein_go_dict=protein_go_dict,
                tmhmm_results=tmhmm_results,
                blast_info=blast_info or {},
                foldseek_info=foldseek_info or {}
            )
            # 使用过滤后的 tool_data（从 _ablation_filtered_tool_data 获取）
            tool_data_dict = getattr(self, '_ablation_filtered_tool_data', {})
        else:
            # 非消融实验模式，使用标准方法
            # 注意：标准 PromptGenerator 的 generate_batch_parallel_single_round 方法
            # 虽然函数签名中有 batch_sequences、blast_info、foldseek_info 参数，
            # 但在实际运行时可能不支持，所以不传递这些参数
            prompts_dict, tool_data_dict = self.prompt_generator.generate_batch_parallel_single_round(
                protein_ids=protein_ids,
                interproscan_info=interproscan_info,
                protein_go_dict=protein_go_dict,
                tmhmm_results=tmhmm_results,
                shutdown_check=lambda: self._shutdown_requested,
                return_tool_data=True,  # 返回工具数据用于保存
                blast_info=blast_info or {},
                foldseek_info=foldseek_info or {},
            )
        
        prompt_elapsed = time.time() - prompt_start_time
        print(f"   ⏱️  单轮 Prompt 生成耗时: {format_duration(prompt_elapsed)}")
        
        # 保存调试 prompts
        if self.config.debug_mode and self.debug_prompts_dir:
            def save_debug_prompt(protein_id, prompt):
                prompt_file = os.path.join(self.debug_prompts_dir, "single_round_prompts", f"{protein_id}.txt")
                os.makedirs(os.path.dirname(prompt_file), exist_ok=True)
                with open(prompt_file, 'w', encoding='utf-8') as f:
                    f.write(prompt)
            
            with concurrent.futures.ThreadPoolExecutor(max_workers=32) as executor:
                list(executor.map(lambda item: save_debug_prompt(item[0], item[1]), prompts_dict.items()))
        
        # 调用 LLM
        print(f"🤖 单轮 LLM 调用...")
        print(f"   总数: {total} | 并发数: {current_concurrency}")
        
        results_dict = {}
        results_lock = Lock()
        completed_count = 0
        failed_count = 0
        failed_protein_ids = []
        failed_ids_lock = Lock()
        
        def call_single_round_llm(protein_id):
            if self._shutdown_requested:
                return {
                    'protein_id': protein_id,
                    'llm_answer': '',
                    'structured_data': get_default_structured_prediction(),
                    'raw_response': '',
                    'success': False,
                    'time': 0
                }
            
            prompt = prompts_dict.get(protein_id)
            if not prompt:
                return {
                    'protein_id': protein_id,
                    'llm_answer': '',
                    'structured_data': get_default_structured_prediction(),
                    'raw_response': '',
                    'success': False,
                    'time': 0
                }
            
            start_time = time.time()
            
            try:
                response = self.llm_caller.call_single(prompt)
                elapsed = time.time() - start_time
                
                # 保存调试响应
                if self.config.debug_mode and self.debug_llm_responses_dir:
                    resp_file = os.path.join(self.debug_llm_responses_dir, "single_round_responses", f"{protein_id}.txt")
                    os.makedirs(os.path.dirname(resp_file), exist_ok=True)
                    with open(resp_file, 'w', encoding='utf-8') as f:
                        f.write(response if response else "")
                
                success = response is not None and response != ""
                raw_response = response if response is not None else ""
                if success:
                    try:
                        # 解析单轮响应：同时提取功能描述和结构化预测
                        llm_answer, structured_data = parse_single_round_response(response)
                    except Exception as e:
                        llm_answer = response if response else ""
                        structured_data = get_default_structured_prediction()
                        success = False
                else:
                    llm_answer = ""
                    structured_data = get_default_structured_prediction()
                
                return {
                    'protein_id': protein_id,
                    'llm_answer': llm_answer,
                    'structured_data': structured_data,
                    'raw_response': raw_response,
                    'success': success,
                    'time': elapsed
                }
            except Exception as e:
                return {
                    'protein_id': protein_id,
                    'llm_answer': '',
                    'structured_data': get_default_structured_prediction(),
                    'raw_response': '',
                    'success': False,
                    'time': time.time() - start_time
                }
        
        # 并行调用，使用进度监控器
        concurrency_semaphore = Semaphore(current_concurrency)
        
        def call_with_semaphore(protein_id):
            with concurrency_semaphore:
                return call_single_round_llm(protein_id)
        
        # 创建进度监控器
        progress = ProgressMonitor(
            total=total,
            desc="   LLM 单轮推理",
            show_speed=True,
            show_eta=True,
            show_stats=True
        )
        
        executor_workers = max(1, min(total, current_concurrency * 2))
        with concurrent.futures.ThreadPoolExecutor(max_workers=executor_workers) as executor:
            futures = {executor.submit(call_with_semaphore, pid): pid for pid in protein_ids}
            
            for future in concurrent.futures.as_completed(futures):
                if self._shutdown_requested:
                    break
                
                result = future.result()
                protein_id = result['protein_id']
                
                with results_lock:
                    results_dict[protein_id] = result
                
                if result['success']:
                    completed_count += 1
                else:
                    failed_count += 1
                    with failed_ids_lock:
                        failed_protein_ids.append(protein_id)
                
                progress.update(success=result['success'], task_time=result.get('time'))
        
        progress.finish()
        
        # 打印统计
        summary = progress.get_summary()
        print(f"\n   📊 单轮推理统计: 成功 {summary['completed']}/{total}")
        if summary['failed'] > 0:
            print(f"   ⚠️  失败: {summary['failed']} 个")
        
        # 写入输出
        llm_keys = set(protein_ids)
        raw_keys = set(raw_entries.keys())
        missing_keys = llm_keys - raw_keys
        if missing_keys:
            print(f"      ⚠️  警告: {len(missing_keys)} 个蛋白质 ID 在 raw_entries 中找不到")
            if len(missing_keys) <= 5:
                print(f"         缺失的 ID: {list(missing_keys)}")
            else:
                print(f"         前 5 个缺失的 ID: {list(missing_keys)[:5]}")
        
        written_count = 0
        skipped_count = 0
        for protein_id in protein_ids:
            raw_entry = raw_entries.get(protein_id)
            if not raw_entry:
                skipped_count += 1
                continue
            
            result = results_dict.get(protein_id, {})
            llm_answer = result.get('llm_answer', '')
            structured_data = result.get('structured_data', get_default_structured_prediction())
            
            # 获取工具数据（对于消融实验，使用过滤后的 tool_data）
            if self.use_ablation_prompt and hasattr(self, '_ablation_filtered_tool_data'):
                # 使用过滤后的 tool_data（只包含启用的工具信息）
                tool_data = self._ablation_filtered_tool_data.get(protein_id, {})
            else:
                # 非消融实验模式，使用从 generate_batch_parallel_single_round 返回的 tool_data
                tool_data = tool_data_dict.get(protein_id)
            
            formatted_entry = OutputFormatter.format_coke_entry(
                raw_entry, llm_answer, structured_data, tool_data=tool_data,
                skip_tool_result=self.use_ablation_prompt  # 消融实验不保存 toolResult
            )
            
            if output_writer.write_record(protein_id, formatted_entry):
                written_count += 1
            
            if getattr(self.config, "save_llm_calls", True):
                self._append_llm_call({
                    "sequence_id": protein_id,
                    "mode": "single_round",
                    "prompt": prompts_dict.get(protein_id, ""),
                    "response": result.get("raw_response", ""),
                })
        
        # 打印写入统计
        if skipped_count > 0:
            print(f"      ⚠️  跳过 {skipped_count} 个蛋白质（在 raw_entries 中找不到）")
        print(f"      ✓ 成功写入 {written_count} 条记录")
        
        return {
            'total': total,
            'llm_completed': completed_count,
            'llm_failed': failed_count,
            'failed_protein_ids': failed_protein_ids
        }
    
    def _run_naive_llm_simplified(self, input_json_gz: str, output_jsonl: str,
                                 output_dir: str, shards_dir: str, index_file: str,
                                 metadata_file: str, output_base: str,
                                 start_timestamp: str, total_start_time: float):
        """
        Naive LLM 简化流程：跳过所有工具运行，直接读取序列、生成 prompt、调用 LLM
        
        流程：
        1. 读取序列
        2. 生成 prompt（只包含序列）
        3. 调用 LLM（两轮）
        4. 输出结果
        """
        config = self.config
        from datetime import datetime
        
        print("\n" + "═" * 80)
        print("🚀 Naive LLM 简化流程（跳过所有工具运行）")
        print("═" * 80)
        
        # 初始化输出写入器
        output_writer = ShardedOutputWriter(
            shards_dir=shards_dir,
            output_base=output_base,
            chunk_size=config.output_chunk_size,
            compress=config.compress_output,
            create_index=config.create_index,
            debug_mode=config.debug_mode
        )
        
        # 初始化检查点管理器
        checkpoint_dir = config.checkpoint_dir or os.path.join(output_dir, "checkpoint")
        if config.enable_checkpoint:
            self.checkpoint_manager = CheckpointManager(
                checkpoint_dir=checkpoint_dir,
                input_file=input_json_gz,
                auto_save_interval=60
            )
            if self.checkpoint_manager.load():
                print(f"📂 将从检查点继续运行")
        
        # 统计信息
        batch_stats = {
            'total_batches': 0,
            'completed_batches': 0,
            'pdb_stats': {'downloaded': 0, 'skipped': 0, 'failed': 0},
            'llm_completed': 0,
            'llm_failed': 0
        }
        
        total_proteins = 0
        all_failed_protein_ids = []
        step_times = {}
        step_stats = {}
        
        # 加载批次检查点
        skip_records = 0
        batch_checkpoint_file = os.path.join(checkpoint_dir, "batch_checkpoint.json")
        if os.path.exists(batch_checkpoint_file):
            try:
                with open(batch_checkpoint_file, 'r') as f:
                    batch_checkpoint = json.load(f)
                    skip_records = batch_checkpoint.get('processed_records', 0)
                    print(f"   📂 从记录 {skip_records} 继续处理...")
            except Exception as e:
                print(f"   ⚠️  加载批次检查点失败: {str(e)}")
        
        # 创建批次迭代器
        batch_iterator = self.parser.create_batch_iterator(
            input_json_gz, config.batch_size, skip_records=skip_records
        )
        
        try:
            for batch_idx, batch_sequences, batch_raw_entries in batch_iterator:
                batch_size_actual = len(batch_sequences)
                total_proteins += batch_size_actual
                batch_stats['total_batches'] = batch_idx + 1
                
                if self._shutdown_requested:
                    break
                
                print("\n" + "═" * 80)
                print(f"🔄 处理批次 {batch_idx + 1}")
                print(f"   ⏰ 开始时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
                print(f"   当前批次序列数: {batch_size_actual} 个")
                print(f"   累计序列数: {total_proteins}")
                print("═" * 80)
                
                batch_start_time = time.time()
                protein_ids = list(batch_sequences.keys())
                
                # 步骤1: 生成 prompts（只包含序列）
                print(f"\n📝 步骤 1/3: 生成 Naive LLM prompts...")
                prompt_start_time = time.time()
                prompts_dict = {}
                
                for protein_id in protein_ids:
                    if self._shutdown_requested:
                        break
                    sequence = batch_sequences.get(protein_id, "")
                    if not sequence:
                        continue
                    
                    # 构建空的工具数据（naive_llm 不使用任何工具）
                    empty_tool_data = {
                        'InterProScan': {
                            'interpro_entries': [],
                            'pfam_domains': [],
                            'go_terms': [],
                            'structure_classification': [],
                            'family_classification': [],
                            'conserved_domains': []
                        },
                        'BLAST': {'go_terms': []},
                        'Foldseek': {'go_terms': []},
                        'TMHMM': {'prediction': ''},
                        'SequenceFeatures': {'sequence': sequence}  # 只包含序列
                    }
                    
                    # 生成 prompt
                    prompt, _ = self.prompt_generator.generate_prompt(
                        protein_id=protein_id,
                        sequence=sequence,
                        tool_data=empty_tool_data
                    )
                    prompts_dict[protein_id] = prompt
                
                prompt_elapsed = time.time() - prompt_start_time
                print(f"   ✓ 生成 {len(prompts_dict)} 个 prompts，耗时: {format_duration(prompt_elapsed)}")
                step_times['Prompt生成'] = prompt_elapsed
                
                # 步骤2: 第一轮 LLM 调用（功能描述）
                print(f"\n🤖 步骤 2/3: 第一轮 LLM 调用（功能描述）...")
                print(f"   总数: {len(prompts_dict)} | 并发数: {config.llm_concurrency}")
                llm1_start_time = time.time()
                
                llm_results = self.llm_caller.batch_call(
                    prompts_dict,
                    checkpoint_manager=self.checkpoint_manager,
                    shutdown_check=lambda: self._shutdown_requested
                )
                
                llm1_elapsed = time.time() - llm1_start_time
                print(f"   ✓ 第一轮 LLM 完成，耗时: {format_duration(llm1_elapsed)}")
                step_times['第一轮LLM'] = llm1_elapsed
                
                # 步骤3: 第二轮 LLM 调用（结构化预测）
                print(f"\n🤖 步骤 3/3: 第二轮 LLM 调用（结构化预测）...")
                llm2_start_time = time.time()
                
                messages_dict = {}
                for protein_id in protein_ids:
                    if self._shutdown_requested:
                        break
                    if protein_id not in llm_results:
                        continue
                    result = llm_results[protein_id]
                    messages = self.prompt_generator.generate_structured_messages(
                        protein_id, result.get('prompt', ''), result.get('answer', '')
                    )
                    messages_dict[protein_id] = messages
                
                # 调用第二轮 LLM（结构化预测）- 使用批量调用方法，支持重试和错误处理
                # 第二轮使用较低的并发数，因为消息更长，且避免 API 限流
                original_concurrency = self.llm_caller.concurrency
                self.llm_caller.concurrency = min(config.llm_concurrency, 200)  # 降低并发数到 50
                
                try:
                    structured_results_raw = self.llm_caller.batch_call_with_messages(
                        messages_dict,
                        checkpoint_manager=self.checkpoint_manager,
                        shutdown_check=lambda: self._shutdown_requested
                    )
                finally:
                    # 恢复原始并发数
                    self.llm_caller.concurrency = original_concurrency
                
                # 转换结果格式
                structured_results = {}
                for protein_id, result in structured_results_raw.items():
                    structured_results[protein_id] = {
                        'answer': result.get('answer', ''),
                        'success': result.get('success', False)
                    }
                
                llm2_elapsed = time.time() - llm2_start_time
                print(f"   ✓ 第二轮 LLM 完成，耗时: {format_duration(llm2_elapsed)}")
                step_times['第二轮LLM'] = llm2_elapsed
                
                # 步骤4: 格式化并输出结果
                print(f"\n📤 步骤 4/4: 格式化并输出结果...")
                output_start_time = time.time()
                
                completed_count = 0
                failed_count = 0
                failed_protein_ids = []
                
                for protein_id in protein_ids:
                    if self._shutdown_requested:
                        break
                    
                    if protein_id not in structured_results:
                        failed_count += 1
                        failed_protein_ids.append(protein_id)
                        continue
                    
                    raw_entry = batch_raw_entries.get(protein_id)
                    if not raw_entry:
                        failed_count += 1
                        failed_protein_ids.append(protein_id)
                        continue
                    
                    # 解析结构化预测
                    structured_data = parse_structured_prediction_with_evidence(
                        structured_results[protein_id].get('answer', '')
                    )
                    
                    # 获取第一轮答案和 prompt
                    first_round_result = llm_results.get(protein_id, {})
                    first_round_answer = first_round_result.get('answer', '')
                    # 从 prompts_dict 获取第一轮的 prompt（如果 llm_results 中没有）
                    first_round_prompt = first_round_result.get('prompt', '') or prompts_dict.get(protein_id, '')
                    
                    # 获取第二轮的 messages
                    round2_messages = messages_dict.get(protein_id, [])
                    
                    # 构建 prompts 信息（保存两轮对话的 prompt）
                    prompts_info = {
                        'round1_prompt': first_round_prompt,
                        'round1_answer': first_round_answer,
                        'round2_messages': round2_messages if round2_messages else []
                    }
                    
                    # 构建空的 tool_data（naive_llm 不保存工具结果）
                    empty_tool_data = {
                        'InterProScan': {},
                        'BLAST': {},
                        'Foldseek': {},
                        'TMHMM': {},
                        'SequenceFeatures': {}
                    }
                    
                    # 格式化输出（传入 prompts 信息）
                    formatted_entry = OutputFormatter.format_coke_entry(
                        raw_entry, first_round_answer, structured_data,
                        tool_data=empty_tool_data,
                        prompts=prompts_info,  # 保存两轮对话的 prompt
                        skip_tool_result=True  # naive_llm 不保存 toolResult
                    )
                    
                    if output_writer.write_record(protein_id, formatted_entry):
                        completed_count += 1
                
                output_elapsed = time.time() - output_start_time
                print(f"   ✓ 输出完成: 成功 {completed_count} 个，失败 {failed_count} 个")
                print(f"   耗时: {format_duration(output_elapsed)}")
                step_times['输出'] = output_elapsed
                
                # 更新统计
                batch_stats['llm_completed'] += completed_count
                batch_stats['llm_failed'] += failed_count
                all_failed_protein_ids.extend(failed_protein_ids)
                batch_stats['completed_batches'] += 1
                
                # 保存批次检查点
                try:
                    os.makedirs(checkpoint_dir, exist_ok=True)
                    shard_tracker_state = output_writer.get_tracker_state()
                    with open(batch_checkpoint_file, 'w') as f:
                        json.dump({
                            'processed_records': shard_tracker_state.get('total_records', 0),
                            'total_batches': batch_stats['total_batches'],
                            'batch_size': config.batch_size,
                            'shard_tracker': shard_tracker_state,
                            'failed_protein_ids': all_failed_protein_ids,
                            'last_update': datetime.now().isoformat(),
                        }, f, indent=2)
                except Exception as e:
                    print(f"   ⚠️  保存批次检查点失败: {str(e)}")
                
                # 写入索引
                output_writer.write_index(index_file)
                
                batch_elapsed = time.time() - batch_start_time
                print(f"\n   ✅ 批次 {batch_idx + 1} 完成，总耗时: {format_duration(batch_elapsed)}")
                print(f"   📊 累计处理: {batch_stats['completed_batches']} 批次, {total_proteins} 个序列")
                
                # 释放内存
                del batch_sequences, batch_raw_entries
                gc.collect()
            
            # 关闭输出写入器
            output_writer.close()
            
            # 计算总耗时
            total_time = time.time() - total_start_time
            end_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            
            # 更新统计
            step_stats['输出'] = {
                'total': total_proteins,
                'llm_completed': batch_stats['llm_completed'],
                'llm_failed': batch_stats['llm_failed']
            }
            
            # 生成元数据文件
            if not self._shutdown_requested:
                MetadataGenerator.generate(
                    metadata_file=metadata_file,
                    input_file=input_json_gz,
                    output_dir=output_dir,
                    shards_dir=shards_dir,
                    index_file=index_file if config.create_index else None,
                    shard_tracker=output_writer.get_tracker_state(),
                    total_proteins=total_proteins,
                    batch_stats=batch_stats,
                    step_times=step_times,
                    start_timestamp=start_timestamp,
                    end_timestamp=end_timestamp,
                    total_time=total_time,
                    config={
                        'use_foldseek': False,
                        'use_internal_api': config.use_internal_api,
                        'llm_concurrency': config.llm_concurrency,
                        'ablation_experiment': 'naive_llm'
                    }
                )
            
            # 打印最终统计
            print_final_summary(
                total_time, step_times, step_stats,
                total_proteins, output_jsonl, self.debug_dir,
                start_timestamp, end_timestamp,
                debug_mode=config.debug_mode
            )
            
            print(f"\n📁 输出文件:")
            print(f"   分片目录: {shards_dir}")
            print(f"   分片数量: {output_writer.current_shard + 1}")
            if config.create_index:
                print(f"   索引文件: {index_file}")
            print(f"   元数据文件: {metadata_file}")
            
        except Exception as e:
            print(f"\n❌ Naive LLM 流程失败: {str(e)}")
            import traceback
            traceback.print_exc()
            raise
        finally:
            if self.checkpoint_manager and not self._shutdown_requested:
                self.checkpoint_manager.cleanup()


