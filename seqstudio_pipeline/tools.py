"""
生物信息学工具运行模块

包含 BLAST, Foldseek, TMHMM, InterProScan 等工具的运行逻辑
"""

import os
import json
import subprocess
import glob
import shutil
import concurrent.futures
from typing import Dict, List, Optional

from Bio.Blast.Applications import NcbiblastpCommandline


def _run_single_blast_worker(subset_sequences: List[tuple], process_idx: int, 
                             temp_dir: str, blast_db: str, evalue: float, threads: int) -> Dict:
    """
    运行单个 BLAST 进程的辅助函数（模块级别，可被 pickle 序列化）
    
    Args:
        subset_sequences: 子批次的序列列表 [(protein_id, sequence), ...]
        process_idx: 进程索引
        temp_dir: 临时目录
        blast_db: BLAST 数据库名称
        evalue: E-value 阈值
        threads: 线程数
        
    Returns:
        子批次的 BLAST 结果字典
    """
    from utils.utils import extract_blast_metrics, get_seqnid
    
    # 创建子 FASTA 文件
    sub_fasta = os.path.join(temp_dir, f"blast_input_{process_idx}.fasta")
    with open(sub_fasta, 'w') as f:
        for protein_id, sequence in subset_sequences:
            f.write(f">{protein_id}\n{sequence}\n")
    
    # 运行 BLAST
    sub_xml = os.path.join(temp_dir, f"blast_results_{process_idx}.xml")
    blast_cmd = NcbiblastpCommandline(
        query=sub_fasta,
        db=blast_db,
        out=sub_xml,
        outfmt=5,  # XML format
        evalue=evalue,
        num_threads=threads
    )
    blast_cmd()
    
    # 提取结果
    blast_results = extract_blast_metrics(sub_xml)
    sub_seq_dict = get_seqnid(sub_fasta)
    
    # 构建结果字典
    sub_blast_info = {}
    for uid, info in blast_results.items():
        sub_blast_info[uid] = {"sequence": sub_seq_dict[uid], "blast_results": info}
    
    return sub_blast_info


