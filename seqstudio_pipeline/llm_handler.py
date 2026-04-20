"""
LLM 调用处理模块

负责生成 prompts 和调用 LLM API
"""

import os
import json
import time
import concurrent.futures
from threading import Lock, Semaphore, Thread
from typing import Dict, List, Optional, Callable, Set

from jinja2 import Template

from utils.openai_access import (
    call_chatgpt, call_chatgpt_with_messages,
    call_chatgpt_internal, call_chatgpt_with_messages_internal
)
from utils.progress_monitor import ProgressMonitor, format_duration
from utils.prompts import FUNCTION_PROMPT, STRUCTURED_PREDICTION_PROMPT_WITH_EVIDENCE, SINGLE_ROUND_PROMPT
from utils.protein_go_analysis import get_go_definitions_batch

from .homology_context import attach_homology_hit_context


# Prompt 模板（优化版本：按信息类型组织，便于 LLM 理解）
PROMPT_TEMPLATE = FUNCTION_PROMPT + '\n' + """
## Input Information

{%- if tool_data.InterProScan.pfam_domains or tool_data.InterProScan.interpro_entries or tool_data.InterProScan.structure_classification or tool_data.InterProScan.family_classification or tool_data.InterProScan.conserved_domains %}

### 1. Protein Domain & Family Analysis (from InterProScan)

{%- if tool_data.InterProScan.interpro_entries %}
**InterPro Integrated Signatures:**
{%- for entry in tool_data.InterProScan.interpro_entries %}
  - {{entry.id}}: {{entry.description}}
{%- endfor %}
{%- endif %}

{%- if tool_data.InterProScan.pfam_domains %}
**Pfam Protein Domains:**
{%- for domain in tool_data.InterProScan.pfam_domains %}
  - {{domain.pfam_id}}: {{domain.description}}
{%- endfor %}
{%- endif %}

{%- if tool_data.InterProScan.structure_classification %}
**Structural Classification:**
{%- for entry in tool_data.InterProScan.structure_classification %}
  - [{{entry.database}}] {{entry.id}}: {{entry.description}}
{%- endfor %}
{%- endif %}

{%- if tool_data.InterProScan.family_classification %}
**Protein Family Classification:**
{%- for entry in tool_data.InterProScan.family_classification %}
  - [{{entry.database}}] {{entry.id}}: {{entry.description}}
{%- endfor %}
{%- endif %}

{%- if tool_data.InterProScan.conserved_domains %}
**Conserved Domains:**
{%- for entry in tool_data.InterProScan.conserved_domains %}
  - [{{entry.database}}] {{entry.id}}: {{entry.description}}
{%- endfor %}
{%- endif %}
{%- endif %}

{%- if tool_data.InterProScan.go_terms or tool_data.BLAST.go_terms or tool_data.Foldseek.go_terms or tool_data.BLAST.hit_context or tool_data.Foldseek.hit_context %}

### 2. Gene Ontology (GO) Annotations

{%- if tool_data.InterProScan.go_terms %}
**From Domain Analysis (InterProScan):**
{%- for go_term in tool_data.InterProScan.go_terms %}
  - GO:{{go_term.go_id}}{% if go_term.go_term %} [{{go_term.go_term}}]{% endif %} (Evidence: {{go_term.evidence_type}})
    Definition: {{go_term.definition}}
{%- endfor %}
{%- endif %}

{%- if tool_data.BLAST.hit_context or tool_data.BLAST.go_terms %}
**From Sequence Homology (BLAST):**
{%- if tool_data.BLAST.hit_context %}
**Homology hit (sequence BLAST; GOs below are inferred from this Swiss-Prot hit):**
  - Hit UniProt ID: {{ tool_data.BLAST.hit_context.hit_uniprot_id }}
  - Sequence identity (%): {{ tool_data.BLAST.hit_context.identity_pct }}
  - Query coverage (%): {{ tool_data.BLAST.hit_context.query_coverage_pct }}
  - Subject coverage (%): {% if tool_data.BLAST.hit_context.subject_coverage_pct is not none %}{{ tool_data.BLAST.hit_context.subject_coverage_pct }}{% else %}N/A{% endif %}
  - E-value: {{ tool_data.BLAST.hit_context.evalue }}
  - Bit score: {{ tool_data.BLAST.hit_context.bit_score }}
  - Aligned length: {% if tool_data.BLAST.hit_context.align_length is not none %}{{ tool_data.BLAST.hit_context.align_length }}{% else %}N/A{% endif %}
  - Note: {{ tool_data.BLAST.hit_context.note }}

{%- endif %}
{%- if tool_data.BLAST.go_terms %}
{%- for go_term in tool_data.BLAST.go_terms %}
  - GO:{{go_term.go_id}} (E-value: {{go_term.evalue}})
    Definition: {{go_term.definition}}
{%- endfor %}
{%- endif %}
{%- endif %}

{%- if tool_data.Foldseek.hit_context or tool_data.Foldseek.go_terms %}
**From Structure Homology (Foldseek):**
{%- if tool_data.Foldseek.hit_context %}
**Structural homology hit (Foldseek; GOs below are inferred from this reference; independent of BLAST):**
  - Hit UniProt ID: {{ tool_data.Foldseek.hit_context.hit_uniprot_id }}
  - Foldseek fident (%): {{ tool_data.Foldseek.hit_context.fident_pct }} (structure similarity, not sequence identity)
  - E-value: {{ tool_data.Foldseek.hit_context.evalue }}
  - Bit score: {{ tool_data.Foldseek.hit_context.bit_score }}
  - Aligned length (alnlen, from Foldseek): {% if tool_data.Foldseek.hit_context.align_length is not none %}{{ tool_data.Foldseek.hit_context.align_length }}{% else %}N/A{% endif %}
  - Coverage% (Foldseek output field): {% if tool_data.Foldseek.hit_context.coverage_pct is not none %}{{ tool_data.Foldseek.hit_context.coverage_pct }}{% else %}N/A{% endif %}
  - Note: {{ tool_data.Foldseek.hit_context.note }}

{%- endif %}
{%- if tool_data.Foldseek.go_terms %}
{%- for go_term in tool_data.Foldseek.go_terms %}
  - GO:{{go_term.go_id}} (E-value: {{go_term.evalue }})
    Definition: {{go_term.definition}}
{%- endfor %}
{%- endif %}
{%- endif %}
{%- endif %}

{%- if tool_data.TMHMM.prediction %}

### 3. Membrane Topology Prediction (TMHMM)
{{tool_data.TMHMM.prediction}}
{%- endif %}

## Task
Synthesize the provided input data (InterProScan domains, GO terms, TMHMM, Sequence features) into a comprehensive biological summary for this protein. Address:

1. **What are the likely functions of this protein?** (molecular activities, biological roles)
2. **Is this protein an enzyme?** If yes, what type of reaction does it catalyze?
3. **Where does this protein likely localize?** (membrane, cytoplasm, nucleus, etc.)
4. **What structural/functional domains does it contain and what do they suggest?**

Provide your analysis with supporting evidence from the input data.
"""

