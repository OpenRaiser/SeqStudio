import json
import sys
import os
import threading
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collections import defaultdict

# Global variable declarations
_go_data = None
_go_definition_index = None  # 新增：GO 定义索引（哈希表）
_go_name_index = None  # GO 名称（lbl）索引，用于 prompt 中展示
_protein_go_dict = None
_current_go_info_path = None  # 新增：跟踪当前加载的 GO 文件路径
_go_load_lock = threading.Lock()
_go_load_printed = False  # 仅打印一次，避免多线程/多进程下刷屏


def _load_go_data(go_info_path, verbose=False):
    """Lazily loads GO data and builds definition + name index. Thread-safe, prints at most once."""
    global _go_data, _go_definition_index, _go_name_index, _current_go_info_path, _go_load_printed
    
    # 快速路径：已加载相同文件，直接返回
    if _go_data is not None and _current_go_info_path == go_info_path:
        return
    
    with _go_load_lock:
        if _go_data is not None and _current_go_info_path == go_info_path:
            return
        try:
            with open(go_info_path, 'r') as f:
                _go_data = json.load(f)
            _current_go_info_path = go_info_path
            
            # 构建 GO 定义与名称索引（O(n) 一次性构建，之后查找为 O(1)）
            _go_definition_index = {}
            _go_name_index = {}
            if _go_data and 'graphs' in _go_data and len(_go_data['graphs']) > 0:
                for node in _go_data['graphs'][0].get('nodes', []):
                    node_id = node.get('id', '')
                    # 提取 GO ID（格式：http://purl.obolibrary.org/obo/GO_0000001）
                    if 'GO_' in node_id:
                        go_id_part = node_id.split('GO_')[-1] if 'GO_' in node_id else None
                        if not go_id_part:
                            continue
                        # 名称（lbl）通常都有
                        name = node.get('lbl', '') or ''
                        _go_name_index[go_id_part] = name
                        _go_name_index[f"GO:{go_id_part}"] = name
                        # 定义（可能没有）
                        if 'meta' in node and node['meta'] and 'definition' in node['meta']:
                            definition = node['meta']['definition'].get('val', '')
                            if definition:
                                _go_definition_index[go_id_part] = definition
                                _go_definition_index[f"GO:{go_id_part}"] = definition
            
            if verbose and not _go_load_printed:
                _go_load_printed = True
                print(f"GO 索引已加载: {len(_go_definition_index)} 定义, {len(_go_name_index)} 名称")
            
        except Exception as e:
            print(f"Error loading GO data file: {str(e)}")
            _go_data = None
            _go_definition_index = None
            _go_name_index = None

def _load_protein_go_dict(protein2gopath):
    """Lazily loads the protein-to-GO mapping data."""
    global _protein_go_dict
    if _protein_go_dict is None:
        try:
            _protein_go_dict = {}
            with open(protein2gopath, 'r') as f:
                for line in f:
                    data = json.loads(line)
                    _protein_go_dict[data['protein_id']] = data['GO_id']
        except Exception as e:
            print(f"Error loading protein-to-GO mapping data: {str(e)}")
            _protein_go_dict = None

def get_go_definition(go_id, go_info_path):
    """Gets the definition of a GO term. Optimized with O(1) hash lookup."""
    global _go_definition_index
    
    _load_go_data(go_info_path)
    
    if _go_definition_index is None:
        return None
    
    # 标准化 GO ID（移除可能的前缀）
    clean_go_id = go_id
    if go_id.startswith('GO:'):
        clean_go_id = go_id[3:]
    elif go_id.startswith('GO_'):
        clean_go_id = go_id[3:]
    
    # O(1) 哈希查找
    return _go_definition_index.get(clean_go_id)


def get_go_info(go_id, go_info_path):
    """
    获取 GO 条目的名称与定义，用于在 prompt 中展示完整描述。
    返回 {"name": str, "definition": str}，若未找到则 definition 为空字符串，name 可为空。
    """
    global _go_definition_index, _go_name_index
    
    _load_go_data(go_info_path)
    
    clean_go_id = go_id
    if go_id.startswith('GO:'):
        clean_go_id = go_id[3:]
    elif go_id.startswith('GO_'):
        clean_go_id = go_id[3:]
    
    name = (_go_name_index or {}).get(clean_go_id) or (_go_name_index or {}).get(go_id) or ''
    definition = (_go_definition_index or {}).get(clean_go_id) or (_go_definition_index or {}).get(go_id) or ''
    return {"name": name, "definition": definition}


def get_go_definitions_batch(go_ids, go_info_path):
    """
    批量获取多个 GO term 的定义。
    
    Args:
        go_ids: GO ID 列表
        go_info_path: GO 信息文件路径
    
    Returns:
        dict: {go_id: definition} 字典
    """
    global _go_definition_index
    
    _load_go_data(go_info_path)
    
    if _go_definition_index is None:
        return {}
    
    result = {}
    for go_id in go_ids:
        # 标准化 GO ID
        clean_go_id = go_id
        if go_id.startswith('GO:'):
            clean_go_id = go_id[3:]
        elif go_id.startswith('GO_'):
            clean_go_id = go_id[3:]
        
        definition = _go_definition_index.get(clean_go_id)
        if definition:
            result[clean_go_id] = definition
    
    return result

def analyze_protein_go(protein_id, protein2gopath, go_info_path):
    """
    Analyzes the GO annotation information for a protein, including GO IDs and definitions.
    
    Args:
        protein_id (str): The protein ID.
        protein2gopath (str): Path to the protein-to-GO mapping file.
    
    Returns:
        dict: A dictionary containing GO information.
    """
    _load_protein_go_dict(protein2gopath)
    if _protein_go_dict is None:
        return {
            "status": "error",
            "message": "Failed to load GO data"
        }

    if protein_id not in _protein_go_dict:
        return {
            "status": "error",
            "message": f"GO annotation for protein {protein_id} not found"
        }
    
    go_ids = _protein_go_dict[protein_id]
    go_info = []
    all_definitions = {}
    
    for go_id in go_ids:
        # Get the GO definition
        definition = get_go_definition(go_id, go_info_path)
        if definition:
            all_definitions[go_id] = definition
        
        go_info.append({
            "go_id": go_id
        })
    
    return {
        "status": "success" if len(go_info) > 0 else "error",
        "protein_id": protein_id,
        "go_annotations": go_info,
        "all_related_definitions": all_definitions
    }

# Example usage
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description='Analyze GO annotation information for a protein.')
    parser.add_argument('--protein_id', type=str, required=True, help='The protein ID, e.g., A8CF74')
    parser.add_argument('--protein2gopath', type=str, required=True, help='Path to the protein-to-GO mapping file (JSON Lines format)')
    parser.add_argument('--go_info_path', type=str, required=True, help='Path to the GO ontology file (go.json)')
    args = parser.parse_args()
    
    result = analyze_protein_go(args.protein_id, args.protein2gopath, args.go_info_path)
    
    if result["status"] == "success":
        print(f"\nProtein {result['protein_id']} GO annotations:")
        
        for anno in result["go_annotations"]:
            print(f"\nGO ID: {anno['go_id']}")
        
        print("\nAll related GO ID definitions:")
        for go_id, definition in result["all_related_definitions"].items():
            print(f"\nGO:{go_id}")
            print(f"Definition: {definition}")
    else:
        print(result["message"])