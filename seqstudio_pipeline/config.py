"""
UniProt Pipeline 配置类

集中管理所有配置参数，提供类型提示和默认值
"""

from dataclasses import dataclass, field
from typing import List, Optional
import argparse


@dataclass
class PipelineConfig:
    """Pipeline 配置类"""
    
    # BLAST 配置
    blast_database: str = "uniprot_swissprot"
    expect_value: float = 0.01
    blast_num_threads: int = 256
    blast_parallel_processes: int = 4  # 减少进程数，每个进程分配更多线程（64线程/进程）
    blast_min_parallel_sequences: int = 256  # 序列数超过此值才启用多进程
    
    # InterProScan 配置
    interproscan_path: str = "interproscan/interproscan-5.75-106.0/interproscan.sh"
    interproscan_libraries: List[str] = field(default_factory=lambda: [
        "PFAM", "PIRSR", "PROSITE_PROFILES", "SUPERFAMILY", "PRINTS",
        "PANTHER", "CDD", "GENE3D", "NCBIFAM", "SFLM", "MOBIDB_LITE",
        "COILS", "PROSITE_PATTERNS", "FUNFAM", "SMART"
    ])
    
    # GO 整合配置
    go_topk: int = 1
    selected_info_types: List[str] = field(default_factory=lambda: ['motif', 'go', 'tmhmm'])
    
    # Foldseek 配置
    use_foldseek: bool = True
    foldseek_database: str = "foldseek_db/sp"
    foldseek_num_threads: int = 64
    
    # PDB 下载配置
    pdb_dir: str = "pdb"
    auto_download_pdb: bool = True
    pdb_download_timeout: int = 30
    pdb_download_processes: int = 64
    use_hierarchical_pdb: bool = True  # 使用分层目录结构（按ID前2字符分桶）
    
    # TMHMM 配置
    tmhmm_path: str = "tmhmm"
    tmhmm_parallel_processes: int = 16
    
    # UniProt 特定配置
    use_uniprot_annotations: bool = True
    run_interproscan_if_no_pfam: bool = True
    max_go_per_protein: int = 20
    min_go_reliability_level: int = 4
    go_source_filter: str = 'all'  # GO 来源筛选策略: 'all' | 'interpro_only' | 'interpro_and_unirule'
    
    # 数据文件路径
    pfam_descriptions_path: Optional[str] = None
    go_info_path: Optional[str] = None
    interpro_data_path: Optional[str] = None
    
    # 并行处理配置
    n_process_prompt: int = 256
    n_process_llm: int = 64
    
    # LLM 配置
    llm_concurrency: int = 50
    use_internal_api: bool = False
    single_round_llm: bool = False  # 是否使用单轮 LLM 推理（更快但质量略低）
    internal_api_url: Optional[str] = None
    internal_api_key: Optional[str] = None
    internal_model_name: Optional[str] = None
    # 外部 API 配置（当 use_internal_api=False 时使用）
    external_api_url: Optional[str] = None
    external_api_key: Optional[str] = None
    external_model_name: Optional[str] = None
    
    # 稳定性配置
    enable_checkpoint: bool = True
    checkpoint_dir: Optional[str] = None
    enable_adaptive_concurrency: bool = True
    min_concurrency: int = 5
    max_concurrency: int = 200
    enable_retry: bool = True
    max_retry_rounds: int = 3
    
    # 批处理配置
    batch_size: int = 1024
    
    # 输出配置
    output_chunk_size: int = 10000
    compress_output: bool = False
    create_index: bool = True
    
    # 调试模式
    debug_mode: bool = False
    
    # 是否写入逐条 LLM 对话 JSONL（与 orphan SeqStudio 脚本字段对齐，便于审计）
    save_llm_calls: bool = True
    
    # 消融实验配置
    ablation_experiment: Optional[str] = None  # 消融实验组名称，如 'llm_only', 'blast_only' 等
    tool_results_cache: Optional[str] = None  # 工具结果缓存文件路径
    skip_tool_run: bool = False  # 是否跳过工具运行，直接从缓存读取
    tools_only: bool = False  # 仅跑工具并写 toolResult 到条目，不调用 LLM（用于为已有注释补 toolResult）
    
    @classmethod
    def from_args(cls, args: argparse.Namespace) -> 'PipelineConfig':
        """从命令行参数创建配置"""
        # 处理 no_ 参数
        enable_checkpoint = args.enable_checkpoint
        if hasattr(args, 'no_checkpoint') and args.no_checkpoint:
            enable_checkpoint = False
            
        enable_adaptive_concurrency = args.enable_adaptive_concurrency
        if hasattr(args, 'no_adaptive_concurrency') and args.no_adaptive_concurrency:
            enable_adaptive_concurrency = False
            
        enable_retry = args.enable_retry
        if hasattr(args, 'no_retry') and args.no_retry:
            enable_retry = False
            
        create_index = args.create_index
        if hasattr(args, 'no_index') and args.no_index:
            create_index = False
        
        use_hierarchical_pdb = args.use_hierarchical_pdb
        if hasattr(args, 'no_hierarchical_pdb') and args.no_hierarchical_pdb:
            use_hierarchical_pdb = False
        
        return cls(
            blast_database=args.blast_database,
            expect_value=args.expect_value,
            blast_num_threads=args.blast_num_threads,
            blast_parallel_processes=args.blast_parallel_processes,
            interproscan_path=args.interproscan_path,
            go_topk=args.go_topk,
            use_foldseek=args.use_foldseek,
            foldseek_database=args.foldseek_database,
            foldseek_num_threads=args.foldseek_num_threads,
            pdb_dir=args.pdb_dir,
            auto_download_pdb=args.auto_download_pdb,
            pdb_download_processes=args.pdb_download_processes,
            use_hierarchical_pdb=use_hierarchical_pdb,
            tmhmm_path=args.tmhmm_path,
            tmhmm_parallel_processes=args.tmhmm_parallel_processes,
            use_uniprot_annotations=args.use_uniprot_annotations,
            run_interproscan_if_no_pfam=args.run_interproscan_if_no_pfam,
            max_go_per_protein=args.max_go_per_protein,
            min_go_reliability_level=args.min_go_reliability_level,
            go_source_filter=getattr(args, 'go_source_filter', 'all'),
            pfam_descriptions_path=args.pfam_descriptions_path,
            go_info_path=args.go_info_path,
            interpro_data_path=args.interpro_data_path,
            n_process_prompt=args.n_process_prompt,
            n_process_llm=args.n_process_llm,
            llm_concurrency=args.llm_concurrency,
            use_internal_api=args.use_internal_api,
            internal_api_url=args.internal_api_url,
            internal_api_key=args.internal_api_key,
            internal_model_name=args.internal_model_name,
            external_api_url=args.external_api_url if hasattr(args, 'external_api_url') else None,
            external_api_key=args.external_api_key if hasattr(args, 'external_api_key') else None,
            external_model_name=args.external_model_name if hasattr(args, 'external_model_name') else None,
            single_round_llm=args.single_round_llm if hasattr(args, 'single_round_llm') else False,
            enable_checkpoint=enable_checkpoint,
            checkpoint_dir=args.checkpoint_dir,
            enable_adaptive_concurrency=enable_adaptive_concurrency,
            min_concurrency=args.min_concurrency,
            max_concurrency=args.max_concurrency,
            enable_retry=enable_retry,
            max_retry_rounds=args.max_retry_rounds,
            batch_size=args.batch_size,
            output_chunk_size=args.output_chunk_size,
            compress_output=args.compress_output,
            create_index=create_index,
            debug_mode=args.debug_mode,
            save_llm_calls=not getattr(args, 'no_save_llm_calls', False),
            ablation_experiment=getattr(args, 'ablation_experiment', None),
            tool_results_cache=getattr(args, 'tool_results_cache', None),
            skip_tool_run=getattr(args, 'skip_tool_run', False),
            tools_only=getattr(args, 'tools_only', False),
        )


