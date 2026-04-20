"""
解析LLM回答中的结构化预测信息
"""
import json
import re
from typing import Dict, Optional, List, Tuple


def parse_structured_prediction(llm_response: str) -> Dict:
    """
    从LLM回答中解析结构化预测信息
    
    Args:
        llm_response: LLM的完整回答文本
        
    Returns:
        包含结构化预测信息的字典，格式与schema_example.json中的llm_structured一致
    """
    # 查找STRUCTURED_PREDICTION部分
    pattern = r'###\s*\[STRUCTURED_PREDICTION\](.*?)(?:---|$)'
    match = re.search(pattern, llm_response, re.DOTALL | re.IGNORECASE)
    
    if not match:
        # 如果没有找到结构化预测部分，返回默认值
        return _get_default_structured_prediction()
    
    prediction_text = match.group(1).strip()
    
    # 解析每一行
    structured_prediction = {}
    confidence_breakdown = {}
    
    # 定义字段映射
    field_mapping = {
        'ORGANISM': 'organism',
        'TAXON_ID': 'taxon_id',
        'PROTEIN_FAMILY': 'protein_family',
        'PRIMARY_FUNCTION': 'primary_function',
        'ENZYME_EC': 'enzyme_ec',
        'PATHWAY': 'pathway',
        'SUBCELLULAR_LOCATION': 'subcellular_location',
        'STRUCTURAL_CLASS': 'structural_class'
    }
    
    for line in prediction_text.split('\n'):
        line = line.strip()
        if not line or ':' not in line:
            continue
            
        # 解析格式: FIELD: value | CONFIDENCE: confidence
        parts = line.split('|')
        if len(parts) < 2:
            continue
            
        # 解析字段名和值
        field_part = parts[0].strip()
        if ':' not in field_part:
            continue
        
        # 处理字段名可能包含**加粗标记的情况
        field_name, value = field_part.split(':', 1)
        field_name = field_name.strip()
        # 移除**加粗标记
        field_name = field_name.replace('**', '').strip()
        value = value.strip()
        
        # 移除值中可能存在的说明文字（如*(Evidence: ...)*）
        # 如果值中包含|，说明后面可能有额外信息，需要提取|之前的部分
        if '|' in value:
            # 这种情况不应该发生，因为我们已经用|分割了parts
            # 但为了安全起见，我们只取第一个部分
            value = value.split('|')[0].strip()
        
        # 移除值中的加粗标记和说明文字（如*(...)*）
        value = re.sub(r'\*\([^)]*\)\*', '', value).strip()  # 移除*(...)*格式的说明
        value = value.replace('**', '').strip()  # 移除加粗标记
        
        # 解析置信度
        confidence = 0.0
        for part in parts[1:]:
            if 'CONFIDENCE' in part.upper():
                conf_match = re.search(r'(\d+\.?\d*)', part)
                if conf_match:
                    confidence = float(conf_match.group(1))
                    # 确保置信度在0-1之间
                    confidence = max(0.0, min(1.0, confidence))
                break
        
        # 映射字段名
        if field_name in field_mapping:
            mapped_name = field_mapping[field_name]
            
            # 特殊处理PATHWAY字段（应该是JSON数组）
            if mapped_name == 'pathway':
                try:
                    # 尝试解析JSON数组
                    if value.startswith('[') and value.endswith(']'):
                        value = json.loads(value)
                    else:
                        # 如果不是JSON格式，尝试从字符串中提取
                        value = _parse_pathway_string(value)
                except:
                    value = _parse_pathway_string(value)
            else:
                # 处理"Unknown"和"N/A"值
                if value.upper() in ['UNKNOWN', 'N/A', 'NA', 'NULL', '']:
                    value = None
            
            structured_prediction[mapped_name] = value
            confidence_breakdown[mapped_name] = confidence
    
    # 确保所有字段都存在
    result = _get_default_structured_prediction()
    result.update(structured_prediction)
    result['confidence_breakdown'] = confidence_breakdown
    
    # 计算总体置信度分数（平均值）
    if confidence_breakdown:
        result['confidence_score'] = sum(confidence_breakdown.values()) / len(confidence_breakdown)
    else:
        result['confidence_score'] = 0.0
    
    return result


def _parse_pathway_string(value: str) -> List[str]:
    """
    从字符串中解析pathway列表
    
    Args:
        value: pathway字符串
        
    Returns:
        pathway列表
    """
    if not value or value.upper() in ['UNKNOWN', 'N/A', 'NA', 'NULL', '[]']:
        return []
    
    # 尝试解析JSON格式
    if value.startswith('[') and value.endswith(']'):
        try:
            return json.loads(value)
        except:
            pass
    
    # 尝试从引号中提取
    pathways = re.findall(r'"([^"]+)"', value)
    if pathways:
        return pathways
    
    # 尝试从方括号中提取
    pathways = re.findall(r'\[(.*?)\]', value)
    if pathways:
        # 分割逗号分隔的值
        result = []
        for pathway_str in pathways:
            parts = [p.strip().strip('"\'') for p in pathway_str.split(',')]
            result.extend([p for p in parts if p])
        return result
    
    # 如果都不行，返回空列表
    return []


