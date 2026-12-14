from __future__ import annotations

import http.client
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ModelError(RuntimeError):
    pass


def load_settings(env_file: Path) -> dict[str, str]:
    settings = {}
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                name, separator, value = line.partition("=")
                if not separator:
                    raise ModelError(".env 的有效行应采用 变量名=值 格式")
                settings[name.strip()] = value.strip().strip("\"'")
    settings.update(os.environ)
    return settings


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    model: str
    endpoint: str
    key: str = field(repr=False)

    @classmethod
    def load(cls, env_file: Path, provider: str | None = None) -> ModelConfig:
        return cls.from_settings(load_settings(env_file), provider)

    @classmethod
    def from_settings(cls, settings: dict[str, str], provider: str | None = None) -> ModelConfig:
        provider = provider or settings.get("AGENT_PROVIDER") or "deepseek"

        if provider == "deepseek":
            key_name = "DEEPSEEK_API_KEY"
            model = "deepseek-flash"
            endpoint = "https://api.deepseek.com/chat/completions"
        elif provider == "qwen":
            key_name = "DASHSCOPE_API_KEY"
            model = "qwen-flash"
            workspace = settings.get("DASHSCOPE_WORKSPACE_ID", "").strip()
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,62}", workspace):
                raise ModelError("请在 .env 填写有效的北京区 DASHSCOPE_WORKSPACE_ID")
            endpoint = f"https://{workspace}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions"
        else:
            raise ModelError("AGENT_PROVIDER 只接受 deepseek 或 qwen")

        key = settings.get(key_name, "").strip()
        if not key or not all(33 <= ord(character) < 127 for character in key):
            raise ModelError(f"请在 .env 或环境变量中填写 {key_name}")
        return cls(provider, model, endpoint, key)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ChatClient:
    def __init__(self, config: ModelConfig):
        self.config = config
        self.opener = build_opener(NoRedirect())

    def complete(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        body = {
            "model": self.config.model,
            "messages": messages,
            "stream": False,
            "max_tokens": 2200 if tools else 64,
        }
        if tools:
            body.update(tools=tools, tool_choice="auto")
        if self.config.provider == "deepseek":
            body["thinking"] = {"type": "disabled"}
        else:
            body["enable_thinking"] = False

        request = Request(
            self.config.endpoint,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.config.key}", "Content-Type": "application/json"},
            method="POST",
        )
        for attempt in range(2):
            try:
                with self.opener.open(request, timeout=75) as response:
                    data = response.read(2_000_001)
                break
            except HTTPError as error:
                status = error.code
                error.close()
                if attempt == 0 and status in {429, 500, 502, 503, 504}:
                    time.sleep(2)
                    continue
                advice = {
                    400: "检查模型与请求参数",
                    401: "检查 API Key",
                    402: "检查账号余额",
                    403: "检查服务开通状态、Key 权限和地域",
                    404: "检查业务空间与模型是否可用",
                    429: "请求限流，请稍后重试",
                }
                raise ModelError(f"模型 API 返回 HTTP {status}，{advice.get(status, '请稍后重试')}") from None
            except (URLError, OSError, http.client.HTTPException):
                raise ModelError("模型 API 连接失败或超时，请检查网络后重试") from None

        if len(data) > 2_000_000:
            raise ModelError("模型 API 响应过大")
        try:
            response = json.loads(data)
        except (ValueError, RecursionError):
            raise ModelError("模型 API 返回了无效 JSON") from None
        if not isinstance(response, dict) or not response.get("choices"):
            raise ModelError("模型 API 响应缺少 choices")
        return response