def create_argument_parser() -> argparse.ArgumentParser:
    """创建命令行参数解析器"""
    parser = argparse.ArgumentParser(description="UniProt Protein Annotation Pipeline")
    
    # 输入输出参数
    parser.add_argument("--input_json_gz", type=str, required=True,
                       help="输入的 UniProt JSON.gz 文件")
    # 支持两种输出参数名称以保持兼容
    output_group = parser.add_mutually_exclusive_group(required=True)
    output_group.add_argument("--output_jsonl", type=str, default=None,
                             help="输出的 JSONL 文件")
    output_group.add_argument("--output_dir", type=str, default=None,
                             help="输出目录（兼容旧参数）")
    parser.add_argument("--temp_dir", type=str, default="temp_uniprot",
                       help="临时目录")
    
    # BLAST 参数
    parser.add_argument("--blast_database", type=str, default="uniprot_swissprot",
                       help="BLAST 数据库")
    parser.add_argument("--expect_value", type=float, default=0.01,
                       help="BLAST E-value 阈值")
    parser.add_argument("--blast_num_threads", type=int, default=256,
                       help="BLAST 线程数")
    parser.add_argument("--blast_parallel_processes", type=int, default=16,
                       help="BLAST 并行进程数")
    
    # InterProScan 参数
    parser.add_argument("--interproscan_path", type=str,
                       default="interproscan/interproscan-5.75-106.0/interproscan.sh",
                       help="InterProScan 可执行文件路径")
    
    # Foldseek 参数
    parser.add_argument("--use_foldseek", action="store_true", default=True,
                       help="是否使用 Foldseek")
    parser.add_argument("--foldseek_database", type=str, default="foldseek_db/sp",
                       help="Foldseek 数据库路径")
    parser.add_argument("--foldseek_num_threads", type=int, default=64,
                       help="Foldseek 线程数")
    
    # PDB 下载参数
    parser.add_argument("--pdb_dir", type=str, default="pdb",
                       help="PDB 文件目录")
    parser.add_argument("--auto_download_pdb", action="store_true", default=True,
                       help="是否自动下载 PDB 文件")
    parser.add_argument("--pdb_download_processes", type=int, default=64,
                       help="PDB 下载进程数")
    parser.add_argument("--use_hierarchical_pdb", action="store_true", default=True,
                       help="使用分层目录结构存储 PDB 文件（按 ID 前2字符分桶，推荐大规模运行时启用）")
    parser.add_argument("--no_hierarchical_pdb", action="store_true", default=False,
                       help="禁用分层目录结构，使用扁平目录")
    
    # TMHMM 参数
    parser.add_argument("--tmhmm_path", type=str, default="tmhmm",
                       help="TMHMM 可执行文件路径")
    parser.add_argument("--tmhmm_parallel_processes", type=int, default=32,
                       help="TMHMM 并行进程数")
    
    # GO 整合参数
    parser.add_argument("--go_topk", type=int, default=1,
                       help="GO 整合的 top-k 参数")
    
    # 数据文件参数
    parser.add_argument("--pfam_descriptions_path", type=str,
                       default='data/raw_data/all_pfam_descriptions.json',
                       help="Pfam 描述文件路径")
    parser.add_argument("--go_info_path", type=str,
                       default='data/raw_data/go.json',
                       help="GO 信息文件路径")
    parser.add_argument("--interpro_data_path", type=str,
                       default='data/raw_data/interpro_data.json',
                       help="InterPro 数据文件路径")
    
    # 并行处理参数
    parser.add_argument("--n_process_prompt", type=int, default=256,
                       help="prompt 生成的并行进程数")
    parser.add_argument("--n_process_llm", type=int, default=64,
                       help="LLM 答案生成的并行进程数")
    
    # UniProt 特定参数
    parser.add_argument("--use_uniprot_annotations", action="store_true", default=True,
                       help="是否优先使用 UniProt JSON 中的注释")
    parser.add_argument("--run_interproscan_if_no_pfam", action="store_true", default=True,
                       help="如果没有 Pfam 信息是否运行 InterProScan")
    
    # GO 提取优化参数
    parser.add_argument("--max_go_per_protein", type=int, default=20,
                       help="每个蛋白质最多提取的 GO 数量")
    parser.add_argument("--min_go_reliability_level", type=int, default=4, choices=[1, 2, 3, 4, 5],
                       help="最低接受的 GO 可靠性等级")
    parser.add_argument("--go_source_filter", type=str, default='all',
                       choices=['all', 'interpro_only', 'interpro_and_unirule'],
                       help="GO 来源筛选策略: 'all'=保留所有来源(默认), 'interpro_only'=只保留IEA:InterPro, 'interpro_and_unirule'=保留IEA:InterPro和IEA:UniProtKB-UniRule")
    
    # 调试模式参数
    parser.add_argument("--debug_mode", action="store_true", default=False,
                       help="启用调试模式")
    parser.add_argument("--no-save-llm-calls", action="store_true", default=False,
                       dest="no_save_llm_calls",
                       help="不写入 {output_base}_llm_calls.jsonl（默认写入，含单轮 prompt/response 或双轮 messages）")
    
    # 内网 API 参数
    parser.add_argument("--use_internal_api", action="store_true", default=False,
                       help="是否使用内网 API")
    parser.add_argument("--internal_api_url", type=str, default=None,
                       help="内网 API URL")
    parser.add_argument("--internal_api_key", type=str, default=None,
                       help="内网 API 密钥")
    parser.add_argument("--internal_model_name", type=str, default=None,
                       help="内网模型名称")
    
    # 外部 API 参数（当不使用内网 API 时使用）
    parser.add_argument("--external_api_url", type=str, default=None,
                       help="外部 API URL（如不指定则使用默认配置）")
    parser.add_argument("--external_api_key", type=str, default=None,
                       help="外部 API 密钥（如不指定则使用默认配置）")
    parser.add_argument("--external_model_name", type=str, default=None,
                       help="外部模型名称（如不指定则使用默认配置）")
    
    # LLM 并发参数
    parser.add_argument("--llm_concurrency", type=int, default=128,
                       help="LLM API 并发数")
    
    # 单轮 LLM 模式
    parser.add_argument("--single_round_llm", action="store_true", default=False,
                       help="启用单轮 LLM 推理模式（更快但质量略低，适合大批量处理）")
    
    # 稳定性参数
    parser.add_argument("--enable_checkpoint", action="store_true", default=True,
                       help="启用断点续传")
    parser.add_argument("--no_checkpoint", action="store_true", default=False,
                       help="禁用断点续传")
    parser.add_argument("--checkpoint_dir", type=str, default=None,
                       help="检查点目录")
    parser.add_argument("--enable_adaptive_concurrency", action="store_true", default=True,
                       help="启用自适应并发控制")
    parser.add_argument("--no_adaptive_concurrency", action="store_true", default=False,
                       help="禁用自适应并发控制")
    parser.add_argument("--min_concurrency", type=int, default=5,
                       help="最小并发数")
    parser.add_argument("--max_concurrency", type=int, default=256,
                       help="最大并发数")
    parser.add_argument("--enable_retry", action="store_true", default=True,
                       help="启用失败任务重试")
    parser.add_argument("--no_retry", action="store_true", default=False,
                       help="禁用失败任务重试")
    parser.add_argument("--max_retry_rounds", type=int, default=3,
                       help="最大重试轮数")
    
    # 批处理参数
    parser.add_argument("--batch_size", type=int, default=1024,
                       help="批处理大小")
    
    # 输出分片参数
    parser.add_argument("--output_chunk_size", type=int, default=10000,
                       help="输出分片大小")
    parser.add_argument("--compress_output", action="store_true", default=False,
                       help="启用输出压缩")
    parser.add_argument("--create_index", action="store_true", default=True,
                       help="创建索引文件")
    parser.add_argument("--no_index", action="store_true", default=False,
                       help="禁用索引文件生成")
    
    # 消融实验参数
    parser.add_argument("--ablation_experiment", type=str, default=None,
                       help="消融实验组名称（如 'llm_only', 'blast_only', 'blast_unirule_interpro_foldseek' 等）。如果指定，将使用消融实验的 prompt 生成器，根据配置过滤工具数据")
    
    # 工具数据缓存参数（用于消融实验，从已有结果中提取工具数据）
    parser.add_argument("--tool_results_cache", type=str, default=None,
                       help="工具结果缓存文件路径（.jsonl.gz格式）。如果指定，将从缓存中读取工具数据，而不是重新运行工具")
    parser.add_argument("--skip_tool_run", action="store_true", default=False,
                       help="跳过工具运行，直接从工具结果缓存中读取工具数据（需要同时指定 --tool_results_cache）")
    parser.add_argument("--tools_only", action="store_true", default=False,
                       help="仅运行工具（BLAST/Foldseek/TMHMM 等）并将 toolResult 写入条目，不调用 LLM；输入条目可含已有注释（seqStudioComments 等），输出为原条目 + toolResult")
    
    return parser

