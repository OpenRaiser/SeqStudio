"""
输出处理模块

负责生成 JSONL 输出、分片管理和元数据生成
"""

import os
import json
import gzip
import copy
from decimal import Decimal
from datetime import datetime, timezone
from typing import Dict, List, Optional

from utils.progress_monitor import format_duration


class DecimalEncoder(json.JSONEncoder):
    """自定义 JSON 编码器，处理 Decimal 类型（ijson 解析时会产生）"""
    def default(self, obj):
        if isinstance(obj, Decimal):
            # 如果是整数则返回 int，否则返回 float
            if obj == obj.to_integral_value():
                return int(obj)
            return float(obj)
        return super().default(obj)


def format_file_size(size_bytes: int) -> str:
    """格式化文件大小"""
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size_bytes < 1024:
            return f"{size_bytes:.2f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.2f} PB"


class ShardedOutputWriter:
    """分片输出写入器"""
    
    def __init__(self, shards_dir: str, output_base: str,
                 chunk_size: int = 10000,
                 compress: bool = False,
                 create_index: bool = True,
                 debug_mode: bool = False):
        """
        初始化分片输出写入器
        
        Args:
            shards_dir: 分片输出目录
            output_base: 输出文件基础名
            chunk_size: 每个分片的最大记录数
            compress: 是否压缩输出
            create_index: 是否创建索引
            debug_mode: 是否启用调试模式
        """
        self.shards_dir = shards_dir
        self.output_base = output_base
        self.chunk_size = chunk_size
        self.compress = compress
        self.create_index = create_index
        self.debug_mode = debug_mode
        
        # 分片跟踪
        self.current_shard = 0
        self.records_in_current_shard = 0
        self.shard_files = []
        self.total_records = 0
        
        # 当前文件句柄
        self._current_file = None
        self._current_shard_path = None
        
        # 索引条目
        self.index_entries = []
        
        os.makedirs(shards_dir, exist_ok=True)
    
    def get_tracker_state(self) -> Dict:
        """获取跟踪器状态（用于检查点保存）"""
        return {
            'current_shard': self.current_shard,
            'records_in_current_shard': self.records_in_current_shard,
            'shard_files': self.shard_files.copy(),
            'total_records': self.total_records
        }
    
    def restore_tracker_state(self, state: Dict):
        """
        恢复跟踪器状态（从检查点）
        
        重要：会截断分片文件到检查点记录的位置，避免部分完成批次导致的数据重复
        """
        self.current_shard = state.get('current_shard', 0)
        self.records_in_current_shard = state.get('records_in_current_shard', 0)
        self.shard_files = state.get('shard_files', [])
        self.total_records = state.get('total_records', 0)
        
        # 截断分片文件到检查点位置，避免部分完成批次的数据重复
        self._truncate_shards_to_checkpoint()
    
    def _truncate_shards_to_checkpoint(self):
        """
        截断分片文件到检查点记录的位置
        
        处理场景：批次执行到一半中断，部分数据已写入文件但批次未标记完成。
        恢复时需要删除这些部分写入的数据，确保从正确位置继续。
        """
        if not self.shard_files:
            return
            
        # 计算每个分片应有的记录数
        expected_records_per_shard = {}
        remaining = self.total_records
        
        for i, shard_file in enumerate(self.shard_files):
            if i < self.current_shard:
                # 已完成的分片应该是满的
                expected_records_per_shard[shard_file] = self.chunk_size
                remaining -= self.chunk_size
            elif i == self.current_shard:
                # 当前分片有部分记录
                expected_records_per_shard[shard_file] = self.records_in_current_shard
                remaining -= self.records_in_current_shard
            else:
                # 不应该有更多分片
                expected_records_per_shard[shard_file] = 0
        
        # 截断每个分片文件
        for shard_file in self.shard_files:
            shard_path = os.path.join(self.shards_dir, shard_file)
            expected_lines = expected_records_per_shard.get(shard_file, 0)
            
            if not os.path.exists(shard_path):
                continue
                
            # 读取文件并统计行数
            try:
                if self.compress:
                    with gzip.open(shard_path, 'rt', encoding='utf-8') as f:
                        lines = f.readlines()
                else:
                    with open(shard_path, 'r', encoding='utf-8') as f:
                        lines = f.readlines()
                
                actual_lines = len(lines)
                
                # 如果实际行数超过预期，截断文件
                if actual_lines > expected_lines:
                    print(f"   🔧 截断分片 {shard_file}: {actual_lines} → {expected_lines} 条记录")
                    
                    if self.compress:
                        with gzip.open(shard_path, 'wt', encoding='utf-8') as f:
                            f.writelines(lines[:expected_lines])
                    else:
                        with open(shard_path, 'w', encoding='utf-8') as f:
                            f.writelines(lines[:expected_lines])
                            
            except Exception as e:
                print(f"   ⚠️  截断分片 {shard_file} 失败: {str(e)}")
    
    def _get_shard_filename(self, shard_idx: int) -> str:
        """获取分片文件名"""
        if self.compress:
            return f"{self.output_base}_part{shard_idx:04d}.jsonl.gz"
        else:
            return f"{self.output_base}_part{shard_idx:04d}.jsonl"
    
    def _open_shard_file(self, shard_path: str):
        """打开分片文件"""
        if self._current_file is not None:
            self._current_file.close()
        
        self._current_shard_path = shard_path
        
        if self.compress:
            self._current_file = gzip.open(shard_path, 'at', encoding='utf-8')
        else:
            self._current_file = open(shard_path, 'a', encoding='utf-8')
    
    def write_record(self, protein_id: str, data: Dict) -> bool:
        """
        写入单条记录
        
        Args:
            protein_id: 蛋白质 ID
            data: 要写入的数据
            
        Returns:
            是否成功写入
        """
        try:
            # 检查是否需要切换到新分片
            if self.records_in_current_shard >= self.chunk_size:
                if self._current_file is not None:
                    self._current_file.close()
                    self._current_file = None
                self.current_shard += 1
                self.records_in_current_shard = 0
            
            # 确定当前分片文件路径
            shard_filename = self._get_shard_filename(self.current_shard)
            shard_path = os.path.join(self.shards_dir, shard_filename)
            
            # 如果分片文件变化，打开新文件
            if shard_path != self._current_shard_path:
                self._open_shard_file(shard_path)
                
                # 记录分片文件
                if shard_filename not in self.shard_files:
                    self.shard_files.append(shard_filename)
            
            # 记录文件位置（用于索引）
            file_offset = self._current_file.tell() if hasattr(self._current_file, 'tell') else -1
            
            # 写入数据（使用 DecimalEncoder 处理 ijson 解析产生的 Decimal 类型）
            if self.debug_mode:
                json_str = json.dumps(data, indent=2, ensure_ascii=False, cls=DecimalEncoder)
                self._current_file.write(json_str + '\n\n')
            else:
                self._current_file.write(json.dumps(data, ensure_ascii=False, cls=DecimalEncoder) + '\n')
            
            # 更新计数
            self.records_in_current_shard += 1
            self.total_records += 1
            
            # 记录索引条目
            if self.create_index:
                self.index_entries.append({
                    'protein_id': protein_id,
                    'shard_file': shard_filename,
                    'shard_idx': self.current_shard,
                    'record_idx': self.total_records - 1,
                    'offset': file_offset if not self.compress else -1
                })
            
            # 确保数据被刷新到磁盘
            self._current_file.flush()
            
            return True
            
        except Exception as e:
            # 始终打印错误信息，不仅仅在 debug_mode 下
            print(f"      ⚠️  写入蛋白质 {protein_id} 失败: {str(e)}")
            import traceback
            traceback.print_exc()
            return False
    
    def write_index(self, index_file: str):
        """写入索引文件"""
        if not self.create_index or not self.index_entries:
            return
        
        try:
            with open(index_file, 'a', encoding='utf-8') as idx_f:
                for entry in self.index_entries:
                    idx_f.write(json.dumps(entry, ensure_ascii=False) + '\n')
            self.index_entries = []  # 清空已写入的索引
        except Exception as e:
            print(f"      ⚠️  写入索引文件失败: {str(e)}")
    
    def close(self):
        """关闭当前文件"""
        if self._current_file is not None:
            self._current_file.close()
            self._current_file = None


