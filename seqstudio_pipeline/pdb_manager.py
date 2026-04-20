#!/usr/bin/env python3
"""
PDB 文件管理工具

用于管理、迁移和清理 PDB 缓存文件

用法:
    # 查看统计信息
    python -m seqstudio_pipeline.pdb_manager stats --pdb_dir pdb
    
    # 迁移到分层目录结构（先预览）
    python -m seqstudio_pipeline.pdb_manager migrate --pdb_dir pdb --dry_run
    
    # 执行迁移
    python -m seqstudio_pipeline.pdb_manager migrate --pdb_dir pdb
    
    # 清除失败记录
    python -m seqstudio_pipeline.pdb_manager clear_failed --pdb_dir pdb
    
    # 验证目录结构
    python -m seqstudio_pipeline.pdb_manager verify --pdb_dir pdb
"""

import os
import sys
import argparse
from typing import Dict, List

from .pdb_downloader import PDBDownloader


def cmd_stats(args):
    """显示 PDB 目录统计信息"""
    downloader = PDBDownloader(
        pdb_dir=args.pdb_dir,
        use_hierarchical=True
    )
    
    stats = downloader.get_stats()
    
    print("\n📊 PDB 目录统计信息")
    print("=" * 50)
    print(f"📁 目录: {args.pdb_dir}")
    print(f"📄 PDB 文件数: {stats['total_files']}")
    print(f"📂 分桶目录数: {stats['total_buckets']}")
    print(f"💾 总大小: {stats['total_size_mb']} MB")
    print(f"❌ 失败记录数: {stats['failed_count']}")
    print(f"🗂️  目录结构: {'分层' if stats['use_hierarchical'] else '扁平'}")
    print("=" * 50)
    
    # 显示分桶分布
    if stats['total_buckets'] > 0 and args.verbose:
        print("\n📊 分桶分布:")
        bucket_counts = {}
        for root, dirs, files in os.walk(args.pdb_dir):
            rel_path = os.path.relpath(root, args.pdb_dir)
            if rel_path != '.' and len(rel_path) == 2:
                pdb_count = sum(1 for f in files if f.endswith('.pdb'))
                if pdb_count > 0:
                    bucket_counts[rel_path] = pdb_count
        
        # 按文件数排序
        sorted_buckets = sorted(bucket_counts.items(), key=lambda x: -x[1])
        for bucket, count in sorted_buckets[:20]:  # 显示前20个
            print(f"   {bucket}: {count} 个文件")
        if len(sorted_buckets) > 20:
            print(f"   ... 还有 {len(sorted_buckets) - 20} 个分桶")


def cmd_migrate(args):
    """迁移到分层目录结构"""
    downloader = PDBDownloader(
        pdb_dir=args.pdb_dir,
        use_hierarchical=True
    )
    
    print("\n🔄 迁移 PDB 文件到分层目录结构")
    print("=" * 50)
    print(f"📁 目录: {args.pdb_dir}")
    print(f"🔍 模式: {'预览（不实际移动）' if args.dry_run else '执行迁移'}")
    print("=" * 50)
    
    result = downloader.migrate_to_hierarchical(dry_run=args.dry_run)
    
    if args.dry_run:
        print(f"\n💡 预览完成。使用 --no-dry-run 执行实际迁移")
    else:
        print(f"\n✅ 迁移完成")


def cmd_clear_failed(args):
    """清除失败记录"""
    downloader = PDBDownloader(
        pdb_dir=args.pdb_dir,
        use_hierarchical=True
    )
    
    print("\n🗑️  清除失败下载记录")
    print("=" * 50)
    
    count = downloader.clear_failed_records()
    
    if count == 0:
        print("   没有找到失败记录文件")
    else:
        print(f"\n✅ 已清除 {count} 条失败记录，下次运行时将重新尝试下载")


