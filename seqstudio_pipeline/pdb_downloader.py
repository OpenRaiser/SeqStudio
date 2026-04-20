"""
PDB 文件下载模块

负责从 AlphaFold 数据库下载 PDB 结构文件

支持分层目录结构以优化大规模运行时的文件管理：
- 按 UniProt ID 前2字符分桶存储，例如：pdb/P0/AF-P00533-F1-model_v6.pdb
- 大规模场景下避免单目录文件过多导致的性能问题
"""

import os
import time
import requests
import concurrent.futures
from collections import deque
from typing import Dict, List, Optional, Set, Tuple

from utils.progress_monitor import ProgressMonitor


class PDBDownloader:
    """PDB 文件下载器
    
    支持分层目录结构存储 PDB 文件，便于大规模数据管理。
    """
    
    # AlphaFold 版本列表（优先尝试新版本）
    AF_VERSIONS = ['v6', 'v5', 'v4', 'v3', 'v2']
    
    def __init__(self, pdb_dir: str = "pdb",
                 download_timeout: int = 30,
                 download_processes: int = 64,
                 retry_count: int = 3,
                 quick_timeout: int = 5,
                 use_hierarchical: bool = True):
        """
        初始化 PDB 下载器
        
        Args:
            pdb_dir: PDB 文件保存目录
            download_timeout: 下载超时时间（秒）
            download_processes: 并行下载进程数
            retry_count: 重试次数
            quick_timeout: 快速失败超时时间（秒）
            use_hierarchical: 是否使用分层目录结构（按 ID 前2字符分桶）
        """
        self.pdb_dir = pdb_dir
        self.download_timeout = download_timeout
        self.download_processes = download_processes
        self.retry_count = retry_count
        self.quick_timeout = quick_timeout
        self.use_hierarchical = use_hierarchical
    
    def _get_bucket_name(self, protein_id: str) -> str:
        """
        获取蛋白质 ID 对应的分桶名称
        
        Args:
            protein_id: 蛋白质 ID（如 P00533）
            
        Returns:
            分桶名称（如 P0）
        """
        # 使用前2个字符作为分桶名
        return protein_id[:2] if len(protein_id) >= 2 else protein_id
    
    def _get_pdb_path(self, protein_id: str, version: str) -> str:
        """
        获取 PDB 文件的完整路径
        
        Args:
            protein_id: 蛋白质 ID
            version: AlphaFold 版本
            
        Returns:
            PDB 文件完整路径
        """
        filename = f"AF-{protein_id}-F1-model_{version}.pdb"
        if self.use_hierarchical:
            bucket = self._get_bucket_name(protein_id)
            return os.path.join(self.pdb_dir, bucket, filename)
        else:
            return os.path.join(self.pdb_dir, filename)
    
    def _get_bucket_dir(self, protein_id: str) -> str:
        """
        获取蛋白质 ID 对应的分桶目录
        
        Args:
            protein_id: 蛋白质 ID
            
        Returns:
            分桶目录路径
        """
        if self.use_hierarchical:
            bucket = self._get_bucket_name(protein_id)
            return os.path.join(self.pdb_dir, bucket)
        else:
            return self.pdb_dir
    
    def find_pdb_file(self, protein_id: str) -> Optional[str]:
        """
        查找蛋白质 ID 对应的 PDB 文件路径
        
        优化策略：优先检查最常见的版本（v4），减少文件系统调用
        
        Args:
            protein_id: 蛋白质 ID
            
        Returns:
            PDB 文件路径，如果不存在返回 None
        """
        # 优化：优先检查最常见的版本，减少文件系统调用
        # AlphaFold 大部分使用 v4，其次是 v3, v2
        priority_versions = ['v4', 'v3', 'v2', 'v6', 'v5']
        
        # 优先检查分层目录（新数据存储方式）
        if self.use_hierarchical:
            for version in priority_versions:
                path = self._get_pdb_path(protein_id, version)
                if os.path.exists(path):
                    return path
        
        # 回退检查扁平目录（兼容旧数据）- 只检查最常见的版本
        for version in ['v4', 'v3', 'v2']:
            flat_path = os.path.join(self.pdb_dir, f"AF-{protein_id}-F1-model_{version}.pdb")
            if os.path.exists(flat_path):
                return flat_path
        
        return None
    
    def count_existing(self, protein_ids: List[str]) -> int:
        """
        统计已存在的 PDB 文件数量
        
        Args:
            protein_ids: 蛋白质 ID 列表
            
        Returns:
            已存在的 PDB 文件数量
        """
        if not os.path.exists(self.pdb_dir):
            return 0
        
        count = 0
        for protein_id in protein_ids:
            if self.find_pdb_file(protein_id):
                count += 1
        
        return count
    
    def _get_failed_ids_path(self) -> str:
        """获取失败记录文件路径"""
        return os.path.join(self.pdb_dir, ".failed_downloads.txt")
    
    def _load_failed_ids(self) -> Set[str]:
        """加载失败记录"""
        failed_ids_path = self._get_failed_ids_path()
        failed_ids = set()
        
        if os.path.exists(failed_ids_path):
            try:
                with open(failed_ids_path, 'r') as f:
                    for line in f:
                        protein_id = line.strip()
                        if protein_id:
                            failed_ids.add(protein_id)
            except Exception as e:
                print(f"   ⚠️  读取失败记录文件时出错: {str(e)}")
        
        return failed_ids
    
    def _save_failed_ids(self, failed_ids: Set[str]):
        """保存失败记录"""
        failed_ids_path = self._get_failed_ids_path()
        os.makedirs(self.pdb_dir, exist_ok=True)
        with open(failed_ids_path, 'w') as f:
            for pid in sorted(failed_ids):
                f.write(f"{pid}\n")
    
    def _download_single(self, protein_id: str) -> Dict:
        """下载单个 PDB 文件，尝试多个版本，带重试和快速失败机制"""
        start_time = time.time()
        last_error = None
        all_versions_404 = True
        
        # 确保分桶目录存在
        bucket_dir = self._get_bucket_dir(protein_id)
        os.makedirs(bucket_dir, exist_ok=True)
        
        for attempt in range(self.retry_count):
            for version in self.AF_VERSIONS:
                url = f"https://alphafold.ebi.ac.uk/files/AF-{protein_id}-F1-model_{version}.pdb"
                output_path = self._get_pdb_path(protein_id, version)
                
                try:
                    # 对于第一次尝试，使用更短的超时快速检测 404
                    timeout = self.quick_timeout if attempt == 0 else self.download_timeout
                    
                    response = requests.get(
                        url, 
                        timeout=timeout, 
                        allow_redirects=True
                    )
                    if response.status_code == 200:
                        all_versions_404 = False
                        with open(output_path, 'wb') as f:
                            f.write(response.content)
                        # 创建标准化的符号链接（使用 v6 命名）
                        v6_path = self._get_pdb_path(protein_id, 'v6')
                        if version != 'v6' and not os.path.exists(v6_path):
                            try:
                                os.symlink(os.path.basename(output_path), v6_path)
                            except:
                                pass
                        return {
                            'protein_id': protein_id, 
                            'success': True, 
                            'time': time.time() - start_time,
                            'version': version
                        }
                    elif response.status_code == 404:
                        continue  # 尝试下一个版本
                    else:
                        all_versions_404 = False
                        last_error = f"HTTP {response.status_code}"
                        continue
                except requests.exceptions.Timeout:
                    all_versions_404 = False
                    last_error = "timeout"
                    if attempt == 0 and timeout == self.quick_timeout:
                        continue
                    break
                except requests.exceptions.ConnectionError:
                    all_versions_404 = False
                    last_error = "connection"
                    break
                except Exception as e:
                    all_versions_404 = False
                    last_error = str(e)
                    continue
            
            # 如果所有版本都是 404，立即返回（不重试）
            if all_versions_404:
                return {
                    'protein_id': protein_id,
                    'success': False,
                    'time': time.time() - start_time,
                    'error': 'not_found_in_alphafold'
                }
            
            # 连接问题，等待后重试
            if last_error and attempt < self.retry_count - 1:
                time.sleep(1 * (attempt + 1))
        
        return {
            'protein_id': protein_id, 
            'success': False, 
            'time': time.time() - start_time,
            'error': last_error or 'unknown_error'
        }
    
    def download(self, protein_ids: List[str]) -> Dict:
        """
        并行下载 PDB 文件（已存在的文件会被跳过，失败记录会被跳过）
        
        注意：不是所有 UniProt 蛋白质都有 AlphaFold2 结构。
        特别是 TrEMBL 条目（未审核的）可能没有结构，这是正常的。
        
        Args:
            protein_ids: 蛋白质 ID 列表
            
        Returns:
            下载统计信息字典
        """
        total = len(protein_ids)
        print(f"📥 正在下载 PDB 文件...")
        print(f"   总数: {total} | 线程数: {self.download_processes} | 超时: {self.download_timeout}s")
        os.makedirs(self.pdb_dir, exist_ok=True)
        
        # 读取失败记录
        previously_failed_ids = self._load_failed_ids()
        if previously_failed_ids:
            print(f"   读取到 {len(previously_failed_ids)} 个先前失败的记录")
        
        # 统计已存在的文件和失败记录
        existing_ids = set()
        skipped_failed_ids = set()
        need_download_ids = []
        
        print("   正在检查已存在的 PDB 文件和失败记录...", flush=True)
        check_count = 0
        for protein_id in protein_ids:
            # 先检查失败记录（内存操作，O(1)）
            if protein_id in previously_failed_ids:
                skipped_failed_ids.add(protein_id)
            # 再检查文件是否已存在（文件系统操作，较慢）
            elif self.find_pdb_file(protein_id):
                existing_ids.add(protein_id)
            else:
                need_download_ids.append(protein_id)
            
            # 每检查 500 个输出一次进度，避免超时检测误判
            check_count += 1
            if check_count % 500 == 0:
                print(f"      检查进度: {check_count}/{total} ({100*check_count/total:.0f}%)", flush=True)
        
        print(f"   已存在: {len(existing_ids)} | 跳过（先前失败）: {len(skipped_failed_ids)} | 需下载: {len(need_download_ids)}")
        
        if not need_download_ids:
            print("   ✓ 所有 PDB 文件已存在或已记录为失败，跳过下载")
            return {
                'total': total,
                'downloaded': 0,
                'skipped': len(existing_ids),
                'skipped_failed': len(skipped_failed_ids),
                'failed': 0,
                'failed_ids': []
            }
        
        # 使用线程池进行并行下载
        failed_ids = []
        downloaded_count = 0
        
        # 创建进度监控器
        progress = ProgressMonitor(
            total=len(need_download_ids),
            desc="下载 PDB",
            show_speed=True,
            show_eta=True,
            show_stats=True
        )
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.download_processes) as executor:
            futures = {executor.submit(self._download_single, pid): pid for pid in need_download_ids}
            
            for future in concurrent.futures.as_completed(futures):
                result = future.result()
                if result['success']:
                    downloaded_count += 1
                    progress.update(success=True, task_time=result.get('time'))
                else:
                    failed_ids.append(result['protein_id'])
                    progress.update(success=False, task_time=result.get('time'))
        
        progress.finish()
        
        # 保存失败的 ID
        if failed_ids:
            all_failed = previously_failed_ids | set(failed_ids)
            self._save_failed_ids(all_failed)
        
        # 打印统计
        print(f"\n   📊 下载统计:")
        print(f"      新下载: {downloaded_count} | 已存在: {len(existing_ids)} | 跳过（先前失败）: {len(skipped_failed_ids)} | 失败: {len(failed_ids)}")
        if failed_ids:
            print(f"   ⚠️  {len(failed_ids)} 个蛋白质没有 AlphaFold2 结构（这是正常的）")
            print(f"      失败的 ID 已保存至: {os.path.join(self.pdb_dir, 'failed_downloads.txt')}")
        if skipped_failed_ids:
            print(f"   ℹ️  跳过了 {len(skipped_failed_ids)} 个先前已记录为失败的蛋白质（避免重复尝试）")
        
        return {
            'total': total,
            'downloaded': downloaded_count,
            'skipped': len(existing_ids),
            'skipped_failed': len(skipped_failed_ids),
            'failed': len(failed_ids),
            'failed_ids': failed_ids
        }
    
    def get_stats(self) -> Dict:
        """
        获取 PDB 目录的统计信息
        
        Returns:
            统计信息字典
        """
        if not os.path.exists(self.pdb_dir):
            return {'total_files': 0, 'total_buckets': 0, 'total_size_mb': 0}
        
        total_files = 0
        total_size = 0
        buckets = set()
        
        for root, dirs, files in os.walk(self.pdb_dir):
            for f in files:
                if f.endswith('.pdb'):
                    total_files += 1
                    filepath = os.path.join(root, f)
                    if not os.path.islink(filepath):  # 不计算符号链接的大小
                        total_size += os.path.getsize(filepath)
            
            # 统计分桶目录
            rel_path = os.path.relpath(root, self.pdb_dir)
            if rel_path != '.' and len(rel_path) == 2:
                buckets.add(rel_path)
        
        failed_ids = self._load_failed_ids()
        
        return {
            'total_files': total_files,
            'total_buckets': len(buckets),
            'total_size_mb': round(total_size / (1024 * 1024), 2),
            'failed_count': len(failed_ids),
            'use_hierarchical': self.use_hierarchical
        }
    
    def clear_failed_records(self) -> int:
        """
        清除失败记录，允许重新尝试下载
        
        Returns:
            清除的记录数
        """
        failed_ids_path = self._get_failed_ids_path()
        if os.path.exists(failed_ids_path):
            failed_ids = self._load_failed_ids()
            count = len(failed_ids)
            os.remove(failed_ids_path)
            print(f"   ✓ 已清除 {count} 条失败记录")
            return count
        return 0
    
    def migrate_to_hierarchical(self, dry_run: bool = True) -> Dict:
        """
        将扁平目录结构迁移到分层目录结构
        
        Args:
            dry_run: 如果为 True，只统计不实际移动
            
        Returns:
            迁移统计信息
        """
        if not os.path.exists(self.pdb_dir):
            return {'moved': 0, 'skipped': 0, 'errors': 0}
        
        moved = 0
        skipped = 0
        errors = 0
        
        # 扫描根目录下的 PDB 文件
        for filename in os.listdir(self.pdb_dir):
            if not filename.endswith('.pdb'):
                continue
            
            src_path = os.path.join(self.pdb_dir, filename)
            
            # 跳过子目录中的文件
            if not os.path.isfile(src_path):
                continue
            
            # 解析蛋白质 ID
            # 格式: AF-{protein_id}-F1-model_{version}.pdb
            if filename.startswith('AF-') and '-F1-model_' in filename:
                protein_id = filename.split('-F1-model_')[0].replace('AF-', '')
                
                # 计算目标路径
                bucket = self._get_bucket_name(protein_id)
                bucket_dir = os.path.join(self.pdb_dir, bucket)
                dst_path = os.path.join(bucket_dir, filename)
                
                if os.path.exists(dst_path):
                    skipped += 1
                    continue
                
                if not dry_run:
                    try:
                        os.makedirs(bucket_dir, exist_ok=True)
                        os.rename(src_path, dst_path)
                        moved += 1
                    except Exception as e:
                        print(f"   ⚠️  移动文件失败 {filename}: {str(e)}")
                        errors += 1
                else:
                    moved += 1
        
        action = "将要移动" if dry_run else "已移动"
        print(f"   {action}: {moved} 个文件, 跳过: {skipped} 个, 错误: {errors} 个")
        
        return {'moved': moved, 'skipped': skipped, 'errors': errors, 'dry_run': dry_run}