class MetadataGenerator:
    """元数据生成器"""
    
    @staticmethod
    def generate(metadata_file: str, input_file: str,
                output_dir: str, shards_dir: str, index_file: Optional[str],
                shard_tracker: Dict, total_proteins: int,
                batch_stats: Dict, step_times: Dict,
                start_timestamp: str, end_timestamp: str,
                total_time: float, config: Optional[Dict] = None):
        """
        生成元数据文件
        
        Args:
            metadata_file: 元数据文件路径
            input_file: 输入文件路径
            output_dir: 输出目录
            shards_dir: 分片目录
            index_file: 索引文件路径
            shard_tracker: 分片跟踪器状态
            total_proteins: 总蛋白质数
            batch_stats: 批次统计
            step_times: 步骤耗时
            start_timestamp: 开始时间戳
            end_timestamp: 结束时间戳
            total_time: 总耗时
            config: 配置信息
        """
        print(f"\n📋 生成元数据文件...")
        
        # 统计分片文件信息
        shard_files_info = []
        shard_files = shard_tracker.get('shard_files', [])
        
        for shard_filename in shard_files:
            shard_path = os.path.join(shards_dir, shard_filename)
            if os.path.exists(shard_path):
                file_size = os.path.getsize(shard_path)
                shard_files_info.append({
                    'filename': shard_filename,
                    'path': shard_path,
                    'size_bytes': file_size,
                    'size_human': format_file_size(file_size)
                })
        
        # 计算总大小
        total_size = sum(f['size_bytes'] for f in shard_files_info)
        
        metadata = {
            'version': '1.0',
            'generated_at': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
            
            'input': {
                'file': input_file,
                'total_proteins': total_proteins
            },
            
            'output': {
                'directory': output_dir,
                'shards_directory': shards_dir,
                'index_file': index_file,
                'compressed': shard_tracker.get('compress', False),
                'total_shards': len(shard_files_info),
                'total_records': shard_tracker.get('total_records', 0),
                'total_size_bytes': total_size,
                'total_size_human': format_file_size(total_size),
                'shard_files': shard_files_info
            },
            
            'processing': {
                'start_time': start_timestamp,
                'end_time': end_timestamp,
                'total_time_seconds': total_time,
                'total_time_human': format_duration(total_time),
                'total_batches': batch_stats.get('total_batches', 0),
                'completed_batches': batch_stats.get('completed_batches', 0)
            },
            
            'statistics': {
                'llm_completed': batch_stats.get('llm_completed', 0),
                'llm_failed': batch_stats.get('llm_failed', 0),
                'success_rate': batch_stats.get('llm_completed', 0) / total_proteins if total_proteins > 0 else 0,
                'pdb_stats': batch_stats.get('pdb_stats', {})
            }
        }
        
        # 添加配置信息
        if config:
            metadata['configuration'] = config
        
        try:
            with open(metadata_file, 'w', encoding='utf-8') as f:
                json.dump(metadata, f, indent=2, ensure_ascii=False)
            print(f"   ✓ 元数据文件已生成: {metadata_file}")
        except Exception as e:
            print(f"   ⚠️  生成元数据文件失败: {str(e)}")


