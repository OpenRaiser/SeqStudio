<a id="top"></a>

<div align="center">

<img src="assets/main.png" alt="SeqStudio hero" width="860" />

# SeqStudio

<p>
  <a href="README_zh.md"><img src="https://img.shields.io/badge/中文-README_zh-1a1a2e?style=for-the-badge" alt="Chinese README"></a>
  <a href="README.md"><img src="https://img.shields.io/badge/English-README-1a1a2e?style=for-the-badge" alt="English README (default)"></a>
</p>

**A generative reasoning system for protein functional annotation** — SeqStudio orchestrates heterogeneous evidence from **sequence homology, structural similarity, domain architecture, and membrane topology** within an LLM framework, semantically integrating outputs from BLAST, InterProScan, Foldseek, and TMHMM into structured annotations and natural-language narratives (with confidence scores and provenance), serializable as JSON / JSONL.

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
  <a href="#overview"><b>Overview</b></a> ·
  <a href="#methods-and-figures"><b>Methods & figures</b></a> ·
  <a href="#capabilities"><b>Capabilities</b></a> ·
  <a href="#quick-start"><b>Quick start</b></a> ·
  <a href="#documentation"><b>Documentation</b></a> ·
  <a href="#citation"><b>Citation</b></a>
</p>

</div>

---

<a id="overview"></a>

## Overview

The rapid growth of sequencing and structure prediction has made **functional annotation** a persistent bottleneck. Classical **pattern-matching** pipelines (similarity search, domain signatures, rule propagation) excel at detecting **isolated signals**, yet they rarely reconcile heterogeneous or conflicting evidence into **mechanistic**, curator-style narratives as in UniProtKB/Swiss-Prot.

**SeqStudio** organizes these computational signals into a unified, multi-view evidence object and performs conditional generation under an LLM with **explicit tool outputs and a constrained schema**: on Swiss-Prot, consistency with expert curation exceeds **91%** across six functional dimensions; performance remains stable on **2025 newly deposited** sequences held out from foundation-model training corpora, supporting **reasoning-based generalization rather than memorization**. On large-scale, sparsely annotated UniProtKB/TrEMBL–like sets, median filled functional fields can rise from roughly **1–3** to **5–6**, with self-reported confidence enabling triage and large savings versus fully manual curation (see the manuscript for details).

**This repository** ships a **reproducible annotation software stack** for local or cluster use: evidence collection, GO/Pfam semantic enrichment, prompt orchestration, structured prediction, and JSONL export. Web interfaces, large-scale benchmark harnesses, and ablation plots described in the paper are distributed separately where applicable; this tree focuses on **two executable entry points** for installation, auditing, and downstream development.

<p align="right"><a href="#top">Back to top</a></p>

---

<a id="methods-and-figures"></a>

## Methods and figures

### Teaser: from pattern matching to integrative curation

<div align="center">

<img src="assets/teaser_readme.png" alt="SeqStudio teaser: traditional tools vs this work" width="95%" />

<p><sub>Traditional approaches (BLAST, InterProScan, UniRule/ARBA, etc.) retrieve fragmented signals by similarity or rules; SeqStudio integrates these sources in a generative reasoning framework aimed at expert-like judgment.</sub></p>

</div>

### Framework: four-stage annotation pipeline

<div align="center">

<img src="assets/framework_readme.png" alt="SeqStudio framework overview" width="95%" />

<p><sub>Multi-source evidence acquisition → context-driven reasoning → structured report (confidence + provenance) → optional human–AI dialogue.</sub></p>

</div>

**Evidence views (aligned with the paper Methods)**

| View | Typical tools / sources | Role |
|------|-------------------------|------|
| Evolution & homology | BLAST (e.g. vs Swiss-Prot) | Whole-sequence homology and transfer hints |
| Domains & rules | InterProScan, UniRule, … | Modular units and expert-encoded logic |
| 3D fold | Foldseek | Fold-level neighbors when sequence similarity is weak |
| Topology & membranes | TMHMM | TM segment count and topology; constraints on localization and class |

**Structured outputs** cover multiple functional dimensions (e.g. protein family, molecular function, enzyme information, pathways, subcellular location, structural class). Each field includes a **confidence** score and **support** provenance (motifs, GO IDs, tool sources) for database ingestion and human review.

<p align="right"><a href="#top">Back to top</a></p>

---

