"""
UniProt JSON 解析模块

负责解析 UniProt JSON.gz 文件，支持流式解析和批处理
"""

import os
import json
import gzip
from typing import Dict, Tuple, Iterator, Optional

# 尝试导入 ijson 用于流式解析（可选依赖）
try:
    import ijson  # type: ignore
    HAS_IJSON = True
except ImportError:
    HAS_IJSON = False


class UniProtParser:
    """UniProt JSON 解析器"""
    
    def __init__(self):
        """初始化解析器"""
        self.has_ijson = HAS_IJSON
    
    def count_entries(self, json_gz_path: str) -> int:
        """
        快速统计 UniProt JSON.gz 文件中的条目数量（不加载完整数据）
        
        Args:
            json_gz_path: UniProt JSON.gz 文件路径
            
        Returns:
            条目总数
        """
        if self.has_ijson:
            # 使用 ijson 流式解析，只计数
            count = 0
            with gzip.open(json_gz_path, 'rb') as f:
                parser = ijson.items(f, 'results.item')
                for _ in parser:
                    count += 1
            return count
        else:
            # 回退方案：需要加载文件，但只计算数量
            with gzip.open(json_gz_path, 'rt', encoding='utf-8') as f:
                data = json.load(f)
                if 'results' in data:
                    return len(data['results'])
                else:
                    return 1 if isinstance(data, dict) else len(data) if isinstance(data, list) else 1
    
    def create_batch_iterator(self, json_gz_path: str, batch_size: int, 
                               skip_records: int = 0) -> Iterator[Tuple[int, Dict[str, str], Dict[str, dict]]]:
        """
        创建 UniProt JSON.gz 文件的批次迭代器（流式读取，边读边处理）
        
        Args:
            json_gz_path: UniProt JSON.gz 文件路径
            batch_size: 批次大小
            skip_records: 跳过的记录数（用于断点续传）
            
        Yields:
            (批次索引, 序列字典, 原始条目字典)
            - 批次索引: 从0开始的批次编号
            - 序列字典: {protein_id: sequence}
            - 原始条目字典: {protein_id: 完整的 UniProt JSON 条目}
        """
        batch_idx = 0
        sequences = {}
        raw_entries = {}
        record_count = 0  # 已处理的记录数（用于跳过）
        
        if self.has_ijson:
            # 使用 ijson 流式解析
            with gzip.open(json_gz_path, 'rb') as f:
                parser = ijson.items(f, 'results.item')
                for entry in parser:
                    # 跳过已处理的记录
                    if record_count < skip_records:
                        record_count += 1
                        continue
                    
                    protein_id = entry.get('primaryAccession')
                    sequence = entry.get('sequence', {}).get('value')
                    
                    if protein_id and sequence:
                        sequences[protein_id] = sequence
                        raw_entries[protein_id] = entry
                    
                    record_count += 1
                    
                    # 当达到批次大小时，返回当前批次
                    if len(sequences) >= batch_size:
                        yield batch_idx, sequences, raw_entries
                        batch_idx += 1
                        sequences = {}
                        raw_entries = {}
                
                # 返回最后一个不完整的批次（如果有）
                if sequences:
                    yield batch_idx, sequences, raw_entries
        else:
            # 回退方案：需要先加载文件
            with gzip.open(json_gz_path, 'rt', encoding='utf-8') as f:
                data = json.load(f)
                
                if 'results' in data:
                    entries = data['results']
                else:
                    entries = [data] if isinstance(data, dict) else data
                
                # 跳过已处理的记录
                entries = entries[skip_records:]
                
                # 按批次返回
                for start_idx in range(0, len(entries), batch_size):
                    batch_entries = entries[start_idx:start_idx + batch_size]
                    sequences = {}
                    raw_entries = {}
                    
                    for entry in batch_entries:
                        protein_id = entry.get('primaryAccession')
                        sequence = entry.get('sequence', {}).get('value')
                        
                        if protein_id and sequence:
                            sequences[protein_id] = sequence
                            raw_entries[protein_id] = entry
                    
                    if sequences:
                        yield batch_idx, sequences, raw_entries
                        batch_idx += 1
    
    def parse_batch(self, json_gz_path: str, start_idx: int, batch_size: int) -> Tuple[Dict[str, str], Dict[str, dict]]:
        """
        流式解析 UniProt JSON.gz 文件的一个批次（内存友好，兼容旧接口）
        
        Args:
            json_gz_path: UniProt JSON.gz 文件路径
            start_idx: 起始索引
            batch_size: 批次大小
            
        Returns:
            (序列字典, 原始条目字典)
            - 序列字典: {protein_id: sequence}
            - 原始条目字典: {protein_id: 完整的 UniProt JSON 条目}
        """
        sequences = {}
        raw_entries = {}
        
        if self.has_ijson:
            # 使用 ijson 流式解析
            count = 0
            with gzip.open(json_gz_path, 'rb') as f:
                parser = ijson.items(f, 'results.item')
                for entry in parser:
                    if count < start_idx:
                        count += 1
                        continue
                    if count >= start_idx + batch_size:
                        break
                    
                    protein_id = entry.get('primaryAccession')
                    sequence = entry.get('sequence', {}).get('value')
                    
                    if protein_id and sequence:
                        sequences[protein_id] = sequence
                        raw_entries[protein_id] = entry
                    
                    count += 1
        else:
            # 回退方案：加载整个文件（对于小文件）
            with gzip.open(json_gz_path, 'rt', encoding='utf-8') as f:
                data = json.load(f)
                
                if 'results' in data:
                    entries = data['results']
                else:
                    entries = [data] if isinstance(data, dict) else data
                
                # 只处理当前批次
                batch_entries = entries[start_idx:start_idx + batch_size]
                
                for entry in batch_entries:
                    protein_id = entry.get('primaryAccession')
                    sequence = entry.get('sequence', {}).get('value')
                    
                    if protein_id and sequence:
                        sequences[protein_id] = sequence
                        raw_entries[protein_id] = entry
        
        return sequences, raw_entries

    def parse_all(self, json_gz_path: str) -> Tuple[Dict[str, str], Dict[str, dict]]:
        """
        解析 UniProt JSON.gz 文件（兼容旧接口，但会警告内存使用）
        
        Args:
            json_gz_path: UniProt JSON.gz 文件路径
            
        Returns:
            (序列字典, 原始条目字典)
            - 序列字典: {protein_id: sequence}
            - 原始条目字典: {protein_id: 完整的 UniProt JSON 条目}
        """
        print(f"⚠️  警告: 使用一次性加载模式解析 JSON 文件（内存占用较大）")
        print(f"   建议使用批处理模式以避免内存问题")
        
        sequences = {}
        raw_entries = {}
        
        with gzip.open(json_gz_path, 'rt', encoding='utf-8') as f:
            data = json.load(f)
            
            if 'results' in data:
                entries = data['results']
            else:
                entries = [data] if isinstance(data, dict) else data
            
            for entry in entries:
                protein_id = entry.get('primaryAccession')
                sequence = entry.get('sequence', {}).get('value')
                
                if protein_id and sequence:
                    sequences[protein_id] = sequence
                    raw_entries[protein_id] = entry
        
        print(f"成功解析 {len(sequences)} 个蛋白质序列")
        return sequences, raw_entries


def create_temp_fasta(sequences: Dict[str, str], temp_dir: str) -> str:
    """
    创建临时 FASTA 文件
    
    Args:
        sequences: 序列字典
        temp_dir: 临时目录
        
    Returns:
        FASTA 文件路径
    """
    os.makedirs(temp_dir, exist_ok=True)
    fasta_path = os.path.join(temp_dir, "sequences.fasta")
    
    with open(fasta_path, 'w') as f:
        for protein_id, sequence in sequences.items():
            f.write(f">{protein_id}\n{sequence}\n")
    
    print(f"创建临时 FASTA 文件: {fasta_path}")
    return fasta_path