def _parse_enzyme_info(value: str) -> dict:
    """
    解析 enzyme_info 字段（新格式）
    
    返回值是一个包含以下键的字典:
    - isEnzyme: "Yes", "No", 或 "Unknown"
    - ecNumber: EC 编号或 "Unknown"/"N/A"
    - description: 酶活性描述
    
    Args:
        value: 从LLM输出中提取的值
        
    Returns:
        酶信息字典
    """
    default_result = {
        "isEnzyme": "Unknown",
        "ecNumber": "Unknown",
        "description": "Unknown"
    }
    
    if not value:
        return default_result
    
    # 尝试解析JSON对象
    if value.strip().startswith('{'):
        try:
            parsed = json.loads(value.strip())
            return _validate_enzyme_info(parsed)
        except json.JSONDecodeError:
            pass
    
    # 尝试从字符串中提取JSON对象
    json_match = re.search(r'\{.*\}', value, re.DOTALL)
    if json_match:
        try:
            parsed = json.loads(json_match.group(0))
            return _validate_enzyme_info(parsed)
        except json.JSONDecodeError:
            pass
    
    # 无法解析，返回默认值
    return default_result


def _validate_enzyme_info(data: dict) -> dict:
    """
    验证和标准化酶信息数据
    
    Args:
        data: 原始酶信息数据
        
    Returns:
        标准化后的酶信息字典
    """
    # 标准化 isEnzyme 值
    is_enzyme = data.get("isEnzyme", data.get("is_enzyme", "Unknown"))
    if isinstance(is_enzyme, str):
        is_enzyme_upper = is_enzyme.strip().upper()
        if is_enzyme_upper in ["YES", "TRUE", "1"]:
            is_enzyme = "Yes"
        elif is_enzyme_upper in ["NO", "FALSE", "0"]:
            is_enzyme = "No"
        else:
            is_enzyme = "Unknown"
    elif isinstance(is_enzyme, bool):
        is_enzyme = "Yes" if is_enzyme else "No"
    else:
        is_enzyme = "Unknown"
    
    # 标准化 ecNumber
    ec_number = data.get("ecNumber", data.get("ec_number", data.get("EC", "Unknown")))
    if ec_number is None or (isinstance(ec_number, str) and ec_number.strip().upper() in ["", "UNKNOWN", "N/A", "NA"]):
        ec_number = "Unknown" if is_enzyme == "Yes" else "N/A"
    
    # 获取 description
    description = data.get("description", "Unknown")
    if description is None or (isinstance(description, str) and description.strip().upper() in ["", "UNKNOWN"]):
        description = "Unknown" if is_enzyme == "Yes" else "N/A"
    
    return {
        "isEnzyme": is_enzyme,
        "ecNumber": ec_number,
        "description": description
    }


def _parse_protein_structure(value: str) -> dict:
    """
    解析 protein_structure 字段（新格式）
    
    返回值是一个包含以下键的字典:
    - domains: 结构域列表
    - foldType: 折叠类型
    - isMembrane: "Yes", "No", 或 "Unknown"
    - tmHelices: 跨膜螺旋数
    
    Args:
        value: 从LLM输出中提取的值
        
    Returns:
        蛋白质结构信息字典
    """
    default_result = {
        "domains": [],
        "foldType": "Unknown",
        "isMembrane": "Unknown",
        "tmHelices": 0
    }
    
    if not value:
        return default_result
    
    # 尝试解析JSON对象
    if value.strip().startswith('{'):
        try:
            parsed = json.loads(value.strip())
            return _validate_protein_structure(parsed)
        except json.JSONDecodeError:
            pass
    
    # 尝试从字符串中提取JSON对象
    json_match = re.search(r'\{.*\}', value, re.DOTALL)
    if json_match:
        try:
            parsed = json.loads(json_match.group(0))
            return _validate_protein_structure(parsed)
        except json.JSONDecodeError:
            pass
    
    # 无法解析，返回默认值
    return default_result


