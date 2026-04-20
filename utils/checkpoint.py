#!/usr/bin/env python3
"""
Pipeline 断点续传和进度管理模块

提供以下功能：
1. 进度保存和恢复（Checkpoint）
2. 失败任务跟踪和重试
3. 自适应并发控制
4. 错误率监控
"""

import os
import json
import time
import threading
from datetime import datetime
from typing import Dict, List, Set, Optional, Any, Callable
from dataclasses import dataclass, field, asdict
from collections import deque
from pathlib import Path
import hashlib


@dataclass
class TaskStatus:
    """单个任务的状态"""
    protein_id: str
    status: str  # 'pending', 'running', 'completed', 'failed'
    attempts: int = 0
    last_error: Optional[str] = None
    result: Optional[Any] = None
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    
    def to_dict(self) -> Dict:
        return {
            'protein_id': self.protein_id,
            'status': self.status,
            'attempts': self.attempts,
            'last_error': self.last_error,
            'start_time': self.start_time,
            'end_time': self.end_time
        }
    
    @classmethod
    def from_dict(cls, data: Dict) -> 'TaskStatus':
        return cls(
            protein_id=data['protein_id'],
            status=data['status'],
            attempts=data.get('attempts', 0),
            last_error=data.get('last_error'),
            start_time=data.get('start_time'),
            end_time=data.get('end_time')
        )


@dataclass
class CheckpointData:
    """检查点数据"""
    version: str = "1.0"
    created_at: str = ""
    updated_at: str = ""
    input_file_hash: str = ""
    current_step: str = ""
    total_proteins: int = 0
    completed_count: int = 0
    failed_count: int = 0
    tasks: Dict[str, Dict] = field(default_factory=dict)
    step_data: Dict[str, Any] = field(default_factory=dict)  # 存储每个步骤的中间结果引用
    
    def to_dict(self) -> Dict:
        return asdict(self)
    
    @classmethod
    def from_dict(cls, data: Dict) -> 'CheckpointData':
        return cls(
            version=data.get('version', '1.0'),
            created_at=data.get('created_at', ''),
            updated_at=data.get('updated_at', ''),
            input_file_hash=data.get('input_file_hash', ''),
            current_step=data.get('current_step', ''),
            total_proteins=data.get('total_proteins', 0),
            completed_count=data.get('completed_count', 0),
            failed_count=data.get('failed_count', 0),
            tasks=data.get('tasks', {}),
            step_data=data.get('step_data', {})
        )