class BLASTRunner:
    """BLAST 分析运行器"""
    
    # BLAST 并行优化参数
    MIN_THREADS_PER_PROCESS = 32  # 每个进程最少线程数，低于此值效率很差
    MIN_SEQUENCES_FOR_PARALLEL = 256  # 序列数超过此值才启用多进程
    
    def __init__(self, database: str = "uniprot_swissprot", 
                 expect_value: float = 0.01,
                 num_threads: int = 256,
                 parallel_processes: int = 4,
                 min_parallel_sequences: int = 256,
                 debug_mode: bool = False,
                 debug_dir: Optional[str] = None):
        """
        初始化 BLAST 运行器
        
        Args:
            database: BLAST 数据库名称
            expect_value: E-value 阈值
            num_threads: 总线程数
            parallel_processes: 最大并行进程数（实际会根据线程数自动调整）
            min_parallel_sequences: 启用多进程的最小序列数
            debug_mode: 是否启用调试模式
            debug_dir: 调试输出目录
        """
        self.database = database
        self.expect_value = expect_value
        self.num_threads = num_threads
        self.min_parallel_sequences = max(min_parallel_sequences, self.MIN_SEQUENCES_FOR_PARALLEL)
        self.debug_mode = debug_mode
        self.debug_dir = debug_dir
        
        # 智能计算最优并行进程数：确保每个进程至少有 MIN_THREADS_PER_PROCESS 个线程
        max_processes_by_threads = max(1, num_threads // self.MIN_THREADS_PER_PROCESS)
        self.parallel_processes = min(parallel_processes, max_processes_by_threads)
        
        # 计算实际每进程线程数
        self.threads_per_process = max(self.MIN_THREADS_PER_PROCESS, num_threads // self.parallel_processes)
    
    def run(self, fasta_path: str, temp_dir: str) -> Dict:
        """
        运行 BLAST 分析（支持并行多进程）
        
        并行策略优化：
        - 序列数 <= min_parallel_sequences 时使用单进程（BLAST 单进程多线程效率最高）
        - 大量序列时才启用多进程，且确保每进程至少 32 线程
        """
        from utils.utils import extract_blast_metrics, get_seqnid
        
        # 读取 FASTA 文件，获取所有序列
        seq_dict = get_seqnid(fasta_path)
        sequences_list = list(seq_dict.items())
        total_sequences = len(sequences_list)
        
        # 优化：序列数较少时使用单进程模式（BLAST 单进程多线程效率更高）
        if total_sequences <= self.min_parallel_sequences or self.parallel_processes <= 1:
            print(f"运行 BLAST 分析（单进程模式，{total_sequences} 个序列，{self.num_threads} 线程）...")
            blast_xml = os.path.join(temp_dir, "blast_results.xml")
            
            blast_cmd = NcbiblastpCommandline(
                query=fasta_path,
                db=self.database,
                out=blast_xml,
                outfmt=5,  # XML format
                evalue=self.expect_value,
                num_threads=self.num_threads
            )
            blast_cmd()
            
            # 提取 BLAST 结果
            blast_results = extract_blast_metrics(blast_xml)
            
            blast_info = {}
            for uid, info in blast_results.items():
                blast_info[uid] = {"sequence": seq_dict[uid], "blast_results": info}
            
            # 保存调试输出
            if self.debug_mode and self.debug_dir:
                debug_blast_dir = os.path.join(self.debug_dir, "blast")
                os.makedirs(debug_blast_dir, exist_ok=True)
                debug_blast_xml = os.path.join(debug_blast_dir, "blast_results.xml")
                shutil.copy2(blast_xml, debug_blast_xml)
                debug_blast_json = os.path.join(debug_blast_dir, "blast_results.json")
                with open(debug_blast_json, 'w') as f:
                    json.dump(blast_info, f, indent=2, ensure_ascii=False)
            
            print(f"BLAST 分析完成: {len(blast_info)} 个蛋白质")
            return blast_info
        
        # 并行多进程模式（大量序列时）
        # 使用预计算的优化参数
        actual_processes = self.parallel_processes
        threads_per_process = self.threads_per_process
        
        print(f"运行 BLAST 分析（并行模式: {actual_processes} 进程 × {threads_per_process} 线程/进程, {total_sequences} 个序列）...")
        
        # 计算每个子批次的序列数
        sequences_per_process = (total_sequences + actual_processes - 1) // actual_processes
        
        # 并行运行多个 BLAST 进程
        all_blast_info = {}
        
        with concurrent.futures.ProcessPoolExecutor(max_workers=actual_processes) as executor:
            futures = []
            total_jobs = 0
            for i in range(0, total_sequences, sequences_per_process):
                subset = sequences_list[i:i + sequences_per_process]
                process_idx = i // sequences_per_process
                futures.append(executor.submit(
                    _run_single_blast_worker,
                    subset, 
                    process_idx,
                    temp_dir,
                    self.database,
                    self.expect_value,
                    threads_per_process
                ))
                total_jobs += 1
            
            # 收集结果，带进度输出避免超时检测
            completed_jobs = 0
            import time
            last_print_time = time.time()
            
            for future in concurrent.futures.as_completed(futures):
                completed_jobs += 1
                try:
                    sub_blast_info = future.result()
                    all_blast_info.update(sub_blast_info)
                    # 每完成一个任务或每 60 秒输出进度
                    current_time = time.time()
                    if current_time - last_print_time >= 60 or completed_jobs == total_jobs:
                        print(f"      BLAST 进度: {completed_jobs}/{total_jobs} 个子任务完成, 已处理 {len(all_blast_info)} 个序列", flush=True)
                        last_print_time = current_time
                except Exception as e:
                    print(f"      ⚠️  BLAST 子进程失败: {str(e)}", flush=True)
        
        # 保存调试输出
        if self.debug_mode and self.debug_dir:
            debug_blast_dir = os.path.join(self.debug_dir, "blast")
            os.makedirs(debug_blast_dir, exist_ok=True)
            debug_blast_json = os.path.join(debug_blast_dir, "blast_results.json")
            with open(debug_blast_json, 'w') as f:
                json.dump(all_blast_info, f, indent=2, ensure_ascii=False)
        
        print(f"BLAST 分析完成: {len(all_blast_info)} 个蛋白质 (并行 {actual_processes} 进程 × {threads_per_process} 线程)")
        return all_blast_info


class FoldseekRunner:
    """Foldseek 结构比对运行器"""
    
    def __init__(self, database: str = "foldseek_db/sp",
                 expect_value: float = 0.01,
                 num_threads: int = 64,
                 debug_mode: bool = False,
                 debug_dir: Optional[str] = None):
        """
        初始化 Foldseek 运行器
        
        Args:
            database: Foldseek 数据库路径
            expect_value: E-value 阈值
            num_threads: 线程数
            debug_mode: 是否启用调试模式
            debug_dir: 调试输出目录
        """
        self.database = database
        self.expect_value = expect_value
        self.num_threads = num_threads
        self.debug_mode = debug_mode
        self.debug_dir = debug_dir
    
    def run(self, pdb_dir: str, temp_dir: str, protein_ids: List[str] = None) -> Dict:
        """
        运行 Foldseek 分析
        
        Args:
            pdb_dir: 全局 PDB 文件目录
            temp_dir: 临时目录
            protein_ids: 当前批次需要分析的蛋白质 ID 列表（如果为 None，分析整个目录）
            
        Returns:
            Foldseek 分析结果字典
        """
        if not pdb_dir or not os.path.isdir(pdb_dir):
            print("警告: PDB 目录不存在，跳过 Foldseek 分析")
            return {}
        
        print("运行 Foldseek 分析...")
        try:
            from tools.foldseek import run_foldseek_analysis
            
            # 如果指定了 protein_ids，创建一个临时目录，只包含当前批次的 PDB 文件
            if protein_ids:
                batch_pdb_dir = os.path.join(temp_dir, "batch_pdb")
                
                # 清理已存在的 batch_pdb 目录（避免旧数据/断开的符号链接干扰）
                if os.path.exists(batch_pdb_dir):
                    shutil.rmtree(batch_pdb_dir)
                os.makedirs(batch_pdb_dir, exist_ok=True)
                
                # AlphaFold 版本列表
                af_versions = ['v6', 'v5', 'v4', 'v3', 'v2']
                
                linked_count = 0
                for protein_id in protein_ids:
                    # 查找该蛋白质的 PDB 文件（尝试不同版本）
                    # 支持分层目录结构（pdb_dir/bucket/filename）和扁平目录（pdb_dir/filename）
                    bucket = protein_id[:2] if len(protein_id) >= 2 else protein_id
                    src_path = None
                    pdb_filename = None
                    
                    for version in af_versions:
                        pdb_filename = f"AF-{protein_id}-F1-model_{version}.pdb"
                        # 优先检查分层目录
                        hierarchical_path = os.path.join(pdb_dir, bucket, pdb_filename)
                        flat_path = os.path.join(pdb_dir, pdb_filename)
                        
                        if os.path.exists(hierarchical_path):
                            src_path = hierarchical_path
                            break
                        elif os.path.exists(flat_path):
                            src_path = flat_path
                            break
                    
                    if src_path and pdb_filename:
                        dst_path = os.path.join(batch_pdb_dir, pdb_filename)
                        try:
                            # 使用绝对路径创建符号链接，避免路径解析问题
                            abs_src_path = os.path.abspath(src_path)
                            os.symlink(abs_src_path, dst_path)
                            linked_count += 1
                        except OSError:
                            # 如果符号链接失败，复制文件
                            shutil.copy2(src_path, dst_path)
                            linked_count += 1
                
                print(f"   创建批次 PDB 目录: {linked_count}/{len(protein_ids)} 个文件")
                
                if linked_count == 0:
                    print("警告: 没有找到当前批次的 PDB 文件，跳过 Foldseek 分析")
                    return {}
                
                # 使用批次 PDB 目录进行分析
                analysis_pdb_dir = batch_pdb_dir
            else:
                # 如果没有指定 protein_ids，分析整个目录（向后兼容）
                analysis_pdb_dir = pdb_dir
            
            foldseek_output = os.path.join(temp_dir, "foldseek_results.m8")
            
            foldseek_info = run_foldseek_analysis(
                pdb_file=analysis_pdb_dir,
                database=self.database,
                evalue=self.expect_value,
                num_threads=self.num_threads,
                output_file=foldseek_output,
                temp_dir=os.path.join(temp_dir, "foldseek_tmp")
            )
            
            # 将结果中的 PDB 文件名映射回蛋白质 ID
            # Foldseek 输出的 query_id 格式为 "AF-{protein_id}-F1-model_{version}"
            normalized_info = {}
            for query_id, data in foldseek_info.items():
                # 从 "AF-P12345-F1-model_v6" 提取 "P12345"
                if query_id.startswith("AF-") and "-F1-model_" in query_id:
                    protein_id = query_id.split("-F1-model_")[0].replace("AF-", "")
                    normalized_info[protein_id] = data
                else:
                    normalized_info[query_id] = data
            
            print(f"Foldseek 分析完成: {len(normalized_info)} 个蛋白质")
            
            # 保存调试输出
            if self.debug_mode and self.debug_dir:
                debug_foldseek_dir = os.path.join(self.debug_dir, "foldseek")
                os.makedirs(debug_foldseek_dir, exist_ok=True)
                debug_foldseek_output = os.path.join(debug_foldseek_dir, "foldseek_results.m8")
                if os.path.exists(foldseek_output):
                    shutil.copy2(foldseek_output, debug_foldseek_output)
                debug_foldseek_json = os.path.join(debug_foldseek_dir, "foldseek_results.json")
                with open(debug_foldseek_json, 'w') as f:
                    json.dump(normalized_info, f, indent=2, ensure_ascii=False)
            
            return normalized_info
        except Exception as e:
            print(f"警告: Foldseek 分析失败: {str(e)}")
            return {}


def _run_single_tmhmm_worker(args: tuple) -> Dict[str, str]:
    """
    运行单个 TMHMM 进程的辅助函数（模块级别，可被 pickle 序列化）
    
    Args:
        args: (subset_sequences, process_idx, temp_dir, tmhmm_path) 元组
        
    Returns:
        子批次的 TMHMM 结果字典
    """
    subset_sequences, process_idx, temp_dir, tmhmm_path = args
    
    sub_results = {}
    
    # 创建子 FASTA 文件
    sub_fasta = os.path.join(temp_dir, f"tmhmm_input_{process_idx}.fasta")
    with open(sub_fasta, 'w') as f:
        for protein_id, sequence in subset_sequences:
            f.write(f">{protein_id}\n{sequence}\n")
    
    # 运行 TMHMM
    sub_output = os.path.join(temp_dir, f"tmhmm_output_{process_idx}.txt")
    try:
        cmd = f"{tmhmm_path} -noplot {sub_fasta} > {sub_output} 2>&1"
        subprocess.run(cmd, shell=True, check=True, timeout=600)  # 10分钟超时
        
        # 解析 TMHMM 输出
        if os.path.exists(sub_output):
            with open(sub_output, 'r') as f:
                current_id = None
                current_result = []
                
                for line in f:
                    line = line.strip()
                    if line.startswith('#'):
                        if current_id and current_result:
                            sub_results[current_id] = '\n'.join(current_result)
                        parts = line.split()
                        if len(parts) > 1:
                            current_id = parts[1]
                        else:
                            current_id = None
                        current_result = [line]
                    elif current_id:
                        current_result.append(line)
                
                if current_id and current_result:
                    sub_results[current_id] = '\n'.join(current_result)
        
        # 清理子进程的临时文件夹
        temp_folders = glob.glob(os.path.join(temp_dir, f"@TMHMM_*"))
        for folder in temp_folders:
            try:
                if os.path.isdir(folder):
                    shutil.rmtree(folder)
            except:
                pass
                
    except subprocess.TimeoutExpired:
        # 超时，为该批次的蛋白质创建空结果
        for protein_id, _ in subset_sequences:
            sub_results[protein_id] = "TMHMM prediction timeout"
    except Exception as e:
        # 其他错误，为该批次的蛋白质创建空结果
        for protein_id, _ in subset_sequences:
            sub_results[protein_id] = f"TMHMM prediction failed: {str(e)}"
    
    return sub_results


class TMHMMRunner:
    """TMHMM 跨膜螺旋预测运行器（支持并行处理）"""
    
    def __init__(self, tmhmm_path: str = "tmhmm",
                 parallel_processes: int = 16,
                 debug_mode: bool = False,
                 debug_dir: Optional[str] = None):
        """
        初始化 TMHMM 运行器
        
        Args:
            tmhmm_path: TMHMM 可执行文件路径
            parallel_processes: 并行进程数
            debug_mode: 是否启用调试模式
            debug_dir: 调试输出目录
        """
        self.tmhmm_path = tmhmm_path
        self.parallel_processes = parallel_processes
        self.debug_mode = debug_mode
        self.debug_dir = debug_dir
    
    def run(self, sequences: Dict[str, str], temp_dir: str) -> Dict[str, str]:
        """
        运行 TMHMM 跨膜螺旋预测（支持并行处理）
        
        Args:
            sequences: 序列字典
            temp_dir: 临时目录
            
        Returns:
            TMHMM 预测结果字典 {protein_id: tmhmm_result_text}
        """
        total_sequences = len(sequences)
        
        # 如果序列数较少或只使用单进程，使用串行方式
        if total_sequences <= 10 or self.parallel_processes <= 1:
            return self._run_single(sequences, temp_dir)
        
        # 并行处理
        return self._run_parallel(sequences, temp_dir)
    
    def _run_single(self, sequences: Dict[str, str], temp_dir: str) -> Dict[str, str]:
        """串行运行 TMHMM（原有逻辑）"""
        print("正在运行 TMHMM 跨膜螺旋预测（单进程模式）...")
        
        tmhmm_results = {}
        
        # 创建临时 FASTA 文件
        fasta_path = os.path.join(temp_dir, "tmhmm_input.fasta")
        with open(fasta_path, 'w') as f:
            for protein_id, sequence in sequences.items():
                f.write(f">{protein_id}\n{sequence}\n")
        
        # 运行 TMHMM（使用 -noplot 参数抑制绘图输出）
        output_path = os.path.join(temp_dir, "tmhmm_output.txt")
        try:
            # 使用 -noplot 参数，避免生成绘图文件
            cmd = f"{self.tmhmm_path} -noplot {fasta_path} > {output_path} 2>&1"
            subprocess.run(cmd, shell=True, check=True)
            
            # 解析 TMHMM 输出
            with open(output_path, 'r') as f:
                current_id = None
                current_result = []
                
                for line in f:
                    line = line.strip()
                    if line.startswith('#'):
                        if current_id and current_result:
                            tmhmm_results[current_id] = '\n'.join(current_result)
                        # 提取蛋白质ID（从注释行中，更健壮的方式）
                        parts = line.split()
                        if len(parts) > 1:
                            current_id = parts[1]
                        else:
                            current_id = None
                        current_result = [line]
                    elif current_id:
                        current_result.append(line)
                
                # 处理最后一个条目
                if current_id and current_result:
                    tmhmm_results[current_id] = '\n'.join(current_result)
            
            # 清理可能生成的临时文件夹
            fasta_dir = os.path.dirname(fasta_path)
            temp_folders = glob.glob(os.path.join(fasta_dir, "@TMHMM_*"))
            for folder in temp_folders:
                try:
                    if os.path.isdir(folder):
                        shutil.rmtree(folder)
                        print(f"已清理临时文件夹: {folder}")
                except Exception as e:
                    print(f"警告: 清理临时文件夹失败 {folder}: {str(e)}")
            
            print(f"TMHMM 预测完成: {len(tmhmm_results)} 个蛋白质")
            
            # 保存调试输出
            if self.debug_mode and self.debug_dir:
                debug_tmhmm_dir = os.path.join(self.debug_dir, "tmhmm")
                os.makedirs(debug_tmhmm_dir, exist_ok=True)
                debug_tmhmm_output = os.path.join(debug_tmhmm_dir, "tmhmm_output.txt")
                shutil.copy2(output_path, debug_tmhmm_output)
                debug_tmhmm_json = os.path.join(debug_tmhmm_dir, "tmhmm_results.json")
                with open(debug_tmhmm_json, 'w') as f:
                    json.dump(tmhmm_results, f, indent=2, ensure_ascii=False)
            
        except Exception as e:
            print(f"TMHMM 运行失败: {str(e)}")
            print("将继续进行流程，但不包含 TMHMM 信息")
            # 为所有蛋白质创建空结果
            for protein_id in sequences.keys():
                tmhmm_results[protein_id] = "TMHMM prediction not available"
        
        return tmhmm_results
    
    def _run_parallel(self, sequences: Dict[str, str], temp_dir: str) -> Dict[str, str]:
        """并行运行 TMHMM"""
        import multiprocessing
        from multiprocessing import Pool
        import time
        
        total_sequences = len(sequences)
        print(f"正在运行 TMHMM 跨膜螺旋预测（并行模式: {self.parallel_processes} 进程, {total_sequences} 个序列）...")
        
        start_time = time.time()
        
        # 将序列转换为列表以便分割
        sequences_list = list(sequences.items())
        
        # 计算每个进程的序列数
        sequences_per_process = max(1, (total_sequences + self.parallel_processes - 1) // self.parallel_processes)
        
        # 创建 TMHMM 专用临时目录
        tmhmm_temp_dir = os.path.join(temp_dir, "tmhmm_parallel")
        os.makedirs(tmhmm_temp_dir, exist_ok=True)
        
        # 准备并行任务参数
        tasks = []
        for i in range(0, total_sequences, sequences_per_process):
            subset = sequences_list[i:i + sequences_per_process]
            process_idx = i // sequences_per_process
            tasks.append((subset, process_idx, tmhmm_temp_dir, self.tmhmm_path))
        
        actual_processes = len(tasks)
        print(f"   分配 {actual_processes} 个并行任务，每任务约 {sequences_per_process} 个序列")
        
        # 并行执行
        all_tmhmm_results = {}
        
        try:
            with Pool(processes=min(self.parallel_processes, actual_processes)) as pool:
                results = pool.map(_run_single_tmhmm_worker, tasks)
                
                # 合并结果
                for sub_results in results:
                    all_tmhmm_results.update(sub_results)
        
        except Exception as e:
            print(f"TMHMM 并行处理失败: {str(e)}")
            print("回退到串行模式...")
            return self._run_single(sequences, temp_dir)
        
        elapsed_time = time.time() - start_time
        
        # 清理并行临时目录
        try:
            shutil.rmtree(tmhmm_temp_dir)
        except:
            pass
        
        # 清理可能残留的 TMHMM 临时文件夹
        temp_folders = glob.glob(os.path.join(temp_dir, "@TMHMM_*"))
        for folder in temp_folders:
            try:
                if os.path.isdir(folder):
                    shutil.rmtree(folder)
            except:
                pass
        
        print(f"TMHMM 预测完成: {len(all_tmhmm_results)} 个蛋白质 (并行 {actual_processes} 进程, 耗时 {elapsed_time:.2f}s)")
        
        # 保存调试输出
        if self.debug_mode and self.debug_dir:
            debug_tmhmm_dir = os.path.join(self.debug_dir, "tmhmm")
            os.makedirs(debug_tmhmm_dir, exist_ok=True)
            debug_tmhmm_json = os.path.join(debug_tmhmm_dir, "tmhmm_results.json")
            with open(debug_tmhmm_json, 'w') as f:
                json.dump(all_tmhmm_results, f, indent=2, ensure_ascii=False)
        
        return all_tmhmm_results


class InterProScanRunner:
    """InterProScan 功能域分析运行器"""
    
    def __init__(self, interproscan_path: str,
                 libraries: List[str] = None,
                 debug_mode: bool = False,
                 debug_dir: Optional[str] = None):
        """
        初始化 InterProScan 运行器
        
        Args:
            interproscan_path: InterProScan 可执行文件路径
            libraries: InterProScan 库列表
            debug_mode: 是否启用调试模式
            debug_dir: 调试输出目录
        """
        self.interproscan_path = interproscan_path
        self.libraries = libraries or [
            "PFAM", "PIRSR", "PROSITE_PROFILES", "SUPERFAMILY", "PRINTS",
            "PANTHER", "CDD", "GENE3D", "NCBIFAM", "SFLM", "MOBIDB_LITE",
            "COILS", "PROSITE_PATTERNS", "FUNFAM", "SMART"
        ]
        self.debug_mode = debug_mode
        self.debug_dir = debug_dir
    
    def run_if_needed(self, fasta_path: str, pfam_info: Dict,
                      sequences: Dict, temp_dir: str,
                      run_if_no_pfam: bool = True) -> Dict:
        """如果需要，运行 InterProScan"""
        from tools.interproscan import InterproScan
        from utils.utils import extract_interproscan_metrics, rename_interproscan_keys
        
        interproscan_info = {}
        
        # 检查哪些蛋白质需要运行 InterProScan
        proteins_need_interproscan = []
        for protein_id in sequences.keys():
            if not pfam_info.get(protein_id, {}).get('pfam_ids'):
                proteins_need_interproscan.append(protein_id)
        
        if proteins_need_interproscan:
            print(f"{len(proteins_need_interproscan)} 个蛋白质没有 Pfam 注释")
            
            if run_if_no_pfam:
                print("运行 InterProScan 分析...")
                
                # 创建临时 FASTA 文件（仅包含需要分析的蛋白质）
                temp_interpro_fasta = os.path.join(temp_dir, "interproscan_input.fasta")
                with open(temp_interpro_fasta, 'w') as f:
                    for protein_id in proteins_need_interproscan:
                        f.write(f">{protein_id}\n{sequences[protein_id]}\n")
                
                # 运行 InterProScan
                interproscan_json = os.path.join(temp_dir, "interproscan_results.json")
                interproscan = InterproScan(self.interproscan_path)
                input_args = {
                    "fasta_file": temp_interpro_fasta,
                    "goterms": True,
                    "pathways": True,
                    "save_dir": interproscan_json
                }
                run_result = interproscan.run(**input_args)
                
                # 检查 InterProScan 是否成功运行
                interproscan_success = False
                partial_failure = False
                
                if run_result and 'error' not in run_result:
                    # 检查输出文件是否存在且有效
                    if os.path.exists(interproscan_json) and os.path.getsize(interproscan_json) > 0:
                        interproscan_success = True
                        # 检查是否有部分失败
                        if run_result.get('partial_failure'):
                            partial_failure = True
                            failed_chunks = run_result.get('failed_chunks', 0)
                            total_chunks = run_result.get('total_chunks', 0)
                            print(f"⚠️  InterProScan 部分失败: {failed_chunks}/{total_chunks} 个 chunks 失败")
                    else:
                        print(f"⚠️  InterProScan 输出文件不存在或为空: {interproscan_json}")
                else:
                    error_msg = run_result.get('error', '未知错误') if run_result else '返回值为空'
                    print(f"⚠️  InterProScan 运行失败: {error_msg}")
                
                if interproscan_success:
                    # 提取 InterProScan 结果
                    try:
                        interproscan_results = extract_interproscan_metrics(
                            interproscan_json,
                            librarys=self.libraries
                        )
                        
                        # 统计成功和失败的蛋白质
                        success_count = 0
                        missing_count = 0
                        
                        for protein_id in proteins_need_interproscan:
                            seq = sequences[protein_id]
                            info = interproscan_results.get(seq, {})
                            info = rename_interproscan_keys(info)
                            
                            # 检查是否有有效结果
                            has_results = bool(info)
                            
                            if has_results:
                                interproscan_info[protein_id] = {"sequence": seq, "interproscan_results": info}
                                success_count += 1
                            else:
                                # 没有找到结果，可能是因为部分失败
                                interproscan_info[protein_id] = {
                                    "sequence": seq, 
                                    "interproscan_results": {},
                                    "_interproscan_warning": "未找到分析结果" if partial_failure else "分析完成但无匹配结果"
                                }
                                missing_count += 1
                        
                        if missing_count > 0 and partial_failure:
                            print(f"⚠️  {missing_count}/{len(proteins_need_interproscan)} 个蛋白质可能因 chunk 失败而缺失结果")
                        
                        print(f"✓ InterProScan 结果提取完成: {success_count} 个有结果, {missing_count} 个无结果")
                    except Exception as e:
                        print(f"⚠️  提取 InterProScan 结果失败: {str(e)}")
                        # 为失败的蛋白质创建空结果
                        for protein_id in proteins_need_interproscan:
                            interproscan_info[protein_id] = {
                                "sequence": sequences[protein_id],
                                "interproscan_results": {},
                                "_interproscan_error": f"结果提取失败: {str(e)}"
                            }
                else:
                    # InterProScan 失败，为需要分析的蛋白质创建空结果并标记错误
                    error_msg = run_result.get('error', '未知错误') if run_result else '运行失败'
                    print(f"⚠️  InterProScan 未能成功运行，将使用空结果继续")
                    for protein_id in proteins_need_interproscan:
                        interproscan_info[protein_id] = {
                            "sequence": sequences[protein_id],
                            "interproscan_results": {},
                            "_interproscan_error": error_msg
                        }
            else:
                print("跳过 InterProScan 分析（已禁用）")
                # 为这些蛋白质创建空结果
                for protein_id in proteins_need_interproscan:
                    interproscan_info[protein_id] = {
                        "sequence": sequences[protein_id],
                        "interproscan_results": {}
                    }
        
        # 对于有 Pfam 注释的蛋白质，从 UniProt 数据创建 InterProScan 格式的结果
        for protein_id, info in pfam_info.items():
            if info.get('pfam_ids') and protein_id not in interproscan_info:
                interproscan_info[protein_id] = {
                    "sequence": sequences[protein_id],
                    "interproscan_results": {
                        "pfam_id": [{pfam_id: None} for pfam_id in info['pfam_ids']]
                    }
                }
        
        print(f"InterProScan 信息准备完成: {len(interproscan_info)} 个蛋白质")
        
        # 保存调试输出
        if self.debug_mode and self.debug_dir:
            debug_interpro_dir = os.path.join(self.debug_dir, "interproscan")
            os.makedirs(debug_interpro_dir, exist_ok=True)
            interproscan_json = os.path.join(temp_dir, "interproscan_results.json")
            if os.path.exists(interproscan_json):
                debug_interpro_json = os.path.join(debug_interpro_dir, "interproscan_results.json")
                shutil.copy2(interproscan_json, debug_interpro_json)
            debug_interpro_processed = os.path.join(debug_interpro_dir, "interproscan_processed.json")
            with open(debug_interpro_processed, 'w') as f:
                json.dump(interproscan_info, f, indent=2, ensure_ascii=False)
        
        return interproscan_info