def _validate_protein_structure(data: dict) -> dict:
    """
    验证和标准化蛋白质结构数据
    
    Args:
        data: 原始蛋白质结构数据
        
    Returns:
        标准化后的蛋白质结构字典
    """
    # 获取 domains
    domains = data.get("domains", [])
    if isinstance(domains, str):
        domains = [domains] if domains else []
    elif not isinstance(domains, list):
        domains = []
    
    # 获取 foldType
    fold_type = data.get("foldType", data.get("fold_type", "Unknown"))
    if fold_type is None or (isinstance(fold_type, str) and fold_type.strip().upper() in ["", "UNKNOWN"]):
        fold_type = "Unknown"
    
    # 标准化 isMembrane
    is_membrane = data.get("isMembrane", data.get("is_membrane", "Unknown"))
    if isinstance(is_membrane, str):
        is_membrane_upper = is_membrane.strip().upper()
        if is_membrane_upper in ["YES", "TRUE", "1"]:
            is_membrane = "Yes"
        elif is_membrane_upper in ["NO", "FALSE", "0"]:
            is_membrane = "No"
        else:
            is_membrane = "Unknown"
    elif isinstance(is_membrane, bool):
        is_membrane = "Yes" if is_membrane else "No"
    else:
        is_membrane = "Unknown"
    
    # 获取 tmHelices
    tm_helices = data.get("tmHelices", data.get("tm_helices", 0))
    if tm_helices is None:
        tm_helices = 0
    elif isinstance(tm_helices, str):
        try:
            tm_helices = int(tm_helices)
        except ValueError:
            tm_helices = 0
    elif not isinstance(tm_helices, int):
        tm_helices = 0
    
    return {
        "domains": domains,
        "foldType": fold_type,
        "isMembrane": is_membrane,
        "tmHelices": tm_helices
    }


# ============ 旧格式兼容函数（保留向后兼容）============

def _parse_catalytic_activity(value: str) -> dict | str:
    """
    解析 catalytic activity 字段（旧格式，保留向后兼容）
    
    返回值有三种类型:
    1. 如果蛋白质是酶，返回包含以下键的字典:
       - ec_number: EC 编号
       - reaction: 催化反应描述
       - substrates: 底物列表
       - products: 产物列表
       - cofactors: 辅因子列表（可选）
    2. 如果蛋白质确定不是酶，返回 "Not an enzyme"
    3. 如果无法确定，返回 "Unknown"
    
    Args:
        value: 从LLM输出中提取的值
        
    Returns:
        催化活性字典、"Not an enzyme" 或 "Unknown"
    """
    if not value:
        return "Unknown"
    
    normalized = value.strip().upper()
    
    # 检查是否明确为非酶
    non_enzyme_indicators = [
        'NOT AN ENZYME', 'NOT ENZYME', 'NON-ENZYME', 'NON ENZYME',
        'NO CATALYTIC ACTIVITY', 'NO ENZYMATIC ACTIVITY',
        'STRUCTURAL PROTEIN', 'TRANSPORTER', 'RECEPTOR',
        'NOT A CATALYST', 'NO ENZYME ACTIVITY'
    ]
    for indicator in non_enzyme_indicators:
        if indicator in normalized:
            return "Not an enzyme"
    
    # 检查是否为无法确定的标识
    unknown_indicators = ['UNKNOWN', 'N/A', 'NA', 'NOT DETERMINABLE', 
                         'UNDETERMINED', 'CANNOT DETERMINE', 'UNCERTAIN', 'NULL', '']
    if normalized in unknown_indicators:
        return "Unknown"
    
    # 尝试解析JSON对象
    if value.strip().startswith('{'):
        try:
            parsed = json.loads(value.strip())
            # 验证和标准化催化活性数据
            return _validate_catalytic_activity(parsed)
        except json.JSONDecodeError:
            pass
    
    # 尝试从字符串中提取JSON对象
    json_match = re.search(r'\{.*\}', value, re.DOTALL)
    if json_match:
        try:
            parsed = json.loads(json_match.group(0))
            return _validate_catalytic_activity(parsed)
        except json.JSONDecodeError:
            pass
    
    # 如果只是EC编号格式（如 "1.1.1.1"），创建简化的催化活性结构
    ec_pattern = r'^(\d+\.[\d-]+\.[\d-]+\.[\d-]+)$'
    ec_match = re.match(ec_pattern, value.strip())
    if ec_match:
        return {
            "ec_number": ec_match.group(1),
            "reaction": "Unknown",
            "substrates": [],
            "products": [],
            "cofactors": []
        }
    
    # 无法解析，返回 Unknown
    return "Unknown"


def _validate_catalytic_activity(data: dict) -> dict:
    """
    验证和标准化催化活性数据（旧格式）
    
    Args:
        data: 原始催化活性数据
        
    Returns:
        标准化后的催化活性字典
    """
    # 标准化键名
    result = {
        "ec_number": data.get("ec_number", data.get("EC", data.get("ec", "Unknown"))),
        "reaction": data.get("reaction", data.get("catalyzed_reaction", "Unknown")),
        "substrates": data.get("substrates", data.get("substrate", [])),
        "products": data.get("products", data.get("product", [])),
        "cofactors": data.get("cofactors", data.get("cofactor", []))
    }
    
    # 确保列表类型
    if isinstance(result["substrates"], str):
        result["substrates"] = [result["substrates"]] if result["substrates"] else []
    if isinstance(result["products"], str):
        result["products"] = [result["products"]] if result["products"] else []
    if isinstance(result["cofactors"], str):
        result["cofactors"] = [result["cofactors"]] if result["cofactors"] else []
    
    return result