class CheckpointManager:
    """
    检查点管理器
    
    负责保存和恢复 Pipeline 的运行状态，支持断点续传
    """
    
    def __init__(self, checkpoint_dir: str, input_file: str, auto_save_interval: int = 60):
        """
        初始化检查点管理器
        
        Args:
            checkpoint_dir: 检查点保存目录
            input_file: 输入文件路径（用于验证）
            auto_save_interval: 自动保存间隔（秒）
        """
        self.checkpoint_dir = checkpoint_dir
        self.input_file = input_file
        self.auto_save_interval = auto_save_interval
        self.checkpoint_file = os.path.join(checkpoint_dir, "checkpoint.json")
        self.failed_tasks_file = os.path.join(checkpoint_dir, "failed_tasks.json")
        
        # 计算输入文件哈希（用于验证）
        self.input_file_hash = self._compute_file_hash(input_file)
        
        # 检查点数据
        self.data = CheckpointData()
        self.data.input_file_hash = self.input_file_hash
        self.data.created_at = datetime.now().isoformat()
        
        # 线程安全
        self._lock = threading.Lock()
        self._last_save_time = time.time()
        
        # 创建目录
        os.makedirs(checkpoint_dir, exist_ok=True)
    
    def _compute_file_hash(self, file_path: str, chunk_size: int = 8192) -> str:
        """计算文件的 MD5 哈希（只读取前 1MB）"""
        try:
            hasher = hashlib.md5()
            with open(file_path, 'rb') as f:
                # 只读取前 1MB 来计算哈希（大文件优化）
                data = f.read(1024 * 1024)
                hasher.update(data)
            return hasher.hexdigest()
        except Exception as e:
            return f"error:{str(e)}"
    
    def load(self) -> bool:
        """
        加载检查点
        
        Returns:
            是否成功加载（True = 找到有效检查点）
        """
        if not os.path.exists(self.checkpoint_file):
            return False
        
        try:
            with open(self.checkpoint_file, 'r') as f:
                data_dict = json.load(f)
            
            loaded_data = CheckpointData.from_dict(data_dict)
            
            # 验证输入文件是否匹配
            if loaded_data.input_file_hash != self.input_file_hash:
                print(f"⚠️  检查点输入文件不匹配，将重新开始")
                print(f"   保存的哈希: {loaded_data.input_file_hash[:16]}...")
                print(f"   当前文件哈希: {self.input_file_hash[:16]}...")
                return False
            
            self.data = loaded_data
            print(f"✓ 成功加载检查点")
            print(f"   当前步骤: {self.data.current_step}")
            print(f"   已完成: {self.data.completed_count}/{self.data.total_proteins}")
            print(f"   失败: {self.data.failed_count}")
            return True
            
        except Exception as e:
            print(f"⚠️  加载检查点失败: {str(e)}")
            return False
    
    def save(self, force: bool = False):
        """
        保存检查点
        
        Args:
            force: 是否强制保存（忽略时间间隔）
        """
        current_time = time.time()
        
        # 检查是否需要保存
        if not force and (current_time - self._last_save_time) < self.auto_save_interval:
            return
        
        with self._lock:
            self.data.updated_at = datetime.now().isoformat()
            
            # 统计完成和失败数量
            completed = sum(1 for t in self.data.tasks.values() if t.get('status') == 'completed')
            failed = sum(1 for t in self.data.tasks.values() if t.get('status') == 'failed')
            self.data.completed_count = completed
            self.data.failed_count = failed
            
            # 保存检查点
            try:
                # 确保目录存在
                os.makedirs(os.path.dirname(self.checkpoint_file), exist_ok=True)
                temp_file = self.checkpoint_file + '.tmp'
                with open(temp_file, 'w') as f:
                    json.dump(self.data.to_dict(), f, indent=2, ensure_ascii=False)
                os.rename(temp_file, self.checkpoint_file)
                self._last_save_time = current_time
            except Exception as e:
                print(f"⚠️  保存检查点失败: {str(e)}")
    
    def set_step(self, step: str):
        """设置当前步骤"""
        with self._lock:
            self.data.current_step = step
    
    def set_total(self, total: int):
        """设置总任务数"""
        with self._lock:
            self.data.total_proteins = total
    
    def init_tasks(self, protein_ids: List[str]):
        """初始化任务列表"""
        with self._lock:
            for pid in protein_ids:
                if pid not in self.data.tasks:
                    self.data.tasks[pid] = TaskStatus(protein_id=pid, status='pending').to_dict()
            self.data.total_proteins = len(protein_ids)
    
    def get_pending_tasks(self, step: str) -> List[str]:
        """获取待处理的任务列表"""
        with self._lock:
            pending = []
            for pid, task in self.data.tasks.items():
                # 如果任务未完成或者步骤不同，都需要重新处理
                if task.get('status') != 'completed' or self.data.current_step != step:
                    pending.append(pid)
            return pending
    
    def get_failed_tasks(self, max_attempts: int = 3) -> List[str]:
        """获取失败但仍可重试的任务"""
        with self._lock:
            failed = []
            for pid, task in self.data.tasks.items():
                if task.get('status') == 'failed' and task.get('attempts', 0) < max_attempts:
                    failed.append(pid)
            return failed
    
    def mark_task_started(self, protein_id: str):
        """标记任务开始"""
        with self._lock:
            if protein_id in self.data.tasks:
                self.data.tasks[protein_id]['status'] = 'running'
                self.data.tasks[protein_id]['start_time'] = time.time()
                attempts = self.data.tasks[protein_id].get('attempts', 0)
                self.data.tasks[protein_id]['attempts'] = attempts + 1
    
    def mark_task_completed(self, protein_id: str):
        """标记任务完成"""
        with self._lock:
            if protein_id in self.data.tasks:
                self.data.tasks[protein_id]['status'] = 'completed'
                self.data.tasks[protein_id]['end_time'] = time.time()
                self.data.tasks[protein_id]['last_error'] = None
    
    def mark_task_failed(self, protein_id: str, error: str):
        """标记任务失败"""
        with self._lock:
            if protein_id in self.data.tasks:
                self.data.tasks[protein_id]['status'] = 'failed'
                self.data.tasks[protein_id]['end_time'] = time.time()
                self.data.tasks[protein_id]['last_error'] = error[:500]  # 限制错误信息长度
    
    def save_step_data(self, step: str, key: str, file_path: str):
        """保存步骤数据引用"""
        with self._lock:
            if step not in self.data.step_data:
                self.data.step_data[step] = {}
            self.data.step_data[step][key] = file_path
    
    def get_step_data(self, step: str, key: str) -> Optional[str]:
        """获取步骤数据引用"""
        with self._lock:
            return self.data.step_data.get(step, {}).get(key)
    
    def get_stats(self) -> Dict[str, int]:
        """获取统计信息"""
        with self._lock:
            stats = {
                'total': self.data.total_proteins,
                'completed': 0,
                'failed': 0,
                'pending': 0,
                'running': 0
            }
            for task in self.data.tasks.values():
                status = task.get('status', 'pending')
                if status in stats:
                    stats[status] += 1
                else:
                    stats['pending'] += 1
            return stats
    
    def save_failed_tasks_report(self):
        """保存失败任务报告"""
        with self._lock:
            failed_tasks = []
            for pid, task in self.data.tasks.items():
                if task.get('status') == 'failed':
                    failed_tasks.append({
                        'protein_id': pid,
                        'attempts': task.get('attempts', 0),
                        'last_error': task.get('last_error', 'Unknown'),
                        'last_attempt_time': task.get('end_time')
                    })
            
            if failed_tasks:
                with open(self.failed_tasks_file, 'w') as f:
                    json.dump({
                        'total_failed': len(failed_tasks),
                        'generated_at': datetime.now().isoformat(),
                        'tasks': failed_tasks
                    }, f, indent=2, ensure_ascii=False)
                print(f"📄 失败任务报告已保存: {self.failed_tasks_file}")
    
    def cleanup(self):
        """清理检查点（运行成功后调用）"""
        try:
            if os.path.exists(self.checkpoint_file):
                # 重命名为 completed 而不是删除
                completed_file = self.checkpoint_file.replace('.json', '_completed.json')
                os.rename(self.checkpoint_file, completed_file)
                print(f"✓ 检查点已归档: {completed_file}")
        except Exception as e:
            print(f"⚠️  清理检查点失败: {str(e)}")


