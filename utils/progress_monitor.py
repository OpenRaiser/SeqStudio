#!/usr/bin/env python3
"""
进度监控工具类

提供统一的进度显示、速度统计、资源监控等功能。
"""

import time
import threading
import os
import sys
from typing import Dict, Optional, Callable, Any
from dataclasses import dataclass, field
from collections import deque
from datetime import datetime, timedelta


@dataclass
class TaskStats:
    """任务统计数据"""
    total: int = 0
    completed: int = 0
    failed: int = 0
    skipped: int = 0
    start_time: float = 0.0
    recent_times: deque = field(default_factory=lambda: deque(maxlen=50))
    
    @property
    def success_rate(self) -> float:
        """成功率"""
        processed = self.completed + self.failed
        return (self.completed / processed * 100) if processed > 0 else 0.0
    
    @property
    def progress_percent(self) -> float:
        """进度百分比"""
        return (self.completed + self.failed + self.skipped) / self.total * 100 if self.total > 0 else 0.0
    
    @property
    def elapsed_time(self) -> float:
        """已用时间（秒）"""
        return time.time() - self.start_time if self.start_time > 0 else 0.0
    
    @property
    def avg_time_per_task(self) -> float:
        """平均每任务耗时（秒）"""
        if len(self.recent_times) > 0:
            return sum(self.recent_times) / len(self.recent_times)
        processed = self.completed + self.failed
        return self.elapsed_time / processed if processed > 0 else 0.0
    
    @property
    def estimated_remaining(self) -> float:
        """预估剩余时间（秒）"""
        remaining = self.total - (self.completed + self.failed + self.skipped)
        return remaining * self.avg_time_per_task
    
    @property
    def speed(self) -> float:
        """处理速度（任务/秒）"""
        return 1.0 / self.avg_time_per_task if self.avg_time_per_task > 0 else 0.0


