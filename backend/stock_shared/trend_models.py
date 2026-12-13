"""Independent research model profiles. Credentials never enter jobs or event logs."""
import json
import os
from pathlib import Path
import tempfile
from threading import RLock
from typing import Literal
from urllib.parse import urlsplit

from fastapi import HTTPException
from openai import AsyncOpenAI
from pydantic import Field, field_validator, model_validator

from app import secrets_store
from app.config import settings
from app.services import ai_provider
from .trend_contract import Strict

Mode = Literal["normal", "deep"]
LOCK = RLock()
LABELS = {"normal": "普通推理", "deep": "深度研究"}


class Profile(Strict):
    base_url: str = Field(max_length=500)
    model: str = Field(max_length=120)
    protocol: Literal["compatible", "deepseek"] = "compatible"
    thinking: Literal["default", "disabled", "enabled"] = "default"
    reasoning_effort: Literal["default", "low", "medium", "high", "max"] = "default"
    key_source: Literal["shared", "independent"] = "shared"
    max_output_tokens: int = Field(default=4096, ge=512, le=32768)
    context_window: int = Field(default=131072, ge=4096, le=2000000)

    @field_validator("base_url")
    @classmethod
    def valid_url(cls, value):
        value = value.strip()
        if not value:
            return ""
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("接口地址须为 HTTP(S) 地址，不能携带账号、密钥、查询参数或片段")
        _ = parsed.port
        return ai_provider.normalize_openai_base_url(value)

    @field_validator("model")
    @classmethod
    def clean_model(cls, value):
        return value.strip()

    @model_validator(mode="after")
    def compatible_options(self):
        if self.max_output_tokens >= self.context_window:
            raise ValueError("上下文窗口必须大于输出预算")
        if self.protocol != "deepseek" and self.thinking != "default":
            raise ValueError("兼容协议请使用模型默认思考模式；显式开关仅用于 DeepSeek 协议")
        if self.protocol == "deepseek" and self.reasoning_effort == "medium":
            raise ValueError("DeepSeek 请使用 low、high 或 max 推理强度")
        return self


class Update(Strict):
    config: Profile
    expected_revision: int = Field(ge=0)
    api_key: str | None = Field(default=None, max_length=2000, repr=False)
    clear_api_key: bool = False


def _path():
    return settings.data_dir / "user_data" / "research_models.json"


def _read():
    path = _path()
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("研究模型配置文件格式错误")
    return value


def defaults(mode: Mode):
    base = secrets_store.get_ai_config("ai_base_url", settings.ai_base_url)
    official = urlsplit(base).hostname == "api.deepseek.com"
    # The existing DeepSeek connection supports both explicit modes; other providers
    # require an explicit deep profile instead of silently labelling a normal model deep.
    model = ai_provider.current_ai_model() if mode == "normal" or official else ""
    if ai_provider.is_codex_cli_provider():
        model = ""
    return Profile(base_url=base, model=model,
        protocol="deepseek" if official else "compatible",
        thinking=("disabled" if mode == "normal" else "enabled") if official else "default",
        reasoning_effort="high" if official and mode == "deep" else "default",
        max_output_tokens=8192 if mode == "deep" else 4096,
        context_window=max(16384, ai_provider.current_ai_context_window())).model_dump()


def origin(url):
    p = urlsplit(url)
    return p.scheme, p.hostname, p.port or (443 if p.scheme == "https" else 80)


def _resolve(mode):
    saved = _read().get(mode, {})
    config = Profile.model_validate(saved.get("config", defaults(mode))).model_dump()
    key = saved.get("api_key", "") if config["key_source"] == "independent" else ""
    issue = ""
    if config["key_source"] == "shared":
        shared_base = secrets_store.get_ai_config("ai_base_url", settings.ai_base_url)
        if origin(config["base_url"]) != origin(shared_base):
            issue = "该接口与通用模型不是同一服务，请配置独立密钥"
        else:
            key = secrets_store.get_ai_key()
    if not config["base_url"] or not config["model"]:
        issue = "请填写接口地址和模型名称"
    elif not key and not issue:
        issue = "请配置可用的模型密钥"
    return config, key, saved.get("revision", 0), issue


