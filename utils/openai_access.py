import openai
import time
import random
import logging
from openai import OpenAI
# from zhipuai import ZhipuAI
import requests
import re
import urllib3
import json
from typing import Optional, Dict, Any, List
from dataclasses import dataclass
from enum import Enum
# from utils.parse_llm_output import try_parse_json_object

# 禁用SSL警告（用于内网API）
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# 配置日志（避免过多输出）
logger = logging.getLogger(__name__)


class ErrorType(Enum):
    """API 错误类型分类"""
    TIMEOUT = "timeout"
    CONNECTION = "connection"
    RATE_LIMIT = "rate_limit"
    SERVER_ERROR = "server_error"
    AUTH_ERROR = "auth_error"
    INVALID_RESPONSE = "invalid_response"
    UNKNOWN = "unknown"


@dataclass
class APIConfig:
    """API 配置"""
    max_retries: int = 15  # 增加重试次数，提高成功率（从8增加到15）
    base_delay: float = 5.0  # 增加基础延迟，避免快速重试（从3.0增加到5.0，应对rate limit）
    max_delay: float = 120.0  # 增加最大延迟（从120.0增加到300.0，5分钟，应对rate limit）
    timeout: float = 300.0  # 增加超时时间（从180.0增加到300.0，5分钟）
    jitter: float = 0.5  # 增加抖动，避免惊群效应
    # 注意：连接错误和rate limit通常由高并发导致，建议降低并发数或增加重试延迟


# 全局配置
DEFAULT_CONFIG = APIConfig()


def classify_error(error: Exception) -> ErrorType:
    """
    分类错误类型
    
    Args:
        error: 异常对象
        
    Returns:
        错误类型枚举
    """
    error_str = str(error).lower()
    error_type = type(error).__name__.lower()
    
    # 超时错误
    if 'timeout' in error_str or 'timeout' in error_type:
        return ErrorType.TIMEOUT
    
    # 连接错误
    if any(keyword in error_str for keyword in ['connection', 'connect', 'refused', 'reset', 'broken pipe']):
        return ErrorType.CONNECTION
    
    # 限流错误
    if any(keyword in error_str for keyword in ['rate limit', 'too many requests', '429', 'quota']):
        return ErrorType.RATE_LIMIT
    
    # 服务器错误
    if any(keyword in error_str for keyword in ['500', '502', '503', '504', 'internal server', 'bad gateway', 'service unavailable']):
        return ErrorType.SERVER_ERROR
    
    # 认证错误
    if any(keyword in error_str for keyword in ['401', '403', 'unauthorized', 'forbidden', 'invalid api key']):
        return ErrorType.AUTH_ERROR
    
    # 无效响应
    if any(keyword in error_str for keyword in ['none response', 'empty response', 'invalid response']):
        return ErrorType.INVALID_RESPONSE
    
    return ErrorType.UNKNOWN


def calculate_backoff_delay(attempt: int, config: APIConfig, error_type: ErrorType) -> float:
    """
    计算指数退避延迟（带抖动）
    
    Args:
        attempt: 当前重试次数（从0开始）
        config: API 配置
        error_type: 错误类型
        
    Returns:
        延迟时间（秒）
    """
    # 基础指数退避
    delay = config.base_delay * (2 ** attempt)
    
    # 根据错误类型调整
    if error_type == ErrorType.RATE_LIMIT:
        # rate limit错误：使用更长的延迟（乘以4，并添加最小延迟10秒）
        delay = max(delay * 2, 10.0)  # 至少等待10秒，然后按指数退避
    elif error_type == ErrorType.SERVER_ERROR:
        delay *= 1.5  # 服务器错误稍微多等待
    elif error_type == ErrorType.CONNECTION:
        delay *= 2.0  # 连接错误：增加延迟倍数（从1.2增加到2.0），确保连接恢复
    
    # 添加随机抖动，避免惊群效应
    jitter = delay * config.jitter * random.random()
    delay += jitter
    
    # 限制最大延迟
    return min(delay, config.max_delay)