def _get_default_structured_prediction() -> Dict:
    """
    返回默认的结构化预测字典
    
    Returns:
        默认的结构化预测字典
    """
    return {
        'organism': None,
        'taxon_id': None,
        'protein_family': None,
        'primary_function': None,
        'enzyme_ec': None,  # 保留用于旧格式兼容
        'catalytic_activity': None,  # 新字段
        'pathway': [],
        'subcellular_location': None,
        'structural_class': None,
        'confidence_breakdown': {
            'organism': 0.0,
            'taxon_id': 0.0,
            'protein_family': 0.0,
            'primary_function': 0.0,
            'enzyme_ec': 0.0,
            'catalytic_activity': 0.0,
            'pathway': 0.0,
            'subcellular_location': 0.0,
            'structural_class': 0.0
        },
        'confidence_score': 0.0
    }


def format_structured_prediction_for_output(structured_prediction: Dict) -> Dict:
    """
    格式化结构化预测为输出格式（与schema_example.json中的structured_prediction格式一致）
    
    Args:
        structured_prediction: 解析后的结构化预测字典
        
    Returns:
        格式化的structured_prediction字典
    """
    result = {}
    confidence_breakdown = structured_prediction.get('confidence_breakdown', {})
    
    # 格式化每个字段
    fields = [
        ('organism', 'ORGANISM'),
        ('taxon_id', 'TAXON_ID'),
        ('protein_family', 'PROTEIN_FAMILY'),
        ('primary_function', 'PRIMARY_FUNCTION'),
        ('enzyme_ec', 'ENZYME_EC'),
        ('pathway', 'PATHWAY'),
        ('subcellular_location', 'SUBCELLULAR_LOCATION'),
        ('structural_class', 'STRUCTURAL_CLASS')
    ]
    
    for key, output_key in fields:
        value = structured_prediction.get(key)
        confidence = confidence_breakdown.get(key, 0.0)
        
        # 格式化值
        if value is None:
            if key == 'pathway':
                formatted_value = "[] | CONFIDENCE: {:.2f}".format(confidence)
            elif key == 'enzyme_ec':
                formatted_value = "N/A | CONFIDENCE: {:.2f}".format(confidence)
            else:
                formatted_value = "Unknown | CONFIDENCE: {:.2f}".format(confidence)
        elif key == 'pathway':
            # PATHWAY应该是JSON数组格式
            pathway_json = json.dumps(value, ensure_ascii=False)
            formatted_value = "{} | CONFIDENCE: {:.2f}".format(pathway_json, confidence)
        else:
            formatted_value = "{} | CONFIDENCE: {:.2f}".format(value, confidence)
        
        result[output_key] = formatted_value
    
    return result