class ProgressMonitor:
    """
    进度监控器
    
    提供：
    1. 实时进度显示
    2. 速度统计和剩余时间估计
    3. 成功/失败统计
    4. 资源使用监控
    """
    
    def __init__(self, total: int, desc: str = "处理中", 
                 show_speed: bool = True, show_eta: bool = True,
                 show_stats: bool = True, update_interval: float = 0.5):
        """
        初始化进度监控器
        
        Args:
            total: 总任务数
            desc: 进度条描述
            show_speed: 是否显示速度
            show_eta: 是否显示预计剩余时间
            show_stats: 是否显示成功/失败统计
            update_interval: 更新间隔（秒）
        """
        self.stats = TaskStats(total=total, start_time=time.time())
        self.desc = desc
        self.show_speed = show_speed
        self.show_eta = show_eta
        self.show_stats = show_stats
        self.update_interval = update_interval
        
        self._lock = threading.RLock()  # 使用可重入锁，避免死锁
        self._last_update_time = 0
        self._bar_width = 30
        self._last_line_length = 0
        
    def update(self, success: bool = True, skipped: bool = False, task_time: float = None):
        """
        更新进度
        
        Args:
            success: 任务是否成功
            skipped: 任务是否被跳过
            task_time: 任务耗时（秒），用于更准确的速度估计
        """
        with self._lock:
            if skipped:
                self.stats.skipped += 1
            elif success:
                self.stats.completed += 1
            else:
                self.stats.failed += 1
            
            if task_time is not None:
                self.stats.recent_times.append(task_time)
            
            # 控制更新频率
            current_time = time.time()
            if current_time - self._last_update_time >= self.update_interval:
                self._display_progress()
                self._last_update_time = current_time
    
    def _display_progress(self):
        """显示进度条（线程安全）"""
        # 确保整个显示操作在锁保护下，避免多线程输出混乱
        with self._lock:
            stats = self.stats
            progress = stats.progress_percent / 100
            
            # 构建进度条
            filled = int(self._bar_width * progress)
            bar = '█' * filled + '░' * (self._bar_width - filled)
            
            # 基本进度信息
            processed = stats.completed + stats.failed + stats.skipped
            line = f"\r{self.desc}: |{bar}| {processed}/{stats.total} ({stats.progress_percent:.1f}%)"
            
            # 速度信息
            if self.show_speed and stats.speed > 0:
                if stats.speed >= 1:
                    line += f" [{stats.speed:.1f} it/s]"
                else:
                    line += f" [{1/stats.speed:.1f} s/it]"
            
            # 预计剩余时间
            if self.show_eta and stats.estimated_remaining > 0:
                eta = timedelta(seconds=int(stats.estimated_remaining))
                line += f" [ETA: {eta}]"
            
            # 成功/失败统计
            if self.show_stats and (stats.failed > 0 or stats.skipped > 0):
                line += f" [✓{stats.completed}"
                if stats.failed > 0:
                    line += f" ✗{stats.failed}"
                if stats.skipped > 0:
                    line += f" ⊘{stats.skipped}"
                line += "]"
            
            # 清除之前的输出：使用 ANSI 转义序列清除到行尾，然后填充空格确保完全覆盖
            # \033[K 清除从光标到行尾的内容
            if len(line) < self._last_line_length:
                # 先清除到行尾，然后填充空格
                line += '\033[K' + ' ' * (self._last_line_length - len(line))
            else:
                # 如果新行更长，也需要清除到行尾
                line += '\033[K'
            
            self._last_line_length = len(line)
            
            # 原子性输出：write 和 flush 在锁保护下，确保不会被其他线程打断
            sys.stdout.write(line)
            sys.stdout.flush()
    
    def finish(self):
        """完成进度，打印最终统计（线程安全）"""
        # 先显示最终进度条
        with self._lock:
            self._display_progress()
            # 换行，避免与后续输出混淆
            sys.stdout.write('\n')
            sys.stdout.flush()
        
        # 打印最终统计信息（在锁外，避免长时间持有锁）
        stats = self.stats
        elapsed = timedelta(seconds=int(stats.elapsed_time))
        
        # 最终统计信息
        summary = f"  完成: {stats.completed}/{stats.total}"
        if stats.failed > 0:
            summary += f" | 失败: {stats.failed}"
        if stats.skipped > 0:
            summary += f" | 跳过: {stats.skipped}"
        summary += f" | 耗时: {elapsed}"
        if stats.completed > 0:
            avg_time = stats.elapsed_time / (stats.completed + stats.failed)
            if avg_time >= 1:
                summary += f" | 平均: {avg_time:.2f}s/任务"
            else:
                summary += f" | 平均: {1/avg_time:.1f}任务/s"
        
        print(summary)
    
    def get_summary(self) -> Dict:
        """获取统计摘要"""
        stats = self.stats
        return {
            'total': stats.total,
            'completed': stats.completed,
            'failed': stats.failed,
            'skipped': stats.skipped,
            'success_rate': stats.success_rate,
            'elapsed_time': stats.elapsed_time,
            'avg_time_per_task': stats.avg_time_per_task
        }


