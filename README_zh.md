<a id="top"></a>

<div align="center">

<img src="assets/main.png" alt="SeqStudio 主视觉" width="860" />

# SeqStudio

<p>
  <a href="README_zh.md"><img src="https://img.shields.io/badge/中文-README_zh-1a1a2e?style=for-the-badge" alt="中文 README"></a>
  <a href="README.md"><img src="https://img.shields.io/badge/English-README-1a1a2e?style=for-the-badge" alt="English README (default)"></a>
</p>

**面向蛋白质功能注释的生成式推理系统** — 在大型语言模型（LLM）框架下编排**序列同源性、结构相似性、结构域架构与跨膜拓扑**等多源证据，将 BLAST、InterProScan、Foldseek、TMHMM 等工具输出**语义化整合**为与专家策展风格一致的结构化注释与自然语言说明（含置信度与证据溯源，可序列化为 JSON / JSONL）。

<p>
  <a href="#citation"><img src="https://img.shields.io/badge/Paper-Manuscript-8B5CF6?style=for-the-badge&logo=readthedocs&logoColor=white" alt="Paper"></a>
  <a href="https://github.com/OpenRaiser/SeqStudio"><img src="https://img.shields.io/badge/GitHub-OpenRaiser%2FSeqStudio-181717?style=for-the-badge&logo=github&logoColor=white" alt="GitHub"></a>
  <a href="https://huggingface.co/datasets/OpenRaiser/SeqStudio"><img src="https://img.shields.io/badge/Dataset-HuggingFace-FFD21F?style=for-the-badge&logo=huggingface&logoColor=000" alt="Hugging Face"></a>
</p>

<p>
  <img src="https://img.shields.io/badge/Python-3.10-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/Conda-bioanalysis-44A833?style=for-the-badge&logo=anaconda&logoColor=white" alt="Conda">
  <img src="https://img.shields.io/badge/License-MIT-16A34A?style=for-the-badge" alt="License">
</p>

<p>
  <a href="#项目介绍"><b>项目介绍</b></a> ·
  <a href="#方法与图示"><b>方法与图示</b></a> ·
  <a href="#核心能力"><b>核心能力</b></a> ·
  <a href="#快速开始"><b>快速开始</b></a> ·
  <a href="#文档"><b>文档</b></a> ·
  <a href="#citation"><b>引用</b></a>
</p>

</div>

---

## 项目介绍

基因组与结构预测数据的指数增长，使蛋白质**功能注释**成为持续瓶颈：传统「模式匹配」流水线（相似性检索、结构域签名、规则传播）擅长检出**孤立信号**，却难以像 UniProtKB/Swiss-Prot **专家策展**那样，对异质、甚至相互矛盾的证据进行权衡、消解冲突，并给出**机制层面**的一致解释。

**SeqStudio** 将上述多类计算证据组织为统一的多视角证据对象，由 LLM 在**显式工具输出与受控输出模式**约束下进行条件生成：在 Swiss-Prot 金标准上，六个功能维度与专家记录的一致性可达 **91%+**；在 **2025 年新入库、且未出现在各基座模型训练语料中** 的 held-out 序列上仍保持稳定表现，支持「推理泛化而非简单记忆」的解释。面向 UniProtKB/TrEMBL 等大规模低注释密度序列时，系统可将中位「已填功能字段数」由约 **1–3** 提升至约 **5–6**，并结合自报告置信度实现 triage，显著压缩相对纯人工策展的时间与成本（详见论文）。

**本仓库**提供可在本地或集群上复现的**注释软件栈**：证据采集、GO / Pfam 等语义富集、提示编排、结构化预测与 JSONL 写出。论文中的 Web 交互界面、特定大规模评测流水线与消融图表等，以论文与数据发布页为准；此处代码树聚焦**两条可执行注释入口**，便于安装、审计与二次开发。

<p align="right"><a href="#top">返回顶部</a></p>

---

## 方法与图示

### Teaser：从模式匹配到策展式整合

<div align="center">

<img src="assets/teaser_readme.png" alt="SeqStudio Teaser：传统方法与本研究对比示意" width="95%" />

<p><sub>传统方法（BLAST、InterProScan、UniRule/ARBA 等）通过相似性或规则检索得到分散信号；SeqStudio 在生成式推理框架内整合这些证据来源，以逼近专家策展式的综合判断。</sub></p>

</div>

### 框架：四阶段注释流水线

<div align="center">

<img src="assets/framework_readme.png" alt="SeqStudio 生成式蛋白质功能注释框架总览" width="95%" />

<p><sub>多源证据获取 → 上下文驱动推理 → 结构化报告（含置信度与溯源）→ 可选的人机对话扩展。</sub></p>

</div>

**证据视角（与论文 Methods 一致）**

| 视角 | 典型工具 / 来源 | 作用摘要 |
|------|-----------------|----------|
| 进化与同源 | BLAST（如对 Swiss-Prot） | 全序列水平的同源与注释迁移线索 |
| 结构域与规则 | InterProScan、UniRule 等 | 模块化功能单元与专家编码规则 |
| 三维折叠 | Foldseek | 序列相似性不足时的折叠级邻居 |
| 拓扑与膜定位 | TMHMM | 跨膜段数与拓扑，约束亚细胞与功能类别 |