def parse_structured_prediction_with_evidence(llm_response: str) -> Dict:
    """
    从LLM回答中解析带证据支持的结构化预测信息
    
    支持两种格式:
    1. 新格式: ENZYME_INFO 和 PROTEIN_STRUCTURE
    2. 旧格式: CATALYTIC_ACTIVITY 和 STRUCTURAL_CLASS（向后兼容）
    
    Args:
        llm_response: LLM的完整回答文本
        
    Returns:
        包含结构化预测信息的字典，每个字段包含value, confidence和support
    """
    # 查找STRUCTURED_PREDICTION_WITH_EVIDENCE部分
    # 支持多种格式变体:
    # 1. ### [STRUCTURED_PREDICTION_WITH_EVIDENCE]
    # 2. ### Section 2: STRUCTURED_PREDICTION_WITH_EVIDENCE (后跟 --- 分隔符)
    
    prediction_text = None
    
    # 格式1: ### [STRUCTURED_PREDICTION_WITH_EVIDENCE]
    pattern1 = r'###\s*\[STRUCTURED_PREDICTION_WITH_EVIDENCE\](.*?)(?:---|$)'
    match1 = re.search(pattern1, llm_response, re.DOTALL | re.IGNORECASE)
    if match1:
        prediction_text = match1.group(1).strip()
    
    # 格式2: ### Section 2: STRUCTURED_PREDICTION_WITH_EVIDENCE\n---\n...
    if not prediction_text:
        pattern2 = r'###\s*Section\s*2[:\s]*STRUCTURED_PREDICTION_WITH_EVIDENCE\s*\n---\s*\n(.*?)(?:---|$)'
        match2 = re.search(pattern2, llm_response, re.DOTALL | re.IGNORECASE)
        if match2:
            prediction_text = match2.group(1).strip()
    
    # 格式3: 更宽松的匹配 - 只要有 STRUCTURED_PREDICTION_WITH_EVIDENCE 后跟字段
    if not prediction_text:
        pattern3 = r'STRUCTURED_PREDICTION_WITH_EVIDENCE[^\n]*\n(?:---\s*\n)?((?:PROTEIN_FAMILY|FUNCTION|ENZYME_INFO|PATHWAYS|SUBCELLULAR_LOCATION|PROTEIN_STRUCTURE).*?)(?:---|$)'
        match3 = re.search(pattern3, llm_response, re.DOTALL | re.IGNORECASE)
        if match3:
            prediction_text = match3.group(1).strip()
    
    # 格式4: 直接查找字段行（最宽松的匹配）- 用于 LLM 没有严格按照格式输出的情况
    if not prediction_text:
        # 查找第一个字段开始到最后一个字段结束的内容
        pattern4 = r'(PROTEIN_FAMILY:.*?)(?:---\s*$|$)'
        match4 = re.search(pattern4, llm_response, re.DOTALL | re.IGNORECASE)
        if match4:
            prediction_text = match4.group(1).strip()
    
    # 格式5: 尝试从无标记的行中提取（备用方案）
    if not prediction_text:
        # 查找包含 "| CONFIDENCE" 的行，这是结构化预测的特征
        lines_with_confidence = []
        for line in llm_response.split('\n'):
            if '| CONFIDENCE' in line.upper() or '|CONFIDENCE' in line.upper():
                lines_with_confidence.append(line.strip())
        if lines_with_confidence:
            prediction_text = '\n'.join(lines_with_confidence)
    
    if not prediction_text:
        # 如果没有找到，尝试查找普通的STRUCTURED_PREDICTION
        return _convert_to_evidence_format(parse_structured_prediction(llm_response))
    
    # 解析每一行
    structured_prediction = {}
    
    # 定义字段映射（适配新旧格式）
    field_mapping = {
        # 新格式字段
        'PROTEIN_FAMILY': 'proteinFamily',
        'FUNCTION': 'function',                # 新字段名
        'PRIMARY_FUNCTION': 'function',        # 旧字段名，映射到新字段
        'ENZYME_INFO': 'enzymeInfo',
        'PROTEIN_STRUCTURE': 'proteinStructure',
        'PATHWAYS': 'pathways',
        'SUBCELLULAR_LOCATION': 'subcellularLocation',
        # 旧格式字段（向后兼容）
        'ENZYME_EC': 'catalyticActivity',
        'CATALYTIC_ACTIVITY': 'catalyticActivity',
        'STRUCTURAL_CLASS': 'structuralClass'
    }
    
    for line in prediction_text.split('\n'):
        line = line.strip()
        if not line or ':' not in line:
            continue
            
        # 解析格式: FIELD: value | CONFIDENCE: confidence | SUPPORT: evidence_json
        parts = [p.strip() for p in line.split('|')]
        if len(parts) < 2:
            continue
            
        # 解析字段名和值
        field_part = parts[0].strip()
        if ':' not in field_part:
            continue
        
        field_name, value = field_part.split(':', 1)
        field_name = field_name.strip().replace('**', '').upper()
        value = value.strip().replace('**', '')
        
        # 解析置信度
        confidence = 0.0
        for part in parts:
            if 'CONFIDENCE' in part.upper():
                conf_match = re.search(r'(\d+\.?\d*)', part)
                if conf_match:
                    confidence = float(conf_match.group(1))
                    confidence = max(0.0, min(1.0, confidence))
                break
        
        # 解析证据支持
        support = {"motifs": [], "goTerms": [], "sources": []}
        for part in parts:
            if 'SUPPORT' in part.upper():
                # 提取JSON部分
                json_match = re.search(r'\{.*\}', part)
                if json_match:
                    try:
                        support = json.loads(json_match.group(0))
                        # 确保字段格式正确
                        if 'go_terms' in support:
                            support['goTerms'] = support.pop('go_terms')
                    except:
                        pass
                break
        
        # 映射字段名
        if field_name in field_mapping:
            mapped_name = field_mapping[field_name]
            
            # 特殊处理pathways字段（应该是JSON数组）
            if mapped_name == 'pathways':
                try:
                    if value.startswith('[') and value.endswith(']'):
                        value = json.loads(value)
                    else:
                        value = _parse_pathway_string(value)
                except:
                    value = []
            
            # 特殊处理 enzymeInfo 字段（新格式）
            elif mapped_name == 'enzymeInfo':
                value = _parse_enzyme_info(value)
            
            # 特殊处理 proteinStructure 字段（新格式）
            elif mapped_name == 'proteinStructure':
                value = _parse_protein_structure(value)
            
            # 特殊处理 catalyticActivity 字段（旧格式，向后兼容）
            elif mapped_name == 'catalyticActivity':
                value = _parse_catalytic_activity(value)
            
            # 检查是否为无法预测的值，如果是则强制 confidence 为 0
            final_confidence = _get_adjusted_confidence(value, confidence, mapped_name)
            
            structured_prediction[mapped_name] = {
                "value": value,
                "confidence": final_confidence,
                "support": support
            }
    
    # 确保所有字段都存在（始终使用新格式）
    # 新格式字段
    default_fields = {
        'proteinFamily': "Unknown",
        'function': "Unknown",
        'enzymeInfo': {"isEnzyme": "Unknown", "ecNumber": "Unknown", "description": "Unknown"},
        'pathways': [],
        'subcellularLocation': "Unknown",
        'proteinStructure': {"domains": [], "foldType": "Unknown", "isMembrane": "Unknown", "tmHelices": 0}
    }
    
    # 如果有旧格式字段，转换为新格式
    if 'catalyticActivity' in structured_prediction and 'enzymeInfo' not in structured_prediction:
        old_value = structured_prediction.pop('catalyticActivity')
        # 转换旧格式到新格式
        if isinstance(old_value.get('value'), dict):
            structured_prediction['enzymeInfo'] = old_value
        elif isinstance(old_value.get('value'), str) and old_value.get('value') != "Unknown":
            ec_value = old_value.get('value')
            structured_prediction['enzymeInfo'] = {
                "value": {"isEnzyme": "Yes" if ec_value not in ["Not an enzyme", "N/A"] else "No", 
                         "ecNumber": ec_value if ec_value not in ["Not an enzyme", "N/A", "Unknown"] else "N/A",
                         "description": "Unknown"},
                "confidence": old_value.get('confidence', 0.0),
                "support": old_value.get('support', {"motifs": [], "goTerms": [], "sources": []})
            }
        else:
            structured_prediction['enzymeInfo'] = {
                "value": {"isEnzyme": "Unknown", "ecNumber": "Unknown", "description": "Unknown"},
                "confidence": 0.0,
                "support": {"motifs": [], "goTerms": [], "sources": []}
            }
    
    if 'structuralClass' in structured_prediction and 'proteinStructure' not in structured_prediction:
        old_value = structured_prediction.pop('structuralClass')
        structured_prediction['proteinStructure'] = {
            "value": {"domains": [], "foldType": old_value.get('value', "Unknown"), "isMembrane": "Unknown", "tmHelices": 0},
            "confidence": old_value.get('confidence', 0.0),
            "support": old_value.get('support', {"motifs": [], "goTerms": [], "sources": []})
        }
    
    for field, default_value in default_fields.items():
        if field not in structured_prediction:
            structured_prediction[field] = {
                "value": default_value,
                "confidence": 0.0,
                "support": {"motifs": [], "goTerms": [], "sources": []}
            }
    
    return structured_prediction