class AdaptiveConcurrencyController:
    """
    自适应并发控制器
    
    根据错误率动态调整并发数，避免 API 过载
    """
    
    def __init__(self, 
                 initial_concurrency: int = 50,
                 min_concurrency: int = 5,
                 max_concurrency: int = 200,
                 error_rate_threshold: float = 0.1,
                 success_rate_threshold: float = 0.95,
                 window_size: int = 100,
                 cooldown_period: float = 30.0):
        """
        初始化自适应并发控制器
        
        Args:
            initial_concurrency: 初始并发数
            min_concurrency: 最小并发数
            max_concurrency: 最大并发数
            error_rate_threshold: 错误率阈值（超过则减少并发）
            success_rate_threshold: 成功率阈值（超过则增加并发）
            window_size: 统计窗口大小
            cooldown_period: 调整冷却期（秒）
        """
        self.current_concurrency = initial_concurrency
        self.min_concurrency = min_concurrency
        self.max_concurrency = max_concurrency
        self.error_rate_threshold = error_rate_threshold
        self.success_rate_threshold = success_rate_threshold
        self.window_size = window_size
        self.cooldown_period = cooldown_period
        
        # 滑动窗口记录
        self._results = deque(maxlen=window_size)  # True = success, False = failure
        self._lock = threading.Lock()
        self._last_adjustment_time = 0
        
        # 统计
        self._total_success = 0
        self._total_failure = 0
        self._adjustments = []
    
    def record_result(self, success: bool):
        """记录任务结果"""
        with self._lock:
            self._results.append(success)
            if success:
                self._total_success += 1
            else:
                self._total_failure += 1
            
            # 检查是否需要调整
            self._maybe_adjust()
    
    def _maybe_adjust(self):
        """检查并调整并发数"""
        current_time = time.time()
        
        # 冷却期检查
        if current_time - self._last_adjustment_time < self.cooldown_period:
            return
        
        # 需要足够的样本
        if len(self._results) < self.window_size // 2:
            return
        
        # 计算当前错误率
        success_count = sum(self._results)
        total_count = len(self._results)
        error_rate = 1 - (success_count / total_count) if total_count > 0 else 0
        success_rate = success_count / total_count if total_count > 0 else 0
        
        old_concurrency = self.current_concurrency
        
        # 根据错误率调整
        if error_rate > self.error_rate_threshold:
            # 错误率高，减少并发
            reduction = max(1, int(self.current_concurrency * 0.3))
            self.current_concurrency = max(self.min_concurrency, self.current_concurrency - reduction)
            reason = f"高错误率 ({error_rate:.1%})"
        elif success_rate > self.success_rate_threshold and len(self._results) >= self.window_size:
            # 成功率高，尝试增加并发
            increase = max(1, int(self.current_concurrency * 0.1))
            self.current_concurrency = min(self.max_concurrency, self.current_concurrency + increase)
            reason = f"高成功率 ({success_rate:.1%})"
        else:
            return  # 不需要调整
        
        if old_concurrency != self.current_concurrency:
            self._last_adjustment_time = current_time
            self._adjustments.append({
                'time': datetime.now().isoformat(),
                'old': old_concurrency,
                'new': self.current_concurrency,
                'reason': reason,
                'error_rate': error_rate,
                'success_rate': success_rate
            })
            print(f"⚙️  并发调整: {old_concurrency} → {self.current_concurrency} ({reason})")
    
    def get_concurrency(self) -> int:
        """获取当前并发数"""
        with self._lock:
            return self.current_concurrency
    
    def get_stats(self) -> Dict:
        """获取统计信息"""
        with self._lock:
            total = len(self._results)
            success = sum(self._results) if self._results else 0
            return {
                'current_concurrency': self.current_concurrency,
                'window_size': total,
                'window_success_rate': success / total if total > 0 else 0,
                'total_success': self._total_success,
                'total_failure': self._total_failure,
                'total_success_rate': self._total_success / (self._total_success + self._total_failure) 
                    if (self._total_success + self._total_failure) > 0 else 0,
                'adjustments_count': len(self._adjustments)
            }