**结构化输出**围绕多维功能刻画（如蛋白质家族、分子功能、酶学信息、通路、亚细胞定位、结构类别等），每项附带**置信度**与指向具体 motif / GO / 工具来源的 **support** 字段，便于数据库入库与人工复核。

<p align="right"><a href="#top">返回顶部</a></p>

---

## 核心能力

| 输入形态 | 入口命令 | 说明 |
|----------|----------|------|
| **FASTA + PDB**（每蛋白一子目录，或 `data/datasets/` 下扁平配对） | `python -m seq_annotation` | 可选 Bash：`bash scripts/run_fasta_pdb_annotation.sh` |
| **UniProt 风格 JSON.gz**（gzip 内 JSON，`results` 数组等） | `python -m seqstudio_pipeline` | 多分片顺序跑可参考 `scripts/run_uniprot_json_gz_shards.example.sh` |

实现分别位于 Python 包 **`seq_annotation/`** 与 **`seqstudio_pipeline/`**；共用逻辑在 **`utils/`**、**`tools/`**。根目录**不提供**与包同名的 `seqstudio_pipeline.py`，避免「单文件脚本」与「包目录」混用带来的导入歧义。

<p align="right"><a href="#top">返回顶部</a></p>

---

## 快速开始

```bash
git clone https://github.com/OpenRaiser/SeqStudio.git
cd SeqStudio

conda env create -f environment.yml
conda activate bioanalysis
pip install -r requirements.txt

bash setup.sh
```

`setup.sh` 会引导或检查 BLAST、Foldseek、InterProScan 等与体积相关的依赖；耗时与网络环境有关。**完整安装后还须自行配置**（详见手册）：

- `JAVA_HOME`（InterProScan 需 **Java 11**）
- **TMHMM**（许可证约束，需用户自行获取并加入 `PATH` 或通过参数指定）
- **`EXTERNAL_API_KEY`**（及可选的 API URL / 模型名）
- **`data/raw_data/`** 下三份 JSON（Pfam / GO / InterPro 辅助描述）**已随仓库提供**，默认路径即可；亦可从 [**Hugging Face：OpenRaiser/SeqStudio**](https://huggingface.co/datasets/OpenRaiser/SeqStudio) 获取更新版本覆盖

自检示例：

```bash
which python blastp foldseek tmhmm interproscan.sh 2>/dev/null || true
test -f data/raw_data/go.json && echo "go.json OK" || echo "缺少 go.json"
```

最小干跑（不触发完整外部工具链时可用 `--dry_run` 等，以 `--help` 为准）：

```bash
python -m seq_annotation --proteins_root examples --dry_run
python -m seqstudio_pipeline --help
```

<p align="right"><a href="#top">返回顶部</a></p>

---

## 文档

| 文档 | 内容 |
|------|------|
| [**`docs/GUIDE.md`**](docs/GUIDE.md) | **统一使用手册**（安装、环境变量、两条管线、数据与发布说明） |
| [**`docs/LAYOUT.md`**](docs/LAYOUT.md) | 目录树与入口命令对照 |
| [**`docs/README.md`**](docs/README.md) | 文档索引 |

示例数据说明见 [**`examples/README.md`**](examples/README.md)。

<p align="right"><a href="#top">返回顶部</a></p>

---

<a id="citation"></a>

## 引用

若 SeqStudio 或下列稿件对您的研究有帮助，请引用：

_Liu, Y., Shen, L., Xu, T., Wu, Y., Xu, J., Pan, C., Liu, Q., Pan, J., Zhang, Y., Wei, J., Li, S., Chen, J., Zhou, X., He, C., Ni, J., & Tan, C._ **Generative reasoning emulating expert curation moves protein functional annotation beyond pattern matching at scale.** Manuscript (2026).

```bibtex
@misc{seqstudio2026manuscript,
  title        = {Generative reasoning emulating expert curation moves protein functional annotation beyond pattern matching at scale},
  author       = {Liu, Yumou and Shen, Lingdong and Xu, Tongyue and Wu, Yujun and Xu, Jinhang and Pan, Chenkai and Liu, Qi and Pan, Jiabao and Zhang, Yijie and Wei, Jingxuan and Li, Siyuan and Chen, Jintao and Zhou, Xuanhe and He, Conghui and Ni, Jinren and Tan, Cheng},
  year         = {2026},
  howpublished = {\url{https://github.com/OpenRaiser/SeqStudio}}
}
```

数据与扩展资源：[Hugging Face — OpenRaiser/SeqStudio](https://huggingface.co/datasets/OpenRaiser/SeqStudio)。

<p align="right"><a href="#top">返回顶部</a></p>

---

## 许可证

本项目采用 **MIT License**，见 [**`LICENSE`**](LICENSE)。

---

<div align="center">

<sub>SeqStudio — 工具落地的证据整合与生成式蛋白质功能注释</sub>

</div>
