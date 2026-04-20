"""
命令行入口

支持通过 python -m seqstudio_pipeline 运行
"""

import os
from .config import create_argument_parser, PipelineConfig
from .pipeline import UniProtPipeline


def main():
    """命令行入口函数"""
    parser = create_argument_parser()
    args = parser.parse_args()
    
    # 处理输出路径（兼容 --output_jsonl 和 --output_dir）
    if args.output_jsonl:
        output_jsonl = args.output_jsonl
    elif args.output_dir:
        # 如果提供的是目录，则在目录下创建输出文件
        os.makedirs(args.output_dir, exist_ok=True)
        input_base = os.path.splitext(os.path.basename(args.input_json_gz))[0]
        if input_base.endswith('.json'):
            input_base = input_base[:-5]
        output_jsonl = os.path.join(args.output_dir, f"{input_base}_annotated.jsonl")
    else:
        raise ValueError("必须提供 --output_jsonl 或 --output_dir 参数")
    
    # 将处理后的 output_jsonl 设置回 args 以供 config 使用
    args.output_jsonl = output_jsonl
    
    # 从命令行参数创建配置
    config = PipelineConfig.from_args(args)
    
    # 创建并运行 pipeline
    pipeline = UniProtPipeline(config)
    pipeline.run(args.input_json_gz, output_jsonl, args.temp_dir)


if __name__ == "__main__":
    main()