class BatchProgressMonitor:
    """
    批量任务进度监控器
    
    用于监控多阶段、多批次的任务执行进度。
    """
    
    def __init__(self, stages: Dict[str, int]):
        """
        初始化批量进度监控器
        
        Args:
            stages: 阶段名称到任务数的映射，如 {'下载PDB': 1000, 'LLM第一轮': 1000}
        """
        self.stages = stages
        self.stage_stats: Dict[str, TaskStats] = {}
        self.current_stage: Optional[str] = None
        self.overall_start_time = time.time()
        
        for stage_name, total in stages.items():
            self.stage_stats[stage_name] = TaskStats(total=total)
    
    def start_stage(self, stage_name: str) -> ProgressMonitor:
        """
        开始一个阶段
        
        Args:
            stage_name: 阶段名称
            
        Returns:
            该阶段的 ProgressMonitor
        """
        if stage_name not in self.stages:
            raise ValueError(f"未知的阶段: {stage_name}")
        
        self.current_stage = stage_name
        self.stage_stats[stage_name].start_time = time.time()
        
        return ProgressMonitor(
            total=self.stages[stage_name],
            desc=stage_name
        )
    
    def print_overall_summary(self):
        """打印整体统计摘要"""
        total_elapsed = time.time() - self.overall_start_time
        elapsed_str = str(timedelta(seconds=int(total_elapsed)))
        
        print("\n" + "=" * 70)
        print("📊 整体执行统计")
        print("=" * 70)
        
        total_tasks = 0
        total_completed = 0
        total_failed = 0
        
        for stage_name, stats in self.stage_stats.items():
            if stats.start_time > 0:  # 只显示已执行的阶段
                stage_elapsed = timedelta(seconds=int(stats.elapsed_time))
                status = "✓" if stats.failed == 0 else "⚠"
                print(f"  {status} {stage_name:20s}: {stats.completed:5d}/{stats.total:5d} "
                      f"(成功率: {stats.success_rate:5.1f}%) | 耗时: {stage_elapsed}")
                
                total_tasks += stats.total
                total_completed += stats.completed
                total_failed += stats.failed
        
        print("-" * 70)
        overall_rate = (total_completed / total_tasks * 100) if total_tasks > 0 else 0
        print(f"  总计: {total_completed}/{total_tasks} (成功率: {overall_rate:.1f}%)")
        print(f"  总耗时: {elapsed_str}")
        print("=" * 70)


def get_system_resources() -> Dict[str, float]:
    """
    获取系统资源使用情况
    
    Returns:
        包含 CPU 和内存使用率的字典
    """
    resources = {'cpu_percent': 0.0, 'memory_percent': 0.0, 'memory_gb': 0.0}
    
    try:
        # 读取 CPU 使用率
        with open('/proc/stat', 'r') as f:
            cpu_line = f.readline()
            cpu_times = [int(x) for x in cpu_line.split()[1:]]
            idle = cpu_times[3]
            total = sum(cpu_times)
            resources['cpu_percent'] = (1 - idle / total) * 100 if total > 0 else 0
        
        # 读取内存使用情况
        with open('/proc/meminfo', 'r') as f:
            meminfo = {}
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    meminfo[parts[0].rstrip(':')] = int(parts[1])
            
            total_mem = meminfo.get('MemTotal', 1)
            available_mem = meminfo.get('MemAvailable', 0)
            used_mem = total_mem - available_mem
            
            resources['memory_percent'] = (used_mem / total_mem * 100) if total_mem > 0 else 0
            resources['memory_gb'] = used_mem / 1024 / 1024  # KB -> GB
            
    except Exception:
        pass
    
    return resources


def format_duration(seconds: float) -> str:
    """格式化时间持续"""
    if seconds < 60:
        return f"{seconds:.1f}秒"
    elif seconds < 3600:
        minutes = int(seconds // 60)
        secs = int(seconds % 60)
        return f"{minutes}分{secs}秒"
    else:
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        return f"{hours}小时{minutes}分"


def print_step_header(step_num: int, total_steps: int, step_name: str, 
                      extra_info: str = None):
    """打印步骤标题"""
    header = f"\n[步骤 {step_num}/{total_steps}] {step_name}"
    if extra_info:
        header += f" ({extra_info})"
    print(header)
    print("-" * 60)


def print_step_summary(step_name: str, duration: float, 
                       completed: int = None, total: int = None,
                       failed: int = None, extra_info: Dict = None):
    """打印步骤摘要"""
    duration_str = format_duration(duration)
    
    summary = f"  ⏱️  {step_name} 完成，耗时: {duration_str}"
    
    if completed is not None and total is not None:
        summary += f" | 处理: {completed}/{total}"
        if failed is not None and failed > 0:
            summary += f" (失败: {failed})"
    
    print(summary)
    
    if extra_info:
        for key, value in extra_info.items():
            print(f"      {key}: {value}")