def get_oai_completion(prompt, config: APIConfig = None, 
                       api_url: Optional[str] = None,
                       api_key: Optional[str] = None,
                       model_name: Optional[str] = None):
    """
    获取 OpenAI 风格的 API completion（带超时设置）
    
    Args:
        prompt: 输入提示
        config: API 配置
        api_url: API URL（可选，如不指定则使用默认配置）
        api_key: API 密钥（可选，如不指定则使用默认配置）
        model_name: 模型名称（可选，如不指定则使用默认配置）
        
    Returns:
        响应内容或 None
    """
    if config is None:
        config = DEFAULT_CONFIG
    
    # 默认配置
    default_api_key = "sk-uG0J1YxJr4hHnZuzJC3UhInf6u5JRQQfiicUNB1JhQHs8Rg6"
    default_base_url = "http://35.220.164.252:3888/v1/"
    default_model = "deepseek-chat"
    
    # 使用提供的参数，如果未提供则使用默认值
    base_url = api_url if api_url else default_base_url
    api_key_used = api_key if api_key else default_api_key
    model = model_name if model_name else default_model
    
    client = OpenAI(api_key=api_key_used, base_url=base_url, timeout=config.timeout)
    system_prompt = "You are a helpful assistant."
    user_prompt = prompt

    try:
        if "GLM" in model:
            response = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.1,
                top_p=0.7,
                stream=False
            )
        else:
            response = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.8,
                max_tokens=8000,
                stream=False
            )
        res = response.choices[0].message.content
        
        if res is None or res.strip() == "":
            raise Exception("Got empty response content")

        pattern = re.compile(r"```(?:json\s+)?(\{.*?\})\s*```", re.DOTALL)
        match = pattern.search(res)
        gpt_output = res

        return gpt_output
        
    except requests.exceptions.Timeout:
        raise Exception("API request timeout")
    except Exception as e:
        raise


def get_oai_completion_with_messages(messages, config: APIConfig = None,
                                     api_url: Optional[str] = None,
                                     api_key: Optional[str] = None,
                                     model_name: Optional[str] = None):
    """
    使用 messages 数组获取 OpenAI 风格的 API completion（用于多轮对话）
    
    Args:
        messages: 消息列表
        config: API 配置
        api_url: API URL（可选，如不指定则使用默认配置）
        api_key: API 密钥（可选，如不指定则使用默认配置）
        model_name: 模型名称（可选，如不指定则使用默认配置）
        
    Returns:
        响应内容或 None
    """
    if config is None:
        config = DEFAULT_CONFIG
    
    # 默认配置
    default_api_key = "sk-uG0J1YxJr4hHnZuzJC3UhInf6u5JRQQfiicUNB1JhQHs8Rg6"
    default_base_url = "http://35.220.164.252:3888/v1/"
    default_model = "deepseek-chat"
    
    # 使用提供的参数，如果未提供则使用默认值
    base_url = api_url if api_url else default_base_url
    api_key_used = api_key if api_key else default_api_key
    model = model_name if model_name else default_model
    
    client = OpenAI(api_key=api_key_used, base_url=base_url, timeout=config.timeout)

    try:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0.8,
            max_tokens=8000,
            stream=False
        )
        res = response.choices[0].message.content
        
        if res is None or res.strip() == "":
            raise Exception("Got empty response content")
            
        return res
        
    except requests.exceptions.Timeout:
        raise Exception("API request timeout")
    except Exception as e:
        raise


def call_chatgpt(ins, config: APIConfig = None,
                 api_url: Optional[str] = None,
                 api_key: Optional[str] = None,
                 model_name: Optional[str] = None):
    """
    调用 ChatGPT API（带指数退避重试和详细错误日志）
    
    Args:
        ins: 输入提示
        config: API 配置
        api_url: API URL（可选，如不指定则使用默认配置）
        api_key: API 密钥（可选，如不指定则使用默认配置）
        model_name: 模型名称（可选，如不指定则使用默认配置）
        
    Returns:
        响应内容或空字符串
    """
    if config is None:
        config = DEFAULT_CONFIG
        
    last_error = None
    last_error_type = None
    
    for attempt in range(config.max_retries):
        try:
            ans = get_oai_completion(ins, config, api_url, api_key, model_name)
            if ans is not None and ans.strip() != "":
                return ans
            else:
                raise Exception("Got None or empty response")
                
        except Exception as e:
            last_error = e
            last_error_type = classify_error(e)
            
            # 认证错误不重试
            if last_error_type == ErrorType.AUTH_ERROR:
                print(f"Authentication error, not retrying: {e}", flush=True)
                break
            
            # 计算退避延迟
            remaining_retries = config.max_retries - attempt - 1
            if remaining_retries > 0:
                delay = calculate_backoff_delay(attempt, config, last_error_type)
                print(f"API error [{last_error_type.value}], retry {attempt + 1}/{config.max_retries} in {delay:.1f}s: {str(e)[:100]}", flush=True)
                time.sleep(delay)
            else:
                print(f"API error [{last_error_type.value}], all retries exhausted: {str(e)[:100]}", flush=True)
    
    return ''


