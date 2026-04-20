"""
从 BLAST / Foldseek 原始结果中选取与 GO 转移一致的首个非自身 hit，生成 LLM prompt 前的 hit 摘要。
"""

import os
from typing import Any, Dict, List, Optional

_pid2seq_cache: Optional[Dict[str, str]] = None

BLAST_HIT_NOTE = (
    "GO terms listed below are transferred from this Swiss-Prot hit (sequence homology). "
    "Down-weight or doubt homology-derived GOs when identity/query coverage is low or the alignment is short."
)

FOLDSEEK_HIT_NOTE = (
    "GO terms listed below are transferred from this reference protein via structural alignment (Foldseek), "
    "independent of the BLAST sequence hit above. "
    "fident is Foldseek fold identity (%), not amino-acid sequence identity."
)


def _load_pid2seq() -> Dict[str, str]:
    global _pid2seq_cache
    if _pid2seq_cache is not None:
        return _pid2seq_cache
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "data", "processed_data", "swissprot_pid2seq.json")
    if not os.path.isfile(path):
        _pid2seq_cache = {}
        return _pid2seq_cache
    import json

    with open(path, "r", encoding="utf-8") as f:
        _pid2seq_cache = json.load(f)
    return _pid2seq_cache


def _first_non_self_hit(
    results: List[Dict[str, Any]],
    query_sequence: str,
    pid2seq: Dict[str, str],
) -> Optional[Dict[str, Any]]:
    """与 GO 整合中 extract_*_go_ids(topk>=1) 一致：跳过与 query 序列完全相同的 hit。"""
    if not results:
        return None
    if not query_sequence:
        return results[0]
    for r in results:
        hit_id = r.get("ID", "")
        if not hit_id:
            continue
        if pid2seq.get(hit_id) == query_sequence:
            continue
        return r
    return None


def build_blast_hit_context(blast_info: Dict, protein_id: str) -> Optional[Dict[str, Any]]:
    if not blast_info or protein_id not in blast_info:
        return None
    entry = blast_info[protein_id]
    sequence = entry.get("sequence") or ""
    results = entry.get("blast_results") or []
    if not results:
        return None
    pid2seq = _load_pid2seq()
    hit = _first_non_self_hit(results, sequence, pid2seq)
    if not hit:
        return None
    subj = hit.get("SubjectCoverage%")
    return {
        "hit_uniprot_id": hit.get("ID"),
        "identity_pct": hit.get("Identity%"),
        "query_coverage_pct": hit.get("Coverage%"),
        "subject_coverage_pct": subj,
        "evalue": str(hit.get("E-value", "")),
        "bit_score": hit.get("Bit Score"),
        "align_length": hit.get("AlignLength"),
        "note": BLAST_HIT_NOTE,
    }


def build_foldseek_hit_context(foldseek_info: Dict, protein_id: str) -> Optional[Dict[str, Any]]:
    if not foldseek_info or protein_id not in foldseek_info:
        return None
    entry = foldseek_info[protein_id]
    sequence = entry.get("sequence") or ""
    results = entry.get("foldseek_results") or []
    if not results:
        return None
    pid2seq = _load_pid2seq()
    hit = _first_non_self_hit(results, sequence, pid2seq)
    if not hit:
        return None
    fident = hit.get("fident")
    if fident is None:
        fident = hit.get("Identity%")
    return {
        "hit_uniprot_id": hit.get("ID"),
        "fident_pct": fident,
        "evalue": str(hit.get("E-value", "")),
        "bit_score": hit.get("Bit Score"),
        "align_length": hit.get("alnlen"),
        "coverage_pct": hit.get("Coverage%"),
        "note": FOLDSEEK_HIT_NOTE,
    }


def attach_homology_hit_context(
    tool_data: Dict[str, Any],
    protein_id: str,
    blast_info: Optional[Dict] = None,
    foldseek_info: Optional[Dict] = None,
) -> None:
    """就地写入 tool_data['BLAST']['hit_context'] / ['Foldseek']['hit_context']。"""
    if "BLAST" not in tool_data:
        tool_data["BLAST"] = {"go_terms": [], "hit_context": None}
    if "Foldseek" not in tool_data:
        tool_data["Foldseek"] = {"go_terms": [], "hit_context": None}
    if "hit_context" not in tool_data["BLAST"]:
        tool_data["BLAST"]["hit_context"] = None
    if "hit_context" not in tool_data["Foldseek"]:
        tool_data["Foldseek"]["hit_context"] = None

    if blast_info:
        tool_data["BLAST"]["hit_context"] = build_blast_hit_context(blast_info, protein_id)
    if foldseek_info:
        tool_data["Foldseek"]["hit_context"] = build_foldseek_hit_context(foldseek_info, protein_id)