class OutputFormatter:
    """输出格式化器"""
    
    @staticmethod
    def format_coke_entry(raw_entry: Dict, llm_answer: str,
                         structured_data: Dict, tool_data: Dict = None,
                         prompts: Dict = None, skip_tool_result: bool = False) -> Dict:
        """
        格式化 SeqStudio 输出条目
        
        Args:
            raw_entry: 原始 UniProt 条目
            llm_answer: LLM 答案
            structured_data: 结构化预测数据
            tool_data: 工具收集的原始数据（用于追溯来源）
            prompts: 两轮对话的prompt信息，包含：
                - round1_prompt: 第一轮的prompt
                - round1_answer: 第一轮的答案
                - round2_messages: 第二轮的完整messages列表
            skip_tool_result: 是否跳过保存 toolResult 字段（消融实验使用）
            
        Returns:
            格式化后的条目
        """
        entry = copy.deepcopy(raw_entry)
        
        entry['seqStudioComments'] = {
            'version': '1.0',
            'generatedAt': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
            'predictions': structured_data
        }
        entry['seqStudioSummary'] = llm_answer
        
        # 保存工具收集的原始数据（用于追溯来源）
        # 消融实验中不保存 toolResult 字段，因为工具数据已经根据实验配置过滤，不需要完整数据
        if tool_data and not skip_tool_result:
            entry['toolResult'] = tool_data
        
        # 保存两轮对话的prompt信息（消融实验专用）
        if prompts:
            entry['seqStudioPrompts'] = prompts
        
        return entry