def public(mode: Mode):
    with LOCK:
        config, key, revision, issue = _resolve(mode)
        saved = _read().get(mode, {})
        return {"mode": mode, "label": LABELS[mode], "config": config, "revision": revision,
                "configured": not bool(issue), "issue": issue, "inherited": not bool(saved),
                "has_independent_key": bool(saved.get("api_key")), "api_key_masked": secrets_store.mask(key)}


def save(mode: Mode, body: Update):
    with LOCK:
        all_profiles = _read()
        previous = all_profiles.get(mode, {})
        if previous.get("revision", 0) != body.expected_revision:
            raise HTTPException(409, "配置已被更新，请重新加载后再保存")
        config = body.config.model_dump()
        if config["key_source"] == "shared" and origin(config["base_url"]) != origin(secrets_store.get_ai_config("ai_base_url", settings.ai_base_url)):
            raise HTTPException(422, "不同接口不能复用通用模型密钥，请改为独立密钥")
        key = "" if body.clear_api_key else previous.get("api_key", "")
        if body.api_key and body.api_key.strip():
            key = body.api_key.strip()
        all_profiles[mode] = {"config": config, "api_key": key, "revision": previous.get("revision", 0)+1}
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".research-models-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(all_profiles, file, ensure_ascii=False, indent=2)
                file.flush()
                os.fsync(file.fileno())
            os.chmod(name, 0o600)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
        return public(mode)


def identity(mode: Mode):
    with LOCK:
        config, _, revision, issue = _resolve(mode)
        if issue:
            raise ValueError(f"{LABELS[mode]}：{issue}")
        return {"role": mode, "provider": "openai_compat", "revision": revision, **config}


async def completion(messages, bound, tools, *, test=False):
    with LOCK:
        if identity(bound["role"]) != bound:
            raise ValueError("本任务绑定的模型配置已变更，请新建研究；任务不会自动更换模型")
        config, key, _, issue = _resolve(bound["role"])
        if issue:
            raise ValueError(issue)
    budget = min(config["max_output_tokens"], 1024) if test else config["max_output_tokens"]
    # Include tool schemas and opaque reasoning replay in the budget estimate.
    text = json.dumps([messages, tools], ensure_ascii=False)
    estimate = ai_provider._estimate_input_tokens([{"role": "user", "content": text}])
    if estimate + budget > config["context_window"]:
        raise ValueError("研究上下文超过该模型的配置窗口，请增大上下文窗口或缩小研究范围")
    kwargs = {"model": config["model"], "messages": messages, "tools": tools, "tool_choice": "auto", "max_tokens": budget}
    if config["protocol"] == "deepseek" and config["thinking"] != "default":
        kwargs["extra_body"] = {"thinking": {"type": config["thinking"]}}
    if config["reasoning_effort"] != "default" and config["thinking"] != "disabled":
        kwargs["reasoning_effort"] = config["reasoning_effort"]
    async with AsyncOpenAI(api_key=key, base_url=config["base_url"], timeout=150 if bound["role"] == "deep" else 100,
                           max_retries=0, default_headers={"User-Agent": secrets_store.get_ai_config("ai_user_agent", settings.ai_user_agent)}) as client:
        return await client.chat.completions.create(**kwargs)


async def test_connection(mode: Mode):
    bound = identity(mode)
    tool = {"type": "function", "function": {"name": "connection_check", "description": "Confirm the model tool connection", "parameters": {
        "type": "object", "properties": {"result": {"type": "string", "enum": ["ok"]}}, "required": ["result"], "additionalProperties": False}}}
    response = await completion([{"role": "user", "content": "Call connection_check with result ok now. Do not explain."}], bound, [tool], test=True)
    calls = response.choices[0].message.tool_calls if response.choices else []
    valid = any(c.function.name == "connection_check" and json.loads(c.function.arguments) == {"result": "ok"} for c in calls or [])
    if not valid:
        raise ValueError("模型已响应，但未完成工具调用验证；请检查模型是否支持工具协议")
    return {"ok": True, "mode": mode, "model": bound["model"], "usage": response.usage.model_dump() if response.usage else None}