def _is_unpredictable_value(value, field_name: str) -> bool:
    """
    判断一个值是否表示"无法预测"
    
    Args:
        value: 字段值
        field_name: 字段名
        
    Returns:
        如果值表示无法预测则返回 True
    """
    # 对于 pathways 字段，空列表表示无法预测
    if field_name == 'pathways':
        if value is None or (isinstance(value, list) and len(value) == 0):
            return True
        return False
    
    # 对于 enzymeInfo 字段（新格式）:
    # - isEnzyme 为 "Unknown" -> 无法预测
    # - isEnzyme 为 "Yes" 或 "No" -> 有效预测
    if field_name == 'enzymeInfo':
        if value is None:
            return True
        if isinstance(value, dict):
            is_enzyme = value.get("isEnzyme", "Unknown")
            if isinstance(is_enzyme, str) and is_enzyme.upper() == "UNKNOWN":
                return True
            return False
        return True
    
    # 对于 proteinStructure 字段（新格式）:
    # - 如果所有主要字段都是默认值 -> 无法预测
    # - 有任何有效信息 -> 有效预测
    if field_name == 'proteinStructure':
        if value is None:
            return True
        if isinstance(value, dict):
            domains = value.get("domains", [])
            fold_type = value.get("foldType", "Unknown")
            is_membrane = value.get("isMembrane", "Unknown")
            
            # 如果有任何有效信息，就不算无法预测
            if domains and len(domains) > 0:
                return False
            if isinstance(fold_type, str) and fold_type.upper() not in ["UNKNOWN", ""]:
                return False
            if isinstance(is_membrane, str) and is_membrane.upper() in ["YES", "NO"]:
                return False
            return True
        return True
    
    # 对于 catalyticActivity 字段（旧格式）:
    # - dict (酶的催化活性信息) -> 有效预测
    # - "Not an enzyme" -> 有效预测（确定不是酶）
    # - "Unknown" -> 无法预测
    if field_name == 'catalyticActivity':
        if value is None:
            return True
        # dict 类型表示是酶，有催化活性信息
        if isinstance(value, dict):
            return False
        if isinstance(value, str):
            normalized = value.strip().upper()
            # "Not an enzyme" 是有效的预测，不算无法预测
            if 'NOT AN ENZYME' in normalized or 'NOT ENZYME' in normalized:
                return False
            # "Unknown" 或其他不确定值表示无法预测
            if normalized in ['UNKNOWN', 'N/A', 'NA', 'NOT DETERMINABLE', 'UNDETERMINED', '']:
                return True
        return False
    
    # 对于其他字段，检查是否为 Unknown、N/A 等值
    if value is None:
        return True
    
    if isinstance(value, str):
        normalized = value.strip().upper()
        unpredictable_values = {
            'UNKNOWN', 'N/A', 'NA', 'NOT APPLICABLE', 'NOT AVAILABLE',
            'NONE', 'NULL', '', 'NOT DETERMINABLE', 'UNDETERMINED',
            'CANNOT BE DETERMINED', 'NOT DETERMINED', 'UNCHARACTERIZED'
        }
        if normalized in unpredictable_values:
            return True
    
    return False