<a id="capabilities"></a>

## Core capabilities

| Input | Entry command | Notes |
|-------|---------------|-------|
| **FASTA + PDB** (one subdirectory per protein, or flat pairs under `data/datasets/`) | `python -m seq_annotation` | Optional Bash: `bash scripts/run_fasta_pdb_annotation.sh` |
| **UniProt-style JSON.gz** (gzip JSON with `results` array, etc.) | `python -m seqstudio_pipeline` | See `scripts/run_uniprot_json_gz_shards.example.sh` for sharded runs |

Implementations live in **`seq_annotation/`** and **`seqstudio_pipeline/`**; shared code is under **`utils/`** and **`tools/`**. There is **no** root-level `seqstudio_pipeline.py` to avoid import/name clashes with the **`seqstudio_pipeline/`** package.

<p align="right"><a href="#top">Back to top</a></p>

---

<a id="quick-start"></a>

## Quick start

```bash
git clone https://github.com/OpenRaiser/SeqStudio.git
cd SeqStudio

conda env create -f environment.yml
conda activate bioanalysis
pip install -r requirements.txt

bash setup.sh
```

`setup.sh` guides or checks BLAST, Foldseek, InterProScan, and other bulky dependencies; runtime depends on your network. **After installation**, configure (see the guide):

- `JAVA_HOME` (**Java 11** for InterProScan)
- **TMHMM** (license restrictions; install locally and add to `PATH` or pass `--tmhmm_path`)
- **`EXTERNAL_API_KEY`** (optional API URL / model name)
- Three auxiliary JSON files under **`data/raw_data/`** (Pfam / GO / InterPro) are **bundled** with sensible defaults; updated dumps may be obtained from [**Hugging Face: OpenRaiser/SeqStudio**](https://huggingface.co/datasets/OpenRaiser/SeqStudio)

Sanity check:

```bash
which python blastp foldseek tmhmm interproscan.sh 2>/dev/null || true
test -f data/raw_data/go.json && echo "go.json OK" || echo "missing go.json"
```

Dry / minimal run (see `--help` for flags such as `--dry_run`):

```bash
python -m seq_annotation --proteins_root examples --dry_run
python -m seqstudio_pipeline --help
```

<p align="right"><a href="#top">Back to top</a></p>

---

<a id="documentation"></a>

## Documentation

| File | Contents |
|------|----------|
| [**`docs/GUIDE.md`**](docs/GUIDE.md) | **Single source of truth** (install, env vars, both pipelines, data, release notes) |
| [**`docs/LAYOUT.md`**](docs/LAYOUT.md) | Directory tree and command map |
| [**`docs/README.md`**](docs/README.md) | Doc index |

Example inputs: [**`examples/README.md`**](examples/README.md).

<p align="right"><a href="#top">Back to top</a></p>

---

<a id="citation"></a>

## Citation

If you use SeqStudio or the following manuscript, please cite:

_Liu, Y., Shen, L., Xu, T., Wu, Y., Xu, J., Pan, C., Liu, Q., Pan, J., Zhang, Y., Wei, J., Li, S., Chen, J., Zhou, X., He, C., Ni, J., & Tan, C._ **Generative reasoning emulating expert curation moves protein functional annotation beyond pattern matching at scale.** Manuscript (2026).

```bibtex
@misc{seqstudio2026manuscript,
  title        = {Generative reasoning emulating expert curation moves protein functional annotation beyond pattern matching at scale},
  author       = {Liu, Yumou and Shen, Lingdong and Xu, Tongyue and Wu, Yujun and Xu, Jinhang and Pan, Chenkai and Liu, Qi and Pan, Jiabao and Zhang, Yijie and Wei, Jingxuan and Li, Siyuan and Chen, Jintao and Zhou, Xuanhe and He, Conghui and Ni, Jinren and Tan, Cheng},
  year         = {2026},
  howpublished = {\url{https://github.com/OpenRaiser/SeqStudio}}
}
```

Data and extensions: [Hugging Face — OpenRaiser/SeqStudio](https://huggingface.co/datasets/OpenRaiser/SeqStudio).

<p align="right"><a href="#top">Back to top</a></p>

---

## License

This project is released under the **MIT License**; see [**`LICENSE`**](LICENSE).

---

<div align="center">

<sub>SeqStudio — tool-grounded evidence integration for generative protein annotation</sub>

</div>