def print_final_summary(total_time: float, step_times: Dict, 
                       step_stats: Dict, total_proteins: int,
                       output_path: str, debug_dir: Optional[str],
                       start_time: str, end_time: str,
                       debug_mode: bool = False):
    """打印最终执行统计摘要"""
    print("\n" + "═" * 80)
    print("📊 Pipeline 执行统计摘要")
    print("═" * 80)
    
    # 基本信息
    print(f"\n📋 基本信息:")
    print(f"   开始时间: {start_time}")
    print(f"   结束时间: {end_time}")
    print(f"   处理蛋白质数: {total_proteins}")
    print(f"   输出文件: {output_path}")
    
    # 各步骤耗时
    print(f"\n⏱️  各步骤耗时:")
    print(f"   {'步骤名称':<25s} {'耗时':>12s} {'占比':>8s}")
    print(f"   {'-' * 50}")
    
    main_steps = [
        ('解析UniProt JSON', '解析UniProt JSON'),
        ('提取UniProt注释', '提取UniProt注释'),
        ('创建FASTA文件', '创建FASTA文件'),
        ('工具分析总计', '工具分析总计'),
        ('整合GO信息', '整合GO信息'),
        ('LLM第一轮', 'LLM第一轮'),
        ('LLM第二轮与输出', 'LLM第二轮与输出'),
    ]
    
    for display_name, key in main_steps:
        if key in step_times:
            step_time = step_times[key]
            percentage = (step_time / total_time * 100) if total_time > 0 else 0
            time_str = format_duration(step_time)
            print(f"   {display_name:<25s} {time_str:>12s} {percentage:>7.1f}%")
    
    print(f"   {'-' * 50}")
    print(f"   {'总计':<25s} {format_duration(total_time):>12s} {'100.0':>7s}%")
    
    # 工具分析子步骤
    tool_steps = ['TMHMM预测', '下载PDB文件', 'BLAST分析', 'Foldseek分析', 'InterProScan分析']
    has_tool_detail = any(s in step_times for s in tool_steps)
    
    if has_tool_detail:
        print(f"\n   📊 工具分析详情:")
        for step in tool_steps:
            if step in step_times:
                step_time = step_times[step]
                time_str = format_duration(step_time)
                print(f"      - {step:<20s}: {time_str}")
    
    # 处理统计
    print(f"\n📈 处理统计:")
    if 'PDB下载' in step_stats:
        pdb = step_stats['PDB下载']
        print(f"   PDB 文件: 下载 {pdb.get('downloaded', 0)} | 已存在 {pdb.get('skipped', 0)} | 失败 {pdb.get('failed', 0)}")
    
    if '输出' in step_stats:
        out = step_stats['输出']
        print(f"   LLM 处理: 成功 {out.get('llm_completed', 0)}/{out.get('total', 0)}")
        if out.get('llm_failed', 0) > 0:
            print(f"   ⚠️  LLM 失败: {out.get('llm_failed', 0)}")
    
    # 性能指标
    if total_time > 0 and total_proteins > 0:
        avg_time = total_time / total_proteins
        proteins_per_min = total_proteins / (total_time / 60)
        print(f"\n🚀 性能指标:")
        print(f"   平均处理时间: {avg_time:.2f} 秒/蛋白质")
        print(f"   处理速度: {proteins_per_min:.1f} 蛋白质/分钟")
    
    # 调试信息
    if debug_dir and debug_mode:
        print(f"\n🐛 调试信息:")
        print(f"   调试目录: {debug_dir}")
    
    # 总运行时间（突出显示）
    hours, remainder = divmod(total_time, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours > 0:
        time_str = f"{int(hours)}小时 {int(minutes)}分钟 {seconds:.1f}秒"
    elif minutes > 0:
        time_str = f"{int(minutes)}分钟 {seconds:.1f}秒"
    else:
        time_str = f"{seconds:.1f}秒"
    
    print("\n" + "═" * 80)
    print("✅ Pipeline 运行完成!")
    print(f"🕐 开始时间: {start_time}")
    print(f"🕐 结束时间: {end_time}")
    print(f"⏱️  总运行时间: {time_str} ({total_time:.2f} 秒)")
    print("═" * 80 + "\n")