class FailedTaskRetryManager:
    """
    失败任务重试管理器
    
    在主要处理完成后，尝试重试失败的任务
    """
    
    def __init__(self, max_retry_rounds: int = 3, retry_delay: float = 10.0):
        """
        初始化重试管理器
        
        Args:
            max_retry_rounds: 最大重试轮数
            retry_delay: 重试前等待时间（秒）
        """
        self.max_retry_rounds = max_retry_rounds
        self.retry_delay = retry_delay
    
    def retry_failed_tasks(self, 
                          failed_ids: List[str],
                          task_func: Callable[[str], Dict],
                          on_success: Callable[[str, Any], None],
                          on_failure: Callable[[str, str], None],
                          concurrency: int = 10) -> Dict[str, int]:
        """
        重试失败的任务
        
        Args:
            failed_ids: 失败的任务 ID 列表
            task_func: 任务函数，接收 protein_id，返回 {'success': bool, ...}
            on_success: 成功回调
            on_failure: 失败回调
            concurrency: 重试并发数
            
        Returns:
            统计信息 {'recovered': int, 'still_failed': int}
        """
        import concurrent.futures
        
        if not failed_ids:
            return {'recovered': 0, 'still_failed': 0}
        
        recovered = 0
        still_failed = 0
        current_failed = list(failed_ids)
        
        for round_num in range(self.max_retry_rounds):
            if not current_failed:
                break
            
            print(f"\n🔄 重试轮次 {round_num + 1}/{self.max_retry_rounds}，待重试: {len(current_failed)} 个任务")
            print(f"   等待 {self.retry_delay} 秒后开始...")
            time.sleep(self.retry_delay)
            
            round_failed = []
            round_recovered = 0
            
            with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as executor:
                futures = {executor.submit(task_func, pid): pid for pid in current_failed}
                
                for future in concurrent.futures.as_completed(futures):
                    pid = futures[future]
                    try:
                        result = future.result()
                        if result.get('success', False):
                            on_success(pid, result)
                            round_recovered += 1
                        else:
                            error = result.get('error', 'Unknown error')
                            on_failure(pid, error)
                            round_failed.append(pid)
                    except Exception as e:
                        on_failure(pid, str(e))
                        round_failed.append(pid)
            
            print(f"   ✓ 本轮恢复: {round_recovered}，仍失败: {len(round_failed)}")
            recovered += round_recovered
            current_failed = round_failed
        
        still_failed = len(current_failed)
        
        if still_failed > 0:
            print(f"\n⚠️  重试完成后仍有 {still_failed} 个任务失败")
        else:
            print(f"\n✓ 所有失败任务已恢复")
        
        return {'recovered': recovered, 'still_failed': still_failed}