# 单轮 Prompt 模板（同时生成功能描述和结构化预测）
SINGLE_ROUND_PROMPT_TEMPLATE = SINGLE_ROUND_PROMPT + '\n' + """
## Input Information

{%- if tool_data.InterProScan.pfam_domains or tool_data.InterProScan.interpro_entries or tool_data.InterProScan.structure_classification or tool_data.InterProScan.family_classification or tool_data.InterProScan.conserved_domains %}

### 1. Protein Domain & Family Analysis (from InterProScan)

{%- if tool_data.InterProScan.interpro_entries %}
**InterPro Integrated Signatures:**
{%- for entry in tool_data.InterProScan.interpro_entries %}
  - {{entry.id}}: {{entry.description}}
{%- endfor %}
{%- endif %}

{%- if tool_data.InterProScan.pfam_domains %}
**Pfam Protein Domains:**
{%- for domain in tool_data.InterProScan.pfam_domains %}
  - {{domain.pfam_id}}: {{domain.description}}
{%- endfor %}
{%- endif %}

{%- if tool_data.InterProScan.structure_classification %}
**Structural Classification:**
{%- for entry in tool_data.InterProScan.structure_classification %}
  - [{{entry.database}}] {{entry.id}}: {{entry.description}}
{%- endfor %}
{%- endif %}

{%- if tool_data.InterProScan.family_classification %}
**Protein Family Classification:**
{%- for entry in tool_data.InterProScan.family_classification %}
  - [{{entry.database}}] {{entry.id}}: {{entry.description}}
{%- endfor %}
{%- endif %}

{%- if tool_data.InterProScan.conserved_domains %}
**Conserved Domains:**
{%- for entry in tool_data.InterProScan.conserved_domains %}
  - [{{entry.database}}] {{entry.id}}: {{entry.description}}
{%- endfor %}
{%- endif %}
{%- endif %}

{%- if tool_data.InterProScan.go_terms or tool_data.BLAST.go_terms or tool_data.Foldseek.go_terms or tool_data.BLAST.hit_context or tool_data.Foldseek.hit_context %}

### 2. Gene Ontology (GO) Annotations

{%- if tool_data.InterProScan.go_terms %}
**From Domain Analysis (InterProScan):**
{%- for go_term in tool_data.InterProScan.go_terms %}
  - GO:{{go_term.go_id}}{% if go_term.go_term %} [{{go_term.go_term}}]{% endif %} (Evidence: {{go_term.evidence_type}})
    Definition: {{go_term.definition}}
{%- endfor %}
{%- endif %}

{%- if tool_data.BLAST.hit_context or tool_data.BLAST.go_terms %}
**From Sequence Homology (BLAST):**
{%- if tool_data.BLAST.hit_context %}
**Homology hit (sequence BLAST; GOs below are inferred from this Swiss-Prot hit):**
  - Hit UniProt ID: {{ tool_data.BLAST.hit_context.hit_uniprot_id }}
  - Sequence identity (%): {{ tool_data.BLAST.hit_context.identity_pct }}
  - Query coverage (%): {{ tool_data.BLAST.hit_context.query_coverage_pct }}
  - Subject coverage (%): {% if tool_data.BLAST.hit_context.subject_coverage_pct is not none %}{{ tool_data.BLAST.hit_context.subject_coverage_pct }}{% else %}N/A{% endif %}
  - E-value: {{ tool_data.BLAST.hit_context.evalue }}
  - Bit score: {{ tool_data.BLAST.hit_context.bit_score }}
  - Aligned length: {% if tool_data.BLAST.hit_context.align_length is not none %}{{ tool_data.BLAST.hit_context.align_length }}{% else %}N/A{% endif %}
  - Note: {{ tool_data.BLAST.hit_context.note }}

{%- endif %}
{%- if tool_data.BLAST.go_terms %}
{%- for go_term in tool_data.BLAST.go_terms %}
  - GO:{{go_term.go_id}} (E-value: {{go_term.evalue}})
    Definition: {{go_term.definition}}
{%- endfor %}
{%- endif %}
{%- endif %}

{%- if tool_data.Foldseek.hit_context or tool_data.Foldseek.go_terms %}
**From Structure Homology (Foldseek):**
{%- if tool_data.Foldseek.hit_context %}
**Structural homology hit (Foldseek; GOs below are inferred from this reference; independent of BLAST):**
  - Hit UniProt ID: {{ tool_data.Foldseek.hit_context.hit_uniprot_id }}
  - Foldseek fident (%): {{ tool_data.Foldseek.hit_context.fident_pct }} (structure similarity, not sequence identity)
  - E-value: {{ tool_data.Foldseek.hit_context.evalue }}
  - Bit score: {{ tool_data.Foldseek.hit_context.bit_score }}
  - Aligned length (alnlen, from Foldseek): {% if tool_data.Foldseek.hit_context.align_length is not none %}{{ tool_data.Foldseek.hit_context.align_length }}{% else %}N/A{% endif %}
  - Coverage% (Foldseek output field): {% if tool_data.Foldseek.hit_context.coverage_pct is not none %}{{ tool_data.Foldseek.hit_context.coverage_pct }}{% else %}N/A{% endif %}
  - Note: {{ tool_data.Foldseek.hit_context.note }}

{%- endif %}
{%- if tool_data.Foldseek.go_terms %}
{%- for go_term in tool_data.Foldseek.go_terms %}
  - GO:{{go_term.go_id}} (E-value: {{go_term.evalue }})
    Definition: {{go_term.definition}}
{%- endfor %}
{%- endif %}
{%- endif %}
{%- endif %}

{%- if tool_data.TMHMM.prediction %}

### 3. Membrane Topology Prediction (TMHMM)
{{tool_data.TMHMM.prediction}}
{%- endif %}

## Task
Based on the above information, provide:
1. A comprehensive functional summary paragraph (150-300 words)
2. Structured predictions in the exact format specified above
"""


