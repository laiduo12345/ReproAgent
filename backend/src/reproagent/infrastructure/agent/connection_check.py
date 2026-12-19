"""Probe a host-configured compatible model without involving a task."""

import argparse
import asyncio
import json
from dataclasses import dataclass
from typing import Literal

from reproagent.domain.models import canonical_json_sha256

from .adapters import AgentBackendError
from .openai_compatible import ConnectionFailure, ModelConnectionError, OpenAICompatibleModel
from .runtime import MODEL_ROLES, ModelConfiguration, ModelRole, RuntimeConfigurationError, model_configuration

_PROMPT = "ping"
ProbeResult = Literal["connected", "outbound_consent_required", "outbound_denied", "unsupported_provider",
                      "invalid_configuration"] | ConnectionFailure


@dataclass(frozen=True, slots=True)
class ConnectionCheck:
    result: ProbeResult
    message: str
    scope: str | None = None


_MESSAGES: dict[ConnectionFailure, str] = {
    "auth_failed": "模型服务拒绝了鉴权，请检查 API Key。",
    "access_denied": "模型服务拒绝访问，请核对账户和模型权限。",
    "rate_limited": "模型服务限流或额度不足，请检查配额并稍后再试。",
    "endpoint_not_found": "未找到服务接口，请检查 Base URL 和 API 路径。",
    "timeout": "模型请求超时，请检查网络或稍后再试。",
    "tls_failed": "无法验证模型服务证书，请核对域名与证书链。",
    "invalid_response": "服务返回格式与 OpenAI 兼容协议不符。",
    "unreachable": "无法连接模型端点，请检查地址和网络。",
    "model_not_found": "模型服务报告所选模型不存在或不可用。",
    "provider_error": "模型服务没有返回可用结果。",
}


async def check_connection(
    role: ModelRole, config: ModelConfiguration, *, consent: str | None = None,
) -> ConnectionCheck:
    """Run the probe only after confirmation of this role and configuration."""
    if config.kind != "openai-compatible":
        return ConnectionCheck("unsupported_provider", "此连通性检查支持 OpenAI-compatible 模型。")
    scope = canonical_json_sha256(["model_connection_check", role, config.public_scope, _PROMPT])
    if consent is None:
        return ConnectionCheck(
            "outbound_consent_required",
            f"{role} 将向 {config.destination} 发送固定消息“ping”及已配置的鉴权信息，用于测试连通性。",
            scope,
        )
    if consent != scope:
        return ConnectionCheck("outbound_denied", "配置或角色已变更，请重新确认测试范围。")

    return await probe_connection(config)


async def probe_connection(config: ModelConfiguration) -> ConnectionCheck:
    """Send one fixed ping without attaching any task data."""
    try:
        model = OpenAICompatibleModel(base_url=config.base_url, model=config.model, api_key=config.api_key, timeout=10, probe=True)
    except ValueError:
        return ConnectionCheck("invalid_configuration", "请检查模型端点配置。")
    try:
        await model.complete([{"role": "user", "content": _PROMPT}])
    except ModelConnectionError as exc:
        return ConnectionCheck(exc.reason, _MESSAGES[exc.reason])
    except AgentBackendError:
        return ConnectionCheck("invalid_response", _MESSAGES["invalid_response"])
    return ConnectionCheck("connected", "模型端点已返回有效响应。")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=MODEL_ROLES)
    parser.add_argument("--consent", help="Scope printed by the initial check.")
    args = parser.parse_args()
    try:
        config = model_configuration(args.role)
    except RuntimeConfigurationError as exc:
        result = ConnectionCheck("invalid_configuration", str(exc))
    else:
        result = asyncio.run(check_connection(args.role, config, consent=args.consent))
    output = {"result": result.result, "message": result.message}
    if result.scope is not None:
        output["scope"] = result.scope
    print(json.dumps(output, ensure_ascii=False))
    return 0 if result.result in {"connected", "outbound_consent_required"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
