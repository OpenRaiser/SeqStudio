# `data/raw_data/`（随仓库发布）

本目录包含 SeqStudio 运行所需的 **三份辅助 JSON**（与论文实验及 [Hugging Face 数据集](https://huggingface.co/datasets/OpenRaiser/SeqStudio) 所用版本对齐），便于 clone 后即可跑通（仍需完成 `setup.sh`、TMHMM、LLM 密钥等，见 [docs/GUIDE.md](../../docs/GUIDE.md)）。

| 文件 | 约大小 | 用途 |
|------|--------|------|
| `all_pfam_descriptions.json` | ~17 MB | Pfam 描述 |
| `go.json` | ~75 MB | GO 图（JSON） |
| `interpro_data.json` | ~53 MB | InterPro 元数据 |

**许可证与再分发**：数据分别来自 **Pfam / GO / InterPro** 等公开资源，各自遵循其官方条款（如 GO 的 [CC BY 4.0](https://geneontology.org/docs/go-citation-policy/) 等）。若你用于商业产品或再发布衍生数据，请自行核对最新许可；必要时用官方全量下载替换本目录文件。

**更新数据**：可将新版本文件覆盖同名路径，或通过命令行 `--pfam_descriptions_path`、`--go_info_path`、`--interpro_data_path` 指向其它路径。

**仓库体积**：三文件合计约 **145 MB**，`git clone` 会略慢；若希望减小仓库，可改回「文档 + Hugging Face 链接」分发，并从本仓库移除这些 JSON（改用 Git LFS 或外链）。