def _get_adjusted_confidence(value, original_confidence: float, field_name: str) -> float:
    """
    根据值是否可预测调整置信度
    
    Args:
        value: 字段值
        original_confidence: 原始置信度
        field_name: 字段名
        
    Returns:
        调整后的置信度（如果无法预测则为 0.0）
    """
    if _is_unpredictable_value(value, field_name):
        return 0.0
    return original_confidence


def _convert_to_evidence_format(old_format: Dict) -> Dict:
    """
    将旧格式的结构化预测转换为带证据的新格式
    
    Args:
        old_format: 旧格式的结构化预测
        
    Returns:
        新格式的结构化预测（带证据支持，使用 enzymeInfo 和 proteinStructure）
    """
    confidence_breakdown = old_format.get('confidence_breakdown', {})
    
    # 返回新格式的默认结构
    result = {
        "proteinFamily": {
            "value": old_format.get('protein_family') or "Unknown",
            "confidence": _get_adjusted_confidence(old_format.get('protein_family'), confidence_breakdown.get('protein_family', 0.0), 'proteinFamily'),
            "support": {"motifs": [], "goTerms": [], "sources": []}
        },
        "function": {
            "value": old_format.get('primary_function') or "Unknown",
            "confidence": _get_adjusted_confidence(old_format.get('primary_function'), confidence_breakdown.get('primary_function', 0.0), 'function'),
            "support": {"motifs": [], "goTerms": [], "sources": []}
        },
        "enzymeInfo": {
            "value": {"isEnzyme": "Unknown", "ecNumber": "Unknown", "description": "Unknown"},
            "confidence": 0.0,
            "support": {"motifs": [], "goTerms": [], "sources": []}
        },
        "pathways": {
            "value": old_format.get('pathway') or [],
            "confidence": _get_adjusted_confidence(old_format.get('pathway'), confidence_breakdown.get('pathway', 0.0), 'pathways'),
            "support": {"motifs": [], "goTerms": [], "sources": []}
        },
        "subcellularLocation": {
            "value": old_format.get('subcellular_location') or "Unknown",
            "confidence": _get_adjusted_confidence(old_format.get('subcellular_location'), confidence_breakdown.get('subcellular_location', 0.0), 'subcellularLocation'),
            "support": {"motifs": [], "goTerms": [], "sources": []}
        },
        "proteinStructure": {
            "value": {"domains": [], "foldType": "Unknown", "isMembrane": "Unknown", "tmHelices": 0},
            "confidence": 0.0,
            "support": {"motifs": [], "goTerms": [], "sources": []}
        }
    }
    
    # 尝试从旧格式的 enzyme_ec 字段提取酶信息
    enzyme_ec = old_format.get('enzyme_ec')
    if enzyme_ec and enzyme_ec not in ['Unknown', 'N/A', 'NA', None, '']:
        ec_confidence = confidence_breakdown.get('enzyme_ec', 0.0)
        result["enzymeInfo"] = {
            "value": {
                "isEnzyme": "Yes",
                "ecNumber": enzyme_ec,
                "description": "Unknown"
            },
            "confidence": ec_confidence,
            "support": {"motifs": [], "goTerms": [], "sources": []}
        }
    
    # 尝试从旧格式的 structural_class 字段提取结构信息
    structural_class = old_format.get('structural_class')
    if structural_class and structural_class not in ['Unknown', 'N/A', 'NA', None, '']:
        struct_confidence = confidence_breakdown.get('structural_class', 0.0)
        result["proteinStructure"]["value"]["foldType"] = structural_class
        result["proteinStructure"]["confidence"] = struct_confidence
    
    return result