class PromptGenerator:
    """Prompt 生成器（优化版本，支持批量处理和并行生成）"""
    
    def __init__(self, pfam_descriptions_path: Optional[str] = None,
                 go_info_path: Optional[str] = None,
                 debug_mode: bool = False,
                 debug_dir: Optional[str] = None,
                 n_process_prompt: int = 64):
        """
        初始化 Prompt 生成器
        
        Args:
            pfam_descriptions_path: Pfam 描述文件路径
            go_info_path: GO 信息文件路径
            debug_mode: 是否启用调试模式
            debug_dir: 调试输出目录
            n_process_prompt: prompt 生成的并行线程数
        """
        self.pfam_descriptions_path = pfam_descriptions_path
        self.go_info_path = go_info_path
        self.debug_mode = debug_mode
        self.debug_dir = debug_dir
        self.n_process_prompt = n_process_prompt
        self.template = Template(PROMPT_TEMPLATE)
        self.single_round_template = Template(SINGLE_ROUND_PROMPT_TEMPLATE)  # 单轮 prompt 模板
        
        # 缓存 Pfam 描述
        self._pfam_descriptions = None
        
        # GO 定义缓存（批量预加载后填充）
        self._go_definitions_cache: Dict[str, str] = {}
        self._go_cache_initialized = False
    
    def _load_pfam_descriptions(self) -> Dict:
        """加载 Pfam 描述"""
        if self._pfam_descriptions is not None:
            return self._pfam_descriptions
        
        if self.pfam_descriptions_path and os.path.exists(self.pfam_descriptions_path):
            with open(self.pfam_descriptions_path, 'r') as f:
                self._pfam_descriptions = json.load(f)
        else:
            self._pfam_descriptions = {}
        
        return self._pfam_descriptions
    
    def _get_go_definition(self, go_id: str) -> Optional[str]:
        """获取 GO 定义（优先从缓存获取）"""
        # 标准化 GO ID
        clean_go_id = go_id.split(":")[-1] if ":" in go_id else go_id
        
        # 优先从缓存获取
        if clean_go_id in self._go_definitions_cache:
            return self._go_definitions_cache[clean_go_id]
        
        # 缓存未命中，实时查找（已优化为 O(1)）
        if not self.go_info_path or not os.path.exists(self.go_info_path):
            return None
        
        from utils.protein_go_analysis import get_go_definition
        definition = get_go_definition(clean_go_id, self.go_info_path)
        if definition:
            self._go_definitions_cache[clean_go_id] = definition
        return definition
    
    def preload_go_definitions(self, protein_go_dict: Dict) -> None:
        """
        批量预加载所有需要的 GO 定义
        
        Args:
            protein_go_dict: GO 信息字典
        """
        if self._go_cache_initialized:
            return
        
        if not self.go_info_path or not os.path.exists(self.go_info_path):
            self._go_cache_initialized = True
            return
        
        # 收集所有唯一的 GO IDs
        all_go_ids: Set[str] = set()
        for protein_id, go_data in protein_go_dict.items():
            if isinstance(go_data, dict):
                go_ids = go_data.get("go_ids", [])
            else:
                go_ids = go_data if go_data else []
            
            for go_id in go_ids:
                clean_go_id = go_id.split(":")[-1] if ":" in go_id else go_id
                all_go_ids.add(clean_go_id)
        
        print(f"   📚 预加载 GO 定义: {len(all_go_ids)} 个唯一 GO IDs")
        
        # 批量获取 GO 定义（利用优化后的批量查找函数）
        self._go_definitions_cache = get_go_definitions_batch(list(all_go_ids), self.go_info_path)
        self._go_cache_initialized = True
        
        print(f"   ✓ GO 定义缓存已加载: {len(self._go_definitions_cache)} 个定义")
    
    def generate(self, protein_id: str, interproscan_info: Dict,
                protein_go_dict: Dict, tmhmm_results: Dict,
                go_definitions_cache: Optional[Dict] = None,
                blast_info: Optional[Dict] = None,
                foldseek_info: Optional[Dict] = None) -> str:
        """
        生成第一轮的 LLM prompt
        
        Args:
            protein_id: 蛋白质 ID
            interproscan_info: InterProScan 信息（包含从 UniProt JSON 提取的所有数据库信息）
            protein_go_dict: GO 信息字典
            tmhmm_results: TMHMM 结果
            go_definitions_cache: 可选的 GO 定义缓存（用于并行调用）
            blast_info: 可选，BLAST 原始结果（用于同源 hit 摘要）
            foldseek_info: 可选，Foldseek 原始结果（用于结构 hit 摘要）
            
        Returns:
            生成的 prompt 字符串
        """
        go_cache = go_definitions_cache if go_definitions_cache else self._go_definitions_cache
        tool_data = self._build_tool_data(
            protein_id,
            interproscan_info,
            protein_go_dict,
            tmhmm_results,
            go_cache,
            blast_info=blast_info,
            foldseek_info=foldseek_info,
        )
        return self.template.render(protein_id=protein_id, tool_data=tool_data)
    
    def _build_tool_data(self, protein_id: str, interproscan_info: Dict,
                         protein_go_dict: Dict, tmhmm_results: Dict,
                         go_definitions_cache: Optional[Dict] = None,
                         blast_info: Optional[Dict] = None,
                         foldseek_info: Optional[Dict] = None) -> Dict:
        """
        构建工具数据结构（用于 LLM prompt 和结果保存）
        
        Args:
            protein_id: 蛋白质 ID
            interproscan_info: InterProScan 信息
            protein_go_dict: GO 信息字典
            tmhmm_results: TMHMM 结果
            go_definitions_cache: 可选的 GO 定义缓存
            blast_info: 可选，含 blast_results / sequence，用于同源 hit 摘要
            foldseek_info: 可选，含 foldseek_results / sequence，用于结构 hit 摘要
            
        Returns:
            工具数据字典，包含所有收集到的分析结果
        """
        go_cache = go_definitions_cache if go_definitions_cache else self._go_definitions_cache
        
        # 获取 GO 数据
        go_data_raw = protein_go_dict.get(protein_id, {})
        go_ids = go_data_raw.get("go_ids", []) if isinstance(go_data_raw, dict) else go_data_raw
        go_sources = go_data_raw.get("go_sources", {}) if isinstance(go_data_raw, dict) else {}
        
        # 构建工具数据结构
        tool_data = {
            "InterProScan": {
                "interpro_entries": [],
                "pfam_domains": [],
                "structure_classification": [],
                "family_classification": [],
                "conserved_domains": [],
                "go_terms": []
            },
            "BLAST": {"go_terms": [], "hit_context": None},
            "Foldseek": {"go_terms": [], "hit_context": None},
            "TMHMM": {"prediction": ""}
        }
        
        # 从缓存获取 GO 定义
        all_go_definitions = {}
        for go_id in go_ids:
            clean_go_id = go_id.split(":")[-1] if ":" in go_id else go_id
            if clean_go_id in go_cache:
                all_go_definitions[clean_go_id] = go_cache[clean_go_id]
            elif not go_cache:
                definition = self._get_go_definition(clean_go_id)
                if definition:
                    all_go_definitions[clean_go_id] = definition
        
        # 按来源组织 GO terms
        go_entries_by_source = {
            "InterProScan": [],
            "BLAST": [],
            "Foldseek": []
        }
        
        for go_id in go_ids:
            clean_go_id = go_id.split(":")[-1] if ":" in go_id else go_id
            source_info = go_sources.get(clean_go_id, {})
            source = source_info.get("source", "Unknown")
            evalue = source_info.get("evalue", None)
            evidence_type = source_info.get("evidence_type", "Unknown")
            reliability = source_info.get("reliability", 5)
            go_term = source_info.get("go_term", "")
            
            go_entry = {
                "go_id": clean_go_id,
                "evalue": evalue if evalue else "N/A",
                "definition": all_go_definitions.get(clean_go_id, "not found definition"),
                "evidence_type": evidence_type,
                "reliability": reliability,
                "go_term": go_term
            }
            
            if source == "UniProt" or source == "InterProScan":
                go_entries_by_source["InterProScan"].append(go_entry)
            elif source in go_entries_by_source:
                go_entries_by_source[source].append(go_entry)
            else:
                go_entries_by_source["InterProScan"].append(go_entry)
        
        # 按可靠性排序
        for source in go_entries_by_source:
            go_entries_by_source[source].sort(key=lambda x: (x['reliability'], x['go_id']))
            tool_data[source]["go_terms"] = go_entries_by_source[source]
        
        # 获取域和家族信息
        pfam_descriptions = self._load_pfam_descriptions()
        if protein_id in interproscan_info:
            try:
                interproscan_results = interproscan_info[protein_id].get('interproscan_results', {})
                
                # 提取 InterPro 综合条目
                interpro_entries = interproscan_results.get('interpro_id', [])
                for entry in interpro_entries:
                    for ipr_id, entry_name in entry.items():
                        tool_data["InterProScan"]["interpro_entries"].append({
                            "id": ipr_id,
                            "description": entry_name or ipr_id
                        })
                
                # 提取 Pfam 蛋白质域
                pfam_entries = interproscan_results.get('pfam_id', [])
                for entry in pfam_entries:
                    for pfam_id, entry_name in entry.items():
                        description = entry_name or ""
                        if pfam_id and pfam_descriptions and pfam_id in pfam_descriptions:
                            description = pfam_descriptions[pfam_id].get('description', entry_name or pfam_id)
                        elif not description:
                            description = pfam_id
                        tool_data["InterProScan"]["pfam_domains"].append({
                            "pfam_id": pfam_id,
                            "description": description
                        })
                
                # 提取结构分类
                structure_databases = {
                    'gene3d_id': 'Gene3D/CATH',
                    'supfam_id': 'SUPERFAMILY/SCOP'
                }
                for result_key, display_name in structure_databases.items():
                    entries = interproscan_results.get(result_key, [])
                    for entry in entries:
                        for db_id, entry_name in entry.items():
                            tool_data["InterProScan"]["structure_classification"].append({
                                "database": display_name,
                                "id": db_id,
                                "description": entry_name or db_id
                            })
                
                # 提取家族分类
                family_databases = {
                    'panther_id': 'PANTHER',
                    'ncbifam_id': 'NCBIfam',
                    'funfam_id': 'FunFam'
                }
                for result_key, display_name in family_databases.items():
                    entries = interproscan_results.get(result_key, [])
                    for entry in entries:
                        for db_id, entry_name in entry.items():
                            tool_data["InterProScan"]["family_classification"].append({
                                "database": display_name,
                                "id": db_id,
                                "description": entry_name or db_id
                            })
                
                # 提取保守结构域
                cdd_entries = interproscan_results.get('cdd_id', [])
                for entry in cdd_entries:
                    for cdd_id, entry_name in entry.items():
                        tool_data["InterProScan"]["conserved_domains"].append({
                            "database": "CDD",
                            "id": cdd_id,
                            "description": entry_name or cdd_id
                        })
                
            except Exception as e:
                print(f"获取 domain/family 信息时出错 ({protein_id}): {str(e)}")
        
        # 添加 TMHMM 信息
        if protein_id in tmhmm_results:
            tool_data["TMHMM"]["prediction"] = tmhmm_results[protein_id]

        attach_homology_hit_context(
            tool_data, protein_id, blast_info=blast_info, foldseek_info=foldseek_info
        )
        
        return tool_data
    
    def generate_single_round(self, protein_id: str, interproscan_info: Dict,
                             protein_go_dict: Dict, tmhmm_results: Dict,
                             go_definitions_cache: Optional[Dict] = None,
                             return_tool_data: bool = False,
                             blast_info: Optional[Dict] = None,
                             foldseek_info: Optional[Dict] = None):
        """
        生成单轮合并的 LLM prompt（同时生成功能描述和结构化预测）
        
        Args:
            protein_id: 蛋白质 ID
            interproscan_info: InterProScan 信息
            protein_go_dict: GO 信息字典
            tmhmm_results: TMHMM 结果
            go_definitions_cache: 可选的 GO 定义缓存
            return_tool_data: 是否同时返回工具数据（用于保存到 toolResult 字段）
            blast_info: 可选，BLAST 原始结果
            foldseek_info: 可选，Foldseek 原始结果
            
        Returns:
            如果 return_tool_data=False: 返回 prompt 字符串
            如果 return_tool_data=True: 返回 (prompt, tool_data) 元组
        """
        # 构建工具数据
        tool_data = self._build_tool_data(
            protein_id, interproscan_info, protein_go_dict,
            tmhmm_results, go_definitions_cache,
            blast_info=blast_info,
            foldseek_info=foldseek_info,
        )
        
        # 使用单轮模板渲染
        prompt = self.single_round_template.render(protein_id=protein_id, tool_data=tool_data)
        
        if return_tool_data:
            return prompt, tool_data
        return prompt
    
    def generate_batch_parallel_single_round(self, protein_ids: List[str], interproscan_info: Dict,
                                            protein_go_dict: Dict, tmhmm_results: Dict,
                                            shutdown_check: Optional[Callable] = None,
                                            return_tool_data: bool = False,
                                            batch_sequences: Dict = None,
                                            blast_info: Dict = None,
                                            foldseek_info: Dict = None):
        """
        并行批量生成单轮 prompts（用于加速批量处理）
        
        Args:
            protein_ids: 蛋白质 ID 列表
            interproscan_info: InterProScan 信息
            protein_go_dict: GO 信息字典
            tmhmm_results: TMHMM 结果
            shutdown_check: 检查是否请求中断的函数
            return_tool_data: 是否同时返回工具数据
            batch_sequences: 批次序列字典（可选，用于兼容性）
            blast_info: BLAST 信息（可选，用于兼容性）
            foldseek_info: Foldseek 信息（可选，用于兼容性）
            
        Returns:
            如果 return_tool_data=False: {protein_id: prompt} 字典
            如果 return_tool_data=True: ({protein_id: prompt}, {protein_id: tool_data}) 元组
        """
        # 预加载 GO 定义
        self.preload_go_definitions(protein_go_dict)
        
        # 预加载 Pfam 描述
        self._load_pfam_descriptions()
        
        total = len(protein_ids)
        prompts_dict: Dict[str, str] = {}
        tool_data_dict: Dict[str, Dict] = {}
        prompts_lock = Lock()
        
        # 获取缓存引用
        go_cache = self._go_definitions_cache
        
        def generate_single(protein_id: str) -> tuple:
            """生成单个 protein 的单轮 prompt"""
            if shutdown_check and shutdown_check():
                return (protein_id, None, None)
            
            try:
                result = self.generate_single_round(
                    protein_id, interproscan_info, protein_go_dict,
                    tmhmm_results, go_definitions_cache=go_cache,
                    return_tool_data=return_tool_data,
                    blast_info=blast_info,
                    foldseek_info=foldseek_info,
                )
                if return_tool_data:
                    prompt, tool_data = result
                    return (protein_id, prompt, tool_data)
                else:
                    return (protein_id, result, None)
            except Exception as e:
                print(f"生成单轮 prompt 时出错 ({protein_id}): {str(e)}")
                return (protein_id, None, None)
        
        # 使用线程池并行生成
        n_workers = min(self.n_process_prompt, total)
        print(f"   🚀 并行生成单轮 prompts: {total} 个蛋白质, {n_workers} 个线程")
        
        start_time = time.time()
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=n_workers) as executor:
            futures = {executor.submit(generate_single, pid): pid for pid in protein_ids}
            
            completed = 0
            for future in concurrent.futures.as_completed(futures):
                if shutdown_check and shutdown_check():
                    break
                
                protein_id, prompt, tool_data = future.result()
                if prompt:
                    with prompts_lock:
                        prompts_dict[protein_id] = prompt
                        if return_tool_data and tool_data:
                            tool_data_dict[protein_id] = tool_data
                
                completed += 1
                if completed % max(1, total // 10) == 0:
                    elapsed = time.time() - start_time
                    speed = completed / elapsed if elapsed > 0 else 0
                    print(f"      进度: {completed}/{total} ({100*completed/total:.1f}%), 速度: {speed:.1f}/s")
        
        elapsed = time.time() - start_time
        print(f"   ✓ 单轮 Prompt 生成完成: {len(prompts_dict)}/{total} 个, 耗时 {format_duration(elapsed)}")
        
        if return_tool_data:
            return prompts_dict, tool_data_dict
        return prompts_dict
    
    def generate_batch_parallel(self, protein_ids: List[str], interproscan_info: Dict,
                                protein_go_dict: Dict, tmhmm_results: Dict,
                                shutdown_check: Optional[Callable] = None,
                                blast_info: Optional[Dict] = None,
                                foldseek_info: Optional[Dict] = None) -> Dict[str, str]:
        """
        并行批量生成 prompts
        
        Args:
            protein_ids: 蛋白质 ID 列表
            interproscan_info: InterProScan 信息
            protein_go_dict: GO 信息字典
            tmhmm_results: TMHMM 结果
            shutdown_check: 检查是否请求中断的函数
            
        Returns:
            {protein_id: prompt} 字典
        """
        # 预加载 GO 定义
        self.preload_go_definitions(protein_go_dict)
        
        # 预加载 Pfam 描述
        self._load_pfam_descriptions()
        
        total = len(protein_ids)
        prompts_dict: Dict[str, str] = {}
        prompts_lock = Lock()
        
        # 获取缓存引用（线程安全，只读）
        go_cache = self._go_definitions_cache
        pfam_descriptions = self._pfam_descriptions
        
        def generate_single(protein_id: str) -> tuple:
            """生成单个 protein 的 prompt"""
            if shutdown_check and shutdown_check():
                return (protein_id, None)
            
            try:
                prompt = self.generate(
                    protein_id, interproscan_info, protein_go_dict,
                    tmhmm_results, go_definitions_cache=go_cache,
                    blast_info=blast_info,
                    foldseek_info=foldseek_info,
                )
                return (protein_id, prompt)
            except Exception as e:
                print(f"生成 prompt 时出错 ({protein_id}): {str(e)}")
                return (protein_id, None)
        
        # 使用线程池并行生成
        n_workers = min(self.n_process_prompt, total)
        print(f"   🚀 并行生成 prompts: {total} 个蛋白质, {n_workers} 个线程")
        
        start_time = time.time()
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=n_workers) as executor:
            futures = {executor.submit(generate_single, pid): pid for pid in protein_ids}
            
            completed = 0
            for future in concurrent.futures.as_completed(futures):
                if shutdown_check and shutdown_check():
                    break
                
                protein_id, prompt = future.result()
                if prompt:
                    with prompts_lock:
                        prompts_dict[protein_id] = prompt
                
                completed += 1
                # 每处理 10% 打印一次进度
                if completed % max(1, total // 10) == 0:
                    elapsed = time.time() - start_time
                    speed = completed / elapsed if elapsed > 0 else 0
                    print(f"      进度: {completed}/{total} ({100*completed/total:.1f}%), 速度: {speed:.1f}/s")
        
        elapsed = time.time() - start_time
        print(f"   ✓ Prompt 生成完成: {len(prompts_dict)}/{total} 个, 耗时 {format_duration(elapsed)}")
        
        return prompts_dict
    
    def generate_structured_messages(self, protein_id: str, original_prompt: str,
                                    llm_answer: str) -> List[Dict]:
        """
        生成结构化预测的多轮对话 messages
        
        Args:
            protein_id: 蛋白质 ID
            original_prompt: 原始 prompt
            llm_answer: LLM 第一轮答案
            
        Returns:
            messages 列表
        """
        messages = [
            {"role": "system", "content": "You are a senior systems biologist."},
            {"role": "user", "content": original_prompt},
            {"role": "assistant", "content": llm_answer},
            {"role": "user", "content": STRUCTURED_PREDICTION_PROMPT_WITH_EVIDENCE}
        ]
        return messages


class LLMCaller:
    """LLM API 调用器"""
    
    def __init__(self, use_internal_api: bool = False,
                 internal_api_url: Optional[str] = None,
                 internal_api_key: Optional[str] = None,
                 internal_model_name: Optional[str] = None,
                 external_api_url: Optional[str] = None,
                 external_api_key: Optional[str] = None,
                 external_model_name: Optional[str] = None,
                 concurrency: int = 50,
                 debug_mode: bool = False,
                 debug_dir: Optional[str] = None):
        """
        初始化 LLM 调用器
        
        Args:
            use_internal_api: 是否使用内网 API
            internal_api_url: 内网 API URL
            internal_api_key: 内网 API 密钥
            internal_model_name: 内网模型名称
            external_api_url: 外部 API URL（当不使用内网 API 时使用）
            external_api_key: 外部 API 密钥（当不使用内网 API 时使用）
            external_model_name: 外部模型名称（当不使用内网 API 时使用）
            concurrency: 并发数
            debug_mode: 是否启用调试模式
            debug_dir: 调试输出目录
        """
        self.use_internal_api = use_internal_api
        self.internal_api_url = internal_api_url
        self.internal_api_key = internal_api_key
        self.internal_model_name = internal_model_name
        self.external_api_url = external_api_url
        self.external_api_key = external_api_key
        self.external_model_name = external_model_name
        self.concurrency = concurrency
        self.debug_mode = debug_mode
        self.debug_dir = debug_dir
    
    def call_single(self, prompt: str) -> Optional[str]:
        """调用单个 prompt"""
        if self.use_internal_api:
            return call_chatgpt_internal(
                prompt,
                model_url=self.internal_api_url,
                api_key=self.internal_api_key,
                model_name=self.internal_model_name
            )
        else:
            return call_chatgpt(
                prompt,
                api_url=self.external_api_url,
                api_key=self.external_api_key,
                model_name=self.external_model_name
            )
    
    def call_with_messages(self, messages: List[Dict]) -> Optional[str]:
        """使用 messages 格式调用"""
        if self.use_internal_api:
            return call_chatgpt_with_messages_internal(
                messages,
                model_url=self.internal_api_url,
                api_key=self.internal_api_key,
                model_name=self.internal_model_name
            )
        else:
            return call_chatgpt_with_messages(
                messages,
                api_url=self.external_api_url,
                api_key=self.external_api_key,
                model_name=self.external_model_name
            )
    
    def batch_call(self, prompts_dict: Dict[str, str],
                   on_success: Optional[Callable] = None,
                   on_failure: Optional[Callable] = None,
                   checkpoint_manager=None,
                   shutdown_check: Optional[Callable] = None) -> Dict[str, Dict]:
        """
        批量调用 LLM
        
        Args:
            prompts_dict: {protein_id: prompt} 字典
            on_success: 成功回调
            on_failure: 失败回调
            checkpoint_manager: 检查点管理器
            shutdown_check: 检查是否请求中断的函数
            
        Returns:
            {protein_id: {'prompt': ..., 'answer': ..., 'success': ...}}
        """
        protein_ids = list(prompts_dict.keys())
        total = len(protein_ids)
        
        # 空检查：如果没有任务，直接返回空字典
        if total == 0:
            print(f"🤖 批量调用 LLM API...")
            print(f"   ⚠️  没有需要处理的任务，跳过 LLM 调用")
            return {}
        
        current_concurrency = max(1, self.concurrency)  # 确保至少为 1
        
        print(f"🤖 批量调用 LLM API...")
        print(f"   总数: {total} | 并发数: {current_concurrency}")
        print(f"   线程池大小: {max(1, min(total, current_concurrency * 3))}")
        
        results = {}
        results_lock = Lock()
        failed_ids = []
        failed_ids_lock = Lock()
        
        # 并发监控统计
        active_requests = [0]  # 使用列表以便在闭包中修改
        active_lock = Lock()
        max_concurrent = [0]
        request_times = []
        times_lock = Lock()
        
        def call_single_task(protein_id):
            if shutdown_check and shutdown_check():
                return {
                    'protein_id': protein_id,
                    'prompt': prompts_dict.get(protein_id, ''),
                    'answer': "Interrupted",
                    'success': False,
                    'time': 0
                }
            
            prompt = prompts_dict.get(protein_id, '')
            if not prompt:
                return {
                    'protein_id': protein_id,
                    'prompt': '',
                    'answer': "No prompt",
                    'success': False,
                    'time': 0
                }
            
            if checkpoint_manager:
                checkpoint_manager.mark_task_started(protein_id)
            
            # 记录活跃请求数
            with active_lock:
                active_requests[0] += 1
                if active_requests[0] > max_concurrent[0]:
                    max_concurrent[0] = active_requests[0]
            
            start_time = time.time()
            
            try:
                answer = self.call_single(prompt)
                elapsed = time.time() - start_time
                success = answer is not None and answer != ""
                
                # 记录请求时间
                with times_lock:
                    request_times.append(elapsed)
                
                result = {
                    'protein_id': protein_id,
                    'prompt': prompt,
                    'answer': answer if success else "LLM generation failed",
                    'success': success,
                    'time': elapsed
                }
                
                if checkpoint_manager:
                    if success:
                        checkpoint_manager.mark_task_completed(protein_id)
                    else:
                        checkpoint_manager.mark_task_failed(protein_id, "Empty response")
                
                # 保存调试输出
                if self.debug_mode and self.debug_dir:
                    answer_file = os.path.join(self.debug_dir, "step4_answers", f"{protein_id}.txt")
                    os.makedirs(os.path.dirname(answer_file), exist_ok=True)
                    with open(answer_file, 'w', encoding='utf-8') as f:
                        f.write(answer if success else "LLM generation failed")
                
                return result
                
            except Exception as e:
                elapsed = time.time() - start_time
                with times_lock:
                    request_times.append(elapsed)
                    
                error_msg = str(e)[:200]
                if checkpoint_manager:
                    checkpoint_manager.mark_task_failed(protein_id, error_msg)
                return {
                    'protein_id': protein_id,
                    'prompt': prompt,
                    'answer': "LLM generation failed",
                    'success': False,
                    'time': elapsed,
                    'error': error_msg
                }
            finally:
                with active_lock:
                    active_requests[0] -= 1
        
        # 使用进度监控器
        progress = ProgressMonitor(
            total=total,
            desc="   LLM 调用",
            show_speed=True,
            show_eta=True,
            show_stats=True
        )
        
        # 使用信号量控制并发
        concurrency_semaphore = Semaphore(current_concurrency)
        
        def call_with_semaphore(protein_id):
            with concurrency_semaphore:
                return call_single_task(protein_id)
        
        executor_workers = max(1, min(total, current_concurrency * 3))
        with concurrent.futures.ThreadPoolExecutor(max_workers=executor_workers) as executor:
            futures = {executor.submit(call_with_semaphore, pid): pid for pid in protein_ids}
            
            for future in concurrent.futures.as_completed(futures):
                if shutdown_check and shutdown_check():
                    break
                
                result = future.result()
                protein_id = result['protein_id']
                
                with results_lock:
                    results[protein_id] = result
                
                if not result['success']:
                    with failed_ids_lock:
                        failed_ids.append(protein_id)
                    if on_failure:
                        on_failure(protein_id, result.get('error', 'Unknown'))
                else:
                    if on_success:
                        on_success(protein_id, result)
                
                progress.update(success=result['success'], task_time=result.get('time'))
        
        progress.finish()
        
        # 打印统计
        summary = progress.get_summary()
        print(f"\n   📊 统计: 成功 {summary['completed']}/{total}")
        if summary['failed'] > 0:
            print(f"   ⚠️  失败: {summary['failed']} 个")
        
        # 打印并发诊断信息
        print(f"\n   🔍 并发诊断:")
        print(f"      设置并发数: {current_concurrency}")
        print(f"      实际最大并发: {max_concurrent[0]}")
        if request_times:
            avg_time = sum(request_times) / len(request_times)
            min_time = min(request_times)
            max_time = max(request_times)
            print(f"      API 响应时间: 平均 {avg_time:.1f}s | 最短 {min_time:.1f}s | 最长 {max_time:.1f}s")
            theoretical_throughput = current_concurrency / avg_time if avg_time > 0 else 0
            print(f"      理论吞吐量: {theoretical_throughput:.1f} 请求/秒")
        
        return results
    
    def batch_call_with_messages(self, messages_dict: Dict[str, List[Dict]],
                                 checkpoint_manager=None,
                                 shutdown_check: Optional[Callable] = None) -> Dict[str, Dict]:
        """
        批量调用 LLM（使用 messages 格式）
        
        Args:
            messages_dict: {protein_id: messages} 字典
            checkpoint_manager: 检查点管理器
            shutdown_check: 检查是否请求中断的函数
            
        Returns:
            {protein_id: {'answer': ..., 'success': ...}}
        """
        protein_ids = list(messages_dict.keys())
        total = len(protein_ids)
        
        if total == 0:
            print(f"🤖 批量调用 LLM API (messages 格式)...")
            print(f"   ⚠️  没有需要处理的任务，跳过 LLM 调用")
            return {}
        
        current_concurrency = max(1, self.concurrency)
        
        print(f"🤖 批量调用 LLM API (messages 格式)...")
        print(f"   总数: {total} | 并发数: {current_concurrency}")
        
        results = {}
        results_lock = Lock()
        failed_ids = []
        failed_ids_lock = Lock()
        
        # 并发监控统计
        active_requests = [0]
        active_lock = Lock()
        max_concurrent = [0]
        request_times = []
        times_lock = Lock()
        
        def call_single_task(protein_id):
            if shutdown_check and shutdown_check():
                return {
                    'protein_id': protein_id,
                    'answer': "Interrupted",
                    'success': False,
                    'time': 0
                }
            
            messages = messages_dict.get(protein_id)
            if not messages:
                return {
                    'protein_id': protein_id,
                    'answer': "No messages",
                    'success': False,
                    'time': 0
                }
            
            if checkpoint_manager:
                checkpoint_manager.mark_task_started(protein_id)
            
            with active_lock:
                active_requests[0] += 1
                if active_requests[0] > max_concurrent[0]:
                    max_concurrent[0] = active_requests[0]
            
            start_time = time.time()
            
            try:
                answer = self.call_with_messages(messages)
                elapsed = time.time() - start_time
                success = answer is not None and answer != ""
                
                with times_lock:
                    request_times.append(elapsed)
                
                result = {
                    'protein_id': protein_id,
                    'answer': answer if success else "LLM generation failed",
                    'success': success,
                    'time': elapsed
                }
                
                if checkpoint_manager:
                    if success:
                        checkpoint_manager.mark_task_completed(protein_id)
                    else:
                        checkpoint_manager.mark_task_failed(protein_id, "Empty response")
                
                return result
                
            except Exception as e:
                elapsed = time.time() - start_time
                with times_lock:
                    request_times.append(elapsed)
                    
                error_msg = str(e)[:200]
                if checkpoint_manager:
                    checkpoint_manager.mark_task_failed(protein_id, error_msg)
                return {
                    'protein_id': protein_id,
                    'answer': "LLM generation failed",
                    'success': False,
                    'time': elapsed,
                    'error': error_msg
                }
            finally:
                with active_lock:
                    active_requests[0] -= 1
        
        # 使用进度监控器
        progress = ProgressMonitor(
            total=total,
            desc="   LLM 调用",
            show_speed=True,
            show_eta=True,
            show_stats=True
        )
        
        # 使用信号量控制并发
        concurrency_semaphore = Semaphore(current_concurrency)
        
        def call_with_semaphore(protein_id):
            with concurrency_semaphore:
                return call_single_task(protein_id)
        
        executor_workers = max(1, min(total, current_concurrency * 3))
        with concurrent.futures.ThreadPoolExecutor(max_workers=executor_workers) as executor:
            futures = {executor.submit(call_with_semaphore, pid): pid for pid in protein_ids}
            
            for future in concurrent.futures.as_completed(futures):
                if shutdown_check and shutdown_check():
                    break
                
                result = future.result()
                protein_id = result['protein_id']
                
                with results_lock:
                    results[protein_id] = result
                
                if not result['success']:
                    with failed_ids_lock:
                        failed_ids.append(protein_id)
                
                progress.update(success=result['success'], task_time=result.get('time'))
        
        progress.finish()
        
        # 打印统计
        summary = progress.get_summary()
        print(f"\n   📊 统计: 成功 {summary['completed']}/{total}")
        
        if request_times:
            avg_time = sum(request_times) / len(request_times)
            min_time = min(request_times)
            max_time = max(request_times)
            print(f"\n   并发诊断:")
            print(f"     设置并发数: {current_concurrency}")
            print(f"     实际最大并发: {max_concurrent[0]}")
            print(f"     API 响应时间: 平均 {avg_time:.1f}s | 最短 {min_time:.1f}s | 最长 {max_time:.1f}s")
            if avg_time > 0:
                print(f"     理论吞吐量: {1.0/avg_time:.1f} 请求/秒")
        
        if failed_ids:
            print(f"   ⚠️  失败: {len(failed_ids)} 个")
        
        return results


def get_default_structured_prediction() -> Dict:
    """
    获取默认的结构化预测（无法预测时 confidence 为 0）
    
    新格式字段:
    - function: 蛋白质功能描述（替代 primaryFunction）
    - enzymeInfo: 酶相关信息 {"isEnzyme", "ecNumber", "description"}
    - proteinStructure: 结构信息 {"domains", "foldType", "isMembrane", "tmHelices"}
    """
    return {
        "proteinFamily": {"value": "Unknown", "confidence": 0.0, "support": {"motifs": [], "goTerms": [], "sources": []}},
        "function": {"value": "Unknown", "confidence": 0.0, "support": {"motifs": [], "goTerms": [], "sources": []}},
        "enzymeInfo": {
            "value": {"isEnzyme": "Unknown", "ecNumber": "Unknown", "description": "Unknown"},
            "confidence": 0.0,
            "support": {"motifs": [], "goTerms": [], "sources": []}
        },
        "pathways": {"value": [], "confidence": 0.0, "support": {"motifs": [], "goTerms": [], "sources": []}},
        "subcellularLocation": {"value": "Unknown", "confidence": 0.0, "support": {"motifs": [], "goTerms": [], "sources": []}},
        "proteinStructure": {
            "value": {"domains": [], "foldType": "Unknown", "isMembrane": "Unknown", "tmHelices": 0},
            "confidence": 0.0,
            "support": {"motifs": [], "goTerms": [], "sources": []}
        }
    }


