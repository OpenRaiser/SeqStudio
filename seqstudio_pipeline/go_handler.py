"""
GO (Gene Ontology) 注释处理模块

负责 GO 注释的提取、过滤和整合
支持从 UniProt JSON 直接提取 InterProScan 相关数据库信息
"""

from typing import Dict, List, Tuple, Optional


# GO 证据代码可靠性等级
GO_EVIDENCE_RELIABILITY = {
    # 实验性证据（最高可靠性）
    'IDA': 1, 'IPI': 1, 'IMP': 1, 'IGI': 1, 'IEP': 1,
    # 计算分析证据（中等可靠性）
    'ISS': 2, 'ISO': 2, 'ISA': 2, 'ISM': 2, 'IGC': 2, 
    'IBA': 2, 'IBD': 2, 'IKR': 2, 'IRD': 2,
    # 作者声明证据（中等可靠性）
    'TAS': 3, 'NAS': 3,
    # 自动推断证据（低可靠性）
    'IEA': 4,
    # 无数据支持（最低可靠性）
    'ND': 5,
}

GO_RELIABILITY_NAMES = {
    1: '实验性证据 (IDA/IPI/IMP/IGI/IEP)', 
    2: '计算分析证据 (ISS/ISO/ISA等)',
    3: '作者声明证据 (TAS/NAS)',
    4: '自动推断证据 (IEA)',
    5: '无数据支持 (ND)'
}

# InterProScan 相关数据库配置（从 UniProt JSON 提取）
# 优先级高的数据库（强烈推荐）
PRIORITY_DATABASES = ['Pfam', 'InterPro', 'Gene3D', 'PANTHER']
# 次要数据库（推荐）
SECONDARY_DATABASES = ['SUPFAM', 'CDD', 'NCBIfam', 'FunFam']
# 所有支持的数据库（移除了 PROSITE、PRINTS、SMART，这些数据库信息对 LLM 推理帮助有限）
ALL_INTERPROSCAN_DATABASES = PRIORITY_DATABASES + SECONDARY_DATABASES


def get_go_evidence_reliability(evidence_type: str) -> int:
    """
    获取 GO 证据代码的可靠性等级
    
    Args:
        evidence_type: 证据代码，格式如 "IDA:HPA" 或 "IEA:Ensembl"
        
    Returns:
        可靠性等级 (1-5, 1最高, 5最低)
    """
    if not evidence_type:
        return 5
    
    evidence_code = evidence_type.split(':')[0] if ':' in evidence_type else evidence_type
    return GO_EVIDENCE_RELIABILITY.get(evidence_code, 4)