def parse_single_round_response(llm_response: str) -> Tuple[str, Dict]:
    """
    解析单轮 LLM 响应，提取功能描述和结构化预测
    
    用于单轮模式，从一次 LLM 调用的响应中同时提取功能总结和结构化预测
    支持多种 LLM 输出格式变体，提高解析鲁棒性
    
    Args:
        llm_response: LLM 的完整回答文本
        
    Returns:
        (functional_summary, structured_prediction) 元组
        - functional_summary: 功能描述字符串
        - structured_prediction: 结构化预测字典
    """
    if not llm_response:
        return "", _get_default_structured_prediction_with_evidence()
    
    functional_summary = ""
    
    # === 提取功能描述 ===
    # 方法1: "### Section 1: FUNCTIONAL_SUMMARY" 格式
    section1_pattern = r'###\s*Section\s*1[:\s]*FUNCTIONAL_SUMMARY\s*\n(.*?)(?=###\s*Section\s*2|###\s*\[STRUCTURED_PREDICTION|STRUCTURED_PREDICTION|---|\Z)'
    section1_match = re.search(section1_pattern, llm_response, re.DOTALL | re.IGNORECASE)
    
    if section1_match:
        functional_summary = section1_match.group(1).strip()
    
    # 方法2: "**Functional Summary:**" 或类似格式
    if not functional_summary:
        func_summary_pattern = r'\*{0,2}Functional\s*Summary[:\s]*\*{0,2}\s*\n?(.*?)(?=###|STRUCTURED_PREDICTION|PROTEIN_FAMILY:|---|\Z)'
        func_match = re.search(func_summary_pattern, llm_response, re.DOTALL | re.IGNORECASE)
        if func_match:
            functional_summary = func_match.group(1).strip()
    
    # 方法3: 提取结构化预测之前的段落内容
    if not functional_summary:
        # 查找各种结构化预测标记之前的内容
        markers = [
            r'###\s*\[STRUCTURED_PREDICTION',
            r'###\s*Section\s*2',
            r'STRUCTURED_PREDICTION_WITH_EVIDENCE',
            r'PROTEIN_FAMILY:',
            r'---\s*\nPROTEIN_FAMILY:'
        ]
        for marker in markers:
            pattern = rf'(.*?)(?={marker})'
            match = re.search(pattern, llm_response, re.DOTALL | re.IGNORECASE)
            if match:
                pre_text = match.group(1).strip()
                # 过滤掉标题行，保留实际内容
                lines = pre_text.split('\n')
                filtered_lines = []
                for line in lines:
                    line_stripped = line.strip()
                    line_lower = line_stripped.lower()
                    # 跳过各种标题行
                    if line_lower.startswith('###') or line_lower.startswith('## ') or line_lower.startswith('**'):
                        if 'summary' in line_lower or 'section' in line_lower:
                            continue
                    if line_lower in ['section 1:', 'functional_summary', 'functional summary', '']:
                        continue
                    if line_stripped:
                        filtered_lines.append(line)
                if filtered_lines:
                    functional_summary = '\n'.join(filtered_lines).strip()
                    break
    
    # 方法4: 如果仍无法提取，尝试获取第一个主要段落
    if not functional_summary:
        # 获取第一个非空段落（至少 50 字符的连续文本）
        paragraphs = re.split(r'\n\s*\n', llm_response)
        for para in paragraphs:
            para = para.strip()
            # 跳过标题行和短文本
            if para.startswith('#') or para.startswith('---') or len(para) < 50:
                continue
            # 跳过结构化预测行
            if any(field in para.upper() for field in ['PROTEIN_FAMILY:', 'FUNCTION:', 'ENZYME_INFO:', 'PATHWAYS:']):
                continue
            functional_summary = para
            break
    
    # 清理功能描述中可能残留的格式标记
    if functional_summary:
        # 移除可能的 markdown 加粗标记
        functional_summary = re.sub(r'\*\*([^*]+)\*\*', r'\1', functional_summary)
        # 移除末尾的分隔符
        functional_summary = re.sub(r'\s*---\s*$', '', functional_summary)
        functional_summary = functional_summary.strip()
    
    # === 解析结构化预测 ===
    structured_prediction = parse_structured_prediction_with_evidence(llm_response)
    
    return functional_summary, structured_prediction


def _get_default_structured_prediction_with_evidence() -> Dict:
    """
    返回带证据的默认结构化预测字典
    
    Returns:
        默认的结构化预测字典（新格式）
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