def cmd_verify(args):
    """验证目录结构"""
    print("\n🔍 验证 PDB 目录结构")
    print("=" * 50)
    print(f"📁 目录: {args.pdb_dir}")
    
    if not os.path.exists(args.pdb_dir):
        print(f"❌ 目录不存在")
        return
    
    # 统计各位置的文件
    root_files = 0
    bucket_files = 0
    invalid_files = 0
    broken_symlinks = 0
    
    for root, dirs, files in os.walk(args.pdb_dir):
        rel_path = os.path.relpath(root, args.pdb_dir)
        
        for f in files:
            if not f.endswith('.pdb'):
                continue
            
            filepath = os.path.join(root, f)
            
            # 检查符号链接
            if os.path.islink(filepath):
                if not os.path.exists(filepath):
                    broken_symlinks += 1
                    if args.verbose:
                        print(f"   ⚠️  断开的符号链接: {filepath}")
                    continue
            
            if rel_path == '.':
                root_files += 1
                if args.verbose:
                    print(f"   📄 根目录文件: {f}")
            elif len(rel_path) == 2:
                # 验证文件是否在正确的分桶中
                if f.startswith('AF-') and '-F1-model_' in f:
                    protein_id = f.split('-F1-model_')[0].replace('AF-', '')
                    expected_bucket = protein_id[:2]
                    if rel_path != expected_bucket:
                        invalid_files += 1
                        if args.verbose:
                            print(f"   ❌ 文件在错误分桶: {f} (在 {rel_path}，应在 {expected_bucket})")
                    else:
                        bucket_files += 1
            else:
                invalid_files += 1
                if args.verbose:
                    print(f"   ❓ 未知位置文件: {os.path.join(rel_path, f)}")
    
    print("\n📊 验证结果:")
    print(f"   ✓ 分桶目录中的文件: {bucket_files}")
    print(f"   📄 根目录中的文件: {root_files}")
    if root_files > 0:
        print(f"      💡 建议运行 migrate 命令迁移这些文件")
    print(f"   ❌ 位置错误的文件: {invalid_files}")
    print(f"   ⚠️  断开的符号链接: {broken_symlinks}")
    
    if invalid_files == 0 and root_files == 0 and broken_symlinks == 0:
        print("\n✅ 目录结构正常")
    else:
        print("\n⚠️  发现问题，请检查")


def cmd_cleanup(args):
    """清理断开的符号链接"""
    print("\n🧹 清理断开的符号链接")
    print("=" * 50)
    print(f"📁 目录: {args.pdb_dir}")
    print(f"🔍 模式: {'预览（不实际删除）' if args.dry_run else '执行清理'}")
    
    if not os.path.exists(args.pdb_dir):
        print(f"❌ 目录不存在")
        return
    
    removed = 0
    for root, dirs, files in os.walk(args.pdb_dir):
        for f in files:
            filepath = os.path.join(root, f)
            if os.path.islink(filepath) and not os.path.exists(filepath):
                if args.dry_run:
                    print(f"   将删除: {filepath}")
                else:
                    os.remove(filepath)
                    print(f"   已删除: {filepath}")
                removed += 1
    
    print(f"\n{'将要' if args.dry_run else '已'}删除 {removed} 个断开的符号链接")


def main():
    parser = argparse.ArgumentParser(
        description="PDB 文件管理工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
    # 查看统计信息
    python -m seqstudio_pipeline.pdb_manager stats --pdb_dir pdb
    
    # 迁移到分层目录（先预览）
    python -m seqstudio_pipeline.pdb_manager migrate --pdb_dir pdb --dry_run
    
    # 执行迁移
    python -m seqstudio_pipeline.pdb_manager migrate --pdb_dir pdb --no-dry-run
        """
    )
    
    subparsers = parser.add_subparsers(dest='command', help='可用命令')
    
    # stats 命令
    stats_parser = subparsers.add_parser('stats', help='显示目录统计信息')
    stats_parser.add_argument('--pdb_dir', type=str, default='pdb', help='PDB 目录路径')
    stats_parser.add_argument('-v', '--verbose', action='store_true', help='显示详细信息')
    
    # migrate 命令
    migrate_parser = subparsers.add_parser('migrate', help='迁移到分层目录结构')
    migrate_parser.add_argument('--pdb_dir', type=str, default='pdb', help='PDB 目录路径')
    migrate_parser.add_argument('--dry_run', '--dry-run', action='store_true', default=True, help='预览模式（默认）')
    migrate_parser.add_argument('--no-dry-run', dest='dry_run', action='store_false', help='执行实际迁移')
    
    # clear_failed 命令
    clear_parser = subparsers.add_parser('clear_failed', help='清除失败下载记录')
    clear_parser.add_argument('--pdb_dir', type=str, default='pdb', help='PDB 目录路径')
    
    # verify 命令
    verify_parser = subparsers.add_parser('verify', help='验证目录结构')
    verify_parser.add_argument('--pdb_dir', type=str, default='pdb', help='PDB 目录路径')
    verify_parser.add_argument('-v', '--verbose', action='store_true', help='显示详细信息')
    
    # cleanup 命令
    cleanup_parser = subparsers.add_parser('cleanup', help='清理断开的符号链接')
    cleanup_parser.add_argument('--pdb_dir', type=str, default='pdb', help='PDB 目录路径')
    cleanup_parser.add_argument('--dry_run', '--dry-run', action='store_true', default=True, help='预览模式（默认）')
    cleanup_parser.add_argument('--no-dry-run', dest='dry_run', action='store_false', help='执行实际清理')
    
    args = parser.parse_args()
    
    if args.command == 'stats':
        cmd_stats(args)
    elif args.command == 'migrate':
        cmd_migrate(args)
    elif args.command == 'clear_failed':
        cmd_clear_failed(args)
    elif args.command == 'verify':
        cmd_verify(args)
    elif args.command == 'cleanup':
        cmd_cleanup(args)
    else:
        parser.print_help()


if __name__ == '__main__':
    main()