class GOAnnotationExtractor:
    """GO 注释提取器（扩展版本，支持从 UniProt JSON 提取 InterProScan 相关信息）"""
    
    def __init__(self, max_go_per_protein: int = 20,
                 min_reliability_level: int = 4,
                 go_source_filter: str = 'all'):
        """
        初始化 GO 注释提取器
        
        Args:
            max_go_per_protein: 每个蛋白质最多提取的 GO 数量
            min_reliability_level: 最低接受的可靠性等级 (1-5)
            go_source_filter: GO 来源筛选策略（默认 'all'）
                - 'all': 保留所有来源的 GO（默认，向后兼容）
                - 'interpro_only': 只保留 IEA:InterPro（真正来自 InterPro）
                - 'interpro_and_unirule': 保留 IEA:InterPro 和 IEA:UniProtKB-UniRule
        """
        self.max_go_per_protein = max_go_per_protein
        self.min_reliability_level = min_reliability_level
        self.go_source_filter = go_source_filter
        
        # 向后兼容：如果传入的是布尔值，转换为字符串
        if isinstance(go_source_filter, bool):
            self.go_source_filter = 'interpro_only' if go_source_filter else 'all'
    
    def _should_keep_go(self, evidence_type: str) -> bool:
        """
        判断是否应该保留该 GO（根据来源筛选策略）
        
        Args:
            evidence_type: GO 证据类型，格式如 "IEA:InterPro" 或 "IEA:UniProtKB-UniRule"
            
        Returns:
            True 如果应该保留，False 如果应该过滤
        """
        if self.go_source_filter == 'all':
            return True
        elif self.go_source_filter == 'interpro_only':
            return evidence_type == 'IEA:InterPro'
        elif self.go_source_filter == 'interpro_and_unirule':
            return evidence_type in ['IEA:InterPro', 'IEA:UniProtKB-UniRule']
        else:
            # 未知的筛选策略，默认保留所有
            return True
    
    def extract_from_uniprot(self, raw_entries: Dict[str, dict]) -> Tuple[Dict, Dict]:
        """
        从 UniProt JSON 中提取 Pfam 和 GO 注释（兼容旧接口）
        
        Args:
            raw_entries: 原始 UniProt JSON 条目字典
            
        Returns:
            (pfam_info, go_info)
        """
        # 调用完整提取方法，只返回前两个结果保持兼容
        pfam_info, go_info, _ = self.extract_all_from_uniprot(raw_entries)
        return pfam_info, go_info
    
    def extract_all_from_uniprot(self, raw_entries: Dict[str, dict]) -> Tuple[Dict, Dict, Dict]:
        """
        从 UniProt JSON 中提取完整的 InterProScan 相关信息
        包括 Pfam、GO、以及其他数据库（InterPro、Gene3D、PANTHER、SUPERFAMILY 等）
        
        这些信息相当于预计算的 InterProScan 结果，可直接用于 LLM 推理
        
        Args:
            raw_entries: 原始 UniProt JSON 条目字典
            
        Returns:
            (pfam_info, go_info, interproscan_info)
            - pfam_info: {protein_id: {'pfam_ids': [...]}}
            - go_info: {protein_id: {'go_ids': [...], 'go_sources': {...}}}
            - interproscan_info: {protein_id: {'sequence': ..., 'interproscan_results': {...}}}
        """
        print("正在从 UniProt JSON 中提取 InterProScan 相关注释...")
        print(f"  配置: 每个蛋白质最多 {self.max_go_per_protein} 个 GO，最低可靠性等级 {self.min_reliability_level}")
        if self.go_source_filter == 'interpro_only':
            print(f"  🔍 GO 来源筛选: 只保留 IEA:InterPro（真正来自 InterPro）")
        elif self.go_source_filter == 'interpro_and_unirule':
            print(f"  🔍 GO 来源筛选: 保留 IEA:InterPro 和 IEA:UniProtKB-UniRule")
        else:
            print(f"  🔍 GO 来源筛选: 保留所有来源（默认）")
        pfam_info = {}
        go_info = {}
        interproscan_info = {}
        
        # 统计信息
        total_go_before_filter = 0
        total_go_after_filter = 0
        reliability_stats = {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
        db_stats = {db: 0 for db in ALL_INTERPROSCAN_DATABASES}
        
        for protein_id, entry in raw_entries.items():
            cross_refs = entry.get('uniProtKBCrossReferences', [])
            sequence = entry.get('sequence', {}).get('value', '')
            
            # 初始化 InterProScan 结果结构（移除了 PROSITE、PRINTS、SMART）
            ipr_results = {
                'pfam_id': [],      # Pfam 域
                'interpro_id': [],  # InterPro 条目
                'gene3d_id': [],    # Gene3D (CATH)
                'panther_id': [],   # PANTHER 家族
                'supfam_id': [],    # SUPERFAMILY (SCOP)
                'cdd_id': [],       # CDD 保守结构域
                'ncbifam_id': [],   # NCBIfam
                'funfam_id': [],    # FunFam 功能家族
            }
            
            # 提取各数据库信息
            pfam_ids = []
            
            for ref in cross_refs:
                db = ref.get('database')
                ref_id = ref.get('id')
                if not ref_id:
                    continue
                
                # 获取条目名称/描述
                entry_name = ''
                for prop in ref.get('properties', []):
                    if prop.get('key') == 'EntryName':
                        entry_name = prop.get('value', '')
                        break
                
                # Pfam
                if db == 'Pfam':
                    pfam_ids.append(ref_id)
                    ipr_results['pfam_id'].append({ref_id: entry_name})
                    db_stats['Pfam'] += 1
                
                # InterPro
                elif db == 'InterPro':
                    ipr_results['interpro_id'].append({ref_id: entry_name})
                    db_stats['InterPro'] += 1
                
                # Gene3D (CATH 结构分类)
                elif db == 'Gene3D':
                    ipr_results['gene3d_id'].append({ref_id: entry_name})
                    db_stats['Gene3D'] += 1
                
                # PANTHER
                elif db == 'PANTHER':
                    # 跳过子家族条目（如 PTHR11066:SF34），只保留主家族
                    if ':SF' not in ref_id:
                        ipr_results['panther_id'].append({ref_id: entry_name})
                        db_stats['PANTHER'] += 1
                
                # SUPERFAMILY (注意 UniProt 中是 SUPFAM)
                elif db == 'SUPFAM':
                    ipr_results['supfam_id'].append({ref_id: entry_name})
                    db_stats['SUPFAM'] += 1
                
                # CDD
                elif db == 'CDD':
                    ipr_results['cdd_id'].append({ref_id: entry_name})
                    db_stats['CDD'] += 1
                
                # NCBIfam (包含 TIGRFAMs)
                elif db == 'NCBIfam':
                    ipr_results['ncbifam_id'].append({ref_id: entry_name})
                    db_stats['NCBIfam'] += 1
                
                # FunFam
                elif db == 'FunFam':
                    ipr_results['funfam_id'].append({ref_id: entry_name})
                    db_stats['FunFam'] += 1
                
                # 注意：PROSITE、PRINTS、SMART 已移除，这些数据库对 LLM 推理帮助有限
            
            pfam_info[protein_id] = {'pfam_ids': pfam_ids}
            
            # 构建 interproscan_info（过滤空列表）
            filtered_ipr_results = {k: v for k, v in ipr_results.items() if v}
            interproscan_info[protein_id] = {
                'sequence': sequence,
                'interproscan_results': filtered_ipr_results
            }
            
            # 提取 GO 信息（带可靠性评估和过滤）
            go_candidates = []
            
            for ref in cross_refs:
                if ref.get('database') == 'GO':
                    go_id = ref.get('id')
                    if not go_id:
                        continue
                    
                    # 移除 "GO:" 前缀（如果有）
                    clean_go_id = go_id.replace('GO:', '')
                    
                    # 提取证据类型
                    evidence_type = 'IEA:Unknown'  # 默认值
                    go_term = None
                    
                    for prop in ref.get('properties', []):
                        if prop.get('key') == 'GoEvidenceType':
                            evidence_type = prop.get('value', 'IEA:Unknown')
                        elif prop.get('key') == 'GoTerm':
                            go_term = prop.get('value', '')
                    
                    # 计算可靠性等级
                    reliability = get_go_evidence_reliability(evidence_type)
                    
                    # 根据来源筛选策略决定是否保留该 GO
                    if not self._should_keep_go(evidence_type):
                        continue
                    
                    # 过滤：只保留满足最低可靠性要求的 GO
                    if reliability > self.min_reliability_level:
                        continue
                    
                    go_candidates.append({
                        'go_id': clean_go_id,
                        'evidence_type': evidence_type,
                        'reliability': reliability,
                        'go_term': go_term
                    })
                    
                    reliability_stats[reliability] = reliability_stats.get(reliability, 0) + 1
            
            total_go_before_filter += len(go_candidates)
            
            # 按可靠性排序（可靠性高的在前）
            go_candidates.sort(key=lambda x: (x['reliability'], x['go_id']))
            
            # 限制数量
            selected_go = go_candidates[:self.max_go_per_protein]
            total_go_after_filter += len(selected_go)
            
            # 构建 go_info - 注意这里 source 标记为 'InterProScan' 以便统一处理
            go_ids = []
            go_sources = {}
            
            for go_item in selected_go:
                go_id = go_item['go_id']
                go_ids.append(go_id)
                go_sources[go_id] = {
                    'source': 'InterProScan',  # 改为 InterProScan，因为 UniProt 中的 GO 实际来自 InterPro 预计算
                    'evalue': 'N/A',
                    'evidence_type': go_item['evidence_type'],
                    'reliability': go_item['reliability'],
                    'go_term': go_item['go_term']
                }
            
            go_info[protein_id] = {
                'go_ids': go_ids,
                'go_sources': go_sources
            }
        
        # 打印统计信息
        pfam_count = sum(1 for v in pfam_info.values() if v['pfam_ids'])
        go_count = sum(1 for v in go_info.values() if v['go_ids'])
        ipr_count = sum(1 for v in interproscan_info.values() if v['interproscan_results'])
        
        print(f"\n提取完成:")
        print(f"  - {pfam_count} 个蛋白质有 Pfam 注释")
        print(f"  - {go_count} 个蛋白质有 GO 注释")
        print(f"  - {ipr_count} 个蛋白质有 InterProScan 相关注释")
        print(f"  - GO 总数: {total_go_before_filter} -> {total_go_after_filter} (过滤后)")
        
        print(f"\n各数据库统计:")
        for db in ALL_INTERPROSCAN_DATABASES:
            count = db_stats.get(db, 0)
            if count > 0:
                priority = "★" if db in PRIORITY_DATABASES else "☆" if db in SECONDARY_DATABASES else ""
                print(f"  {priority} {db}: {count} 条")
        
        print(f"\nGO 可靠性分布:")
        for level in sorted(reliability_stats.keys()):
            count = reliability_stats[level]
            if count > 0:
                print(f"  - 等级 {level} ({GO_RELIABILITY_NAMES[level]}): {count} 个")
        
        return pfam_info, go_info, interproscan_info


class GOIntegrator:
    """GO 信息整合器"""
    
    def __init__(self, go_topk: int = 1, use_foldseek: bool = True,
                 foldseek_database: str = "foldseek_db/sp"):
        """
        初始化 GO 整合器
        
        Args:
            go_topk: GO 整合的 top-k 参数
            use_foldseek: 是否使用 Foldseek
            foldseek_database: Foldseek 数据库路径
        """
        from tools.go_integration_pipeline import GOIntegrationPipeline
        
        self.go_pipeline = GOIntegrationPipeline(
            topk=go_topk,
            use_foldseek=use_foldseek,
            foldseek_database=foldseek_database
        )
    
    def integrate(self, interproscan_info: Dict, blast_info: Dict,
                  foldseek_info: Dict, uniprot_go_info: Dict) -> Dict:
        """
        整合来自多个来源的 GO 信息
        
        Args:
            interproscan_info: InterProScan 结果
            blast_info: BLAST 结果
            foldseek_info: Foldseek 结果
            uniprot_go_info: UniProt GO 信息
            
        Returns:
            整合后的 GO 信息字典
        """
        print("整合 GO 信息...")
        
        # 使用 GO integration pipeline 进行整合
        protein_go_dict = self.go_pipeline.first_level_filtering(
            interproscan_info, blast_info, foldseek_info
        )
        
        # 合并 UniProt 中的 GO 信息
        for protein_id, uniprot_go in uniprot_go_info.items():
            if protein_id in protein_go_dict:
                # 合并 GO IDs
                existing_go_ids = set(protein_go_dict[protein_id].get('go_ids', []))
                uniprot_go_ids = set(uniprot_go.get('go_ids', []))
                combined_go_ids = list(existing_go_ids | uniprot_go_ids)
                
                # 合并 GO sources
                existing_sources = protein_go_dict[protein_id].get('go_sources', {})
                uniprot_sources = uniprot_go.get('go_sources', {})
                combined_sources = {**existing_sources, **uniprot_sources}
                
                protein_go_dict[protein_id] = {
                    'go_ids': combined_go_ids,
                    'go_sources': combined_sources
                }
            else:
                protein_go_dict[protein_id] = uniprot_go
        
        print(f"GO 信息整合完成: {len(protein_go_dict)} 个蛋白质")
        return protein_go_dict