def get_oai_completion_with_messages_stream(messages, config: APIConfig = None,
                                            api_url: Optional[str] = None,
                                            api_key: Optional[str] = None,
                                            model_name: Optional[str] = None):
    """
    使用 messages 数组获取流式 API completion
    
    Args:
        messages: 消息列表
        config: API 配置
        api_url: API URL（可选，如不指定则使用默认配置）
        api_key: API 密钥（可选，如不指定则使用默认配置）
        model_name: 模型名称（可选，如不指定则使用默认配置）
        
    Yields:
        响应内容块
    """
    if config is None:
        config = DEFAULT_CONFIG
    
    # 默认配置
    default_api_key = "sk-uG0J1YxJr4hHnZuzJC3UhInf6u5JRQQfiicUNB1JhQHs8Rg6"
    default_base_url = "http://35.220.164.252:3888/v1/"
    default_model = "deepseek-chat"
    
    # 使用提供的参数，如果未提供则使用默认值
    base_url = api_url if api_url else default_base_url
    api_key_used = api_key if api_key else default_api_key
    model = model_name if model_name else default_model
    
    client = OpenAI(api_key=api_key_used, base_url=base_url, timeout=config.timeout)

    try:
        stream = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0.8,
            max_tokens=8000,
            stream=True
        )
        
        for chunk in stream:
            if chunk.choices[0].delta.content is not None:
                yield chunk.choices[0].delta.content
        
    except requests.exceptions.Timeout:
        yield "Error: API request timeout"
    except Exception as e:
        yield f"Error: {str(e)}"


def call_chatgpt_with_messages(messages, config: APIConfig = None,
                                api_url: Optional[str] = None,
                                api_key: Optional[str] = None,
                                model_name: Optional[str] = None):
    """
    使用 messages 数组调用 ChatGPT（带指数退避重试）
    
    Args:
        messages: 消息列表
        config: API 配置
        api_url: API URL（可选，如不指定则使用默认配置）
        api_key: API 密钥（可选，如不指定则使用默认配置）
        model_name: 模型名称（可选，如不指定则使用默认配置）
        
    Returns:
        响应内容或空字符串
    """
    if config is None:
        config = DEFAULT_CONFIG
        
    last_error = None
    last_error_type = None
    
    for attempt in range(config.max_retries):
        try:
            ans = get_oai_completion_with_messages(messages, config, api_url, api_key, model_name)
            if ans is not None and ans.strip() != "":
                return ans
            else:
                raise Exception("Got None or empty response")
                
        except Exception as e:
            last_error = e
            last_error_type = classify_error(e)
            
            # 认证错误不重试
            if last_error_type == ErrorType.AUTH_ERROR:
                print(f"Authentication error, not retrying: {e}", flush=True)
                break
            
            # 计算退避延迟
            remaining_retries = config.max_retries - attempt - 1
            if remaining_retries > 0:
                delay = calculate_backoff_delay(attempt, config, last_error_type)
                print(f"Connection error.", flush=True)
                print(f"Retry times: {remaining_retries}; Error: {str(e)[:80]}", flush=True)
                time.sleep(delay)
            else:
                print(f"API error [{last_error_type.value}], all retries exhausted: {str(e)[:100]}", flush=True)
    
    return ''


def call_chatgpt_with_messages_stream(messages, config: APIConfig = None,
                                       api_url: Optional[str] = None,
                                       api_key: Optional[str] = None,
                                       model_name: Optional[str] = None):
    """
    使用 messages 数组流式调用 ChatGPT（带重试）
    
    Args:
        messages: 消息列表
        config: API 配置
        api_url: API URL（可选，如不指定则使用默认配置）
        api_key: API 密钥（可选，如不指定则使用默认配置）
        model_name: 模型名称（可选，如不指定则使用默认配置）
        
    Yields:
        响应内容块
    """
    if config is None:
        config = DEFAULT_CONFIG
        
    last_error = None
    
    for attempt in range(config.max_retries):
        try:
            full_response = ""
            chunk_count = 0
            
            for chunk in get_oai_completion_with_messages_stream(messages, config, api_url, api_key, model_name):
                # Check if this is an error message
                if chunk.startswith("Error:"):
                    raise Exception(chunk)
                
                full_response += chunk
                chunk_count += 1
                yield chunk
            
            # If we got here, streaming was successful
            if full_response:
                return
            else:
                raise Exception("Got empty response")
                
        except Exception as e:
            last_error = e
            error_type = classify_error(e)
            
            remaining_retries = config.max_retries - attempt - 1
            if remaining_retries > 0:
                delay = calculate_backoff_delay(attempt, config, error_type)
                print(f"Stream error [{error_type.value}], retry {attempt + 1}/{config.max_retries} in {delay:.1f}s: {str(e)[:80]}", flush=True)
                time.sleep(delay)
            else:
                yield f"Error: Failed after {config.max_retries} retries: {str(last_error)[:100]}"
                return


