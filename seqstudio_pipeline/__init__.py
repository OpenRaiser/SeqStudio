"""
UniProt 蛋白质注释 Pipeline

专门用于处理 UniProt JSON.gz 数据的蛋白质注释流程。

主要功能：
1. 解析 UniProt JSON.gz 文件
2. 自动下载 PDB 文件
3. 运行 BLAST、Foldseek、TMHMM、InterProScan 等工具
4. 整合 GO 注释
5. 使用 LLM 生成功能描述和结构化预测
6. 输出 JSONL 格式结果

使用示例：
    from seqstudio_pipeline import UniProtPipeline, PipelineConfig
    
    config = PipelineConfig(
        blast_database="uniprot_swissprot",
        use_foldseek=True,
        llm_concurrency=50
    )
    
    pipeline = UniProtPipeline(config)
    pipeline.run(
        input_json_gz="input.json.gz",
        output_jsonl="output.jsonl"
    )

命令行使用：
    python -m seqstudio_pipeline --input_json_gz input.json.gz --output_jsonl output.jsonl
"""

from .config import PipelineConfig, create_argument_parser
from .pipeline import UniProtPipeline
from .parsers import UniProtParser, create_temp_fasta
from .tools import BLASTRunner, FoldseekRunner, TMHMMRunner, InterProScanRunner
from .pdb_downloader import PDBDownloader
from .go_handler import GOAnnotationExtractor, GOIntegrator
from .llm_handler import PromptGenerator, LLMCaller, get_default_structured_prediction
from .output_handler import ShardedOutputWriter, MetadataGenerator, OutputFormatter

__version__ = "2.0.0"
__author__ = "SeqStudio"

__all__ = [
    # 主类
    "UniProtPipeline",
    "PipelineConfig",
    
    # 解析器
    "UniProtParser",
    "create_temp_fasta",
    
    # 工具运行器
    "BLASTRunner",
    "FoldseekRunner", 
    "TMHMMRunner",
    "InterProScanRunner",
    "PDBDownloader",
    
    # GO 处理
    "GOAnnotationExtractor",
    "GOIntegrator",
    
    # LLM 处理
    "PromptGenerator",
    "LLMCaller",
    "get_default_structured_prediction",
    
    # 输出处理
    "ShardedOutputWriter",
    "MetadataGenerator",
    "OutputFormatter",
    
    # 工具函数
    "create_argument_parser",
]