# ==================== 内网 API 函数（基于 deepseekv3.py） ====================

def get_internal_api_completion(prompt, model_url=None, api_key=None, model_name=None, 
                                max_tokens=8000, temperature=0.8, config: APIConfig = None):
    """
    使用内网 API 获取 completion（基于 deepseekv3.py 的方式）
    
    Args:
        prompt: 输入提示文本
        model_url: API URL（默认使用 deepseekv3.py 中的配置）
        api_key: API 密钥（默认使用 deepseekv3.py 中的配置）
        model_name: 模型名称（默认使用 deepseekv3.py 中的配置）
        max_tokens: 最大 token 数
        temperature: 温度参数
        config: API 配置
    
    Returns:
        Response content string or None if error.
    """
    if config is None:
        config = DEFAULT_CONFIG
        
    # 默认配置（来自 deepseekv3.py）
    if model_url is None:
        model_url = 'https://10.140.158.153:1020/dsv3/all/v1/chat/completions'
    if api_key is None:
        api_key = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJ1c2VyX2lkIjoidGFuY2hlbmciLCJleHAiOjE3OTg3NjE2MDB9.Y8_p5LOR1abeERUiBG3OZxRDGFj2qE4kCr-MEvbZRss"
    if model_name is None:
        model_name = 'deepseek-v3-huawei-910b'
    
    payload = {
        "model": model_name,
        "messages": [
            {
                "role": "user",
                "content": prompt
            }
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False
    }
    
    try:
        response = requests.post(
            model_url,
            json=payload,
            verify=False,  # 禁用 SSL 验证（内网环境）
            headers={"Authorization": f"Bearer {api_key}"},
            proxies={'http': None, 'https': None},  # 禁用代理，直接访问内网地址
            timeout=config.timeout
        )
        
        if response.status_code == 200:
            result = json.loads(response.content)
            content = result["choices"][0]["message"]["content"]
            if content is None or content.strip() == "":
                raise Exception("Got empty response content from internal API")
            return content
        elif response.status_code == 429:
            raise Exception(f"Rate limit exceeded: HTTP 429")
        elif response.status_code >= 500:
            raise Exception(f"Server error: HTTP {response.status_code}")
        else:
            raise Exception(f"HTTP {response.status_code}: {response.text[:200]}")
            
    except requests.exceptions.Timeout:
        raise Exception("Internal API request timeout")
    except requests.exceptions.ConnectionError as e:
        raise Exception(f"Connection error: {str(e)[:100]}")
    except Exception as e:
        raise


def get_internal_api_completion_with_messages(messages, model_url=None, api_key=None, model_name=None, 
                                              max_tokens=8000, temperature=0.8, config: APIConfig = None):
    """
    使用内网 API 获取 completion（支持多轮对话）
    
    Args:
        messages: 消息列表，格式: [{"role": "user", "content": "..."}, ...]
        model_url: API URL
        api_key: API 密钥
        model_name: 模型名称
        max_tokens: 最大 token 数
        temperature: 温度参数
        config: API 配置
    
    Returns:
        Response content string or None if error.
    """
    if config is None:
        config = DEFAULT_CONFIG
        
    # 默认配置（来自 deepseekv3.py）
    if model_url is None:
        model_url = 'https://10.140.158.153:1020/dsv3/all/v1/chat/completions'
    if api_key is None:
        api_key = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJ1c2VyX2lkIjoidGFuY2hlbmciLCJleHAiOjE3OTg3NjE2MDB9.Y8_p5LOR1abeERUiBG3OZxRDGFj2qE4kCr-MEvbZRss"
    if model_name is None:
        model_name = 'deepseek-v3-huawei-910b'
    
    payload = {
        "model": model_name,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False
    }
    
    try:
        response = requests.post(
            model_url,
            json=payload,
            verify=False,
            headers={"Authorization": f"Bearer {api_key}"},
            proxies={'http': None, 'https': None},
            timeout=config.timeout
        )
        
        if response.status_code == 200:
            result = json.loads(response.content)
            content = result["choices"][0]["message"]["content"]
            if content is None or content.strip() == "":
                raise Exception("Got empty response content from internal API")
            return content
        elif response.status_code == 429:
            raise Exception(f"Rate limit exceeded: HTTP 429")
        elif response.status_code >= 500:
            raise Exception(f"Server error: HTTP {response.status_code}")
        else:
            raise Exception(f"HTTP {response.status_code}: {response.text[:200]}")
            
    except requests.exceptions.Timeout:
        raise Exception("Internal API request timeout")
    except requests.exceptions.ConnectionError as e:
        raise Exception(f"Connection error: {str(e)[:100]}")
    except Exception as e:
        raise


def call_chatgpt_internal(ins, model_url=None, api_key=None, model_name=None, 
                          max_tokens=8000, temperature=0.8, config: APIConfig = None):
    """
    调用内网 API（带指数退避重试逻辑）
    
    Args:
        ins: 输入提示文本
        model_url: API URL（可选）
        api_key: API 密钥（可选）
        model_name: 模型名称（可选）
        max_tokens: 最大 token 数
        temperature: 温度参数
        config: API 配置
    
    Returns:
        Response content string or empty string if all retries fail.
    """
    if config is None:
        config = DEFAULT_CONFIG
        
    last_error = None
    last_error_type = None
    
    for attempt in range(config.max_retries):
        try:
            ans = get_internal_api_completion(ins, model_url, api_key, model_name, max_tokens, temperature, config)
            if ans is not None and ans.strip() != "":
                return ans
            else:
                raise Exception("Got None or empty response from internal API")
                
        except Exception as e:
            last_error = e
            last_error_type = classify_error(e)
            
            # 认证错误不重试
            if last_error_type == ErrorType.AUTH_ERROR:
                print(f"内网 API 认证错误，不重试: {e}", flush=True)
                break
            
            # 计算退避延迟
            remaining_retries = config.max_retries - attempt - 1
            if remaining_retries > 0:
                delay = calculate_backoff_delay(attempt, config, last_error_type)
                print(f"内网 API 错误 [{last_error_type.value}], 重试 {attempt + 1}/{config.max_retries}，等待 {delay:.1f}s: {str(e)[:80]}", flush=True)
                time.sleep(delay)
            else:
                print(f"内网 API 错误 [{last_error_type.value}], 重试次数已用尽: {str(e)[:100]}", flush=True)
    
    return ''


def call_chatgpt_with_messages_internal(messages, model_url=None, api_key=None, model_name=None, 
                                        max_tokens=8000, temperature=0.8, config: APIConfig = None):
    """
    使用内网 API 调用 ChatGPT（支持多轮对话，带指数退避重试逻辑）
    
    Args:
        messages: 消息列表，格式: [{"role": "user", "content": "..."}, ...]
        model_url: API URL（可选）
        api_key: API 密钥（可选）
        model_name: 模型名称（可选）
        max_tokens: 最大 token 数
        temperature: 温度参数
        config: API 配置
    
    Returns:
        Response content string or empty string if all retries fail.
    """
    if config is None:
        config = DEFAULT_CONFIG
        
    last_error = None
    last_error_type = None
    
    for attempt in range(config.max_retries):
        try:
            ans = get_internal_api_completion_with_messages(messages, model_url, api_key, model_name, max_tokens, temperature, config)
            if ans is not None and ans.strip() != "":
                return ans
            else:
                raise Exception("Got None or empty response from internal API")
                
        except Exception as e:
            last_error = e
            last_error_type = classify_error(e)
            
            # 认证错误不重试
            if last_error_type == ErrorType.AUTH_ERROR:
                print(f"内网 API 认证错误，不重试: {e}", flush=True)
                break
            
            # 计算退避延迟
            remaining_retries = config.max_retries - attempt - 1
            if remaining_retries > 0:
                delay = calculate_backoff_delay(attempt, config, last_error_type)
                print(f"内网 API 错误 [{last_error_type.value}], 重试 {attempt + 1}/{config.max_retries}，等待 {delay:.1f}s: {str(e)[:80]}", flush=True)
                time.sleep(delay)
            else:
                print(f"内网 API 错误 [{last_error_type.value}], 重试次数已用尽: {str(e)[:100]}", flush=True)
    
    return ''
