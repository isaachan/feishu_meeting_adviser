#!/usr/bin/env python3
"""One disposable Bot LLM probe; reads exported env, needs only Python stdlib.

Usage: python3 scripts/probe-bot-llm.py
Exit codes: 0 = passed, 1 = request/routing failed, 2 = invalid configuration.
This sends one real model request (provider charges may apply), with no Bot actions.
"""

import os
import socket
import ssl
import sys
import time
from pathlib import Path
from urllib import error, request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot" / "src"))
from bot.model import DirectModel, ModelUnavailable


class DiagnosticOpener:
    """Keep useful transport diagnostics without logging headers or response bodies."""

    def __init__(self):
        self.opener = request.build_opener()
        self.failure = ""

    def open(self, req, *, timeout):
        try:
            return self.opener.open(req, timeout=timeout)
        except error.HTTPError as exc:
            hints = {
                400: "检查模型是否支持 tools、temperature 和 max_tokens 参数。",
                401: "检查 BOT_LLM_API_KEY 是否正确、有效。",
                403: "检查 API key 的模型访问权限或供应商访问限制。",
                404: "检查 BOT_LLM_BASE_URL 的 API 根路径及 BOT_LLM_MODEL。",
                429: "检查额度或限流状态。",
            }
            self.failure = f"HTTP {exc.code}：" + hints.get(
                exc.code, "检查模型服务状态及供应商日志。"
            )
            exc.close()
            raise
        except (error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                self.failure = "请求超时；检查网络、代理或模型响应速度。"
            elif isinstance(reason, ssl.SSLError):
                self.failure = "TLS 连接失败；检查证书、代理和 API 地址。"
            else:
                self.failure = "连接失败；检查 API 地址、DNS、网络和代理设置。"
            raise


def main():
    names = ("BOT_LLM_BASE_URL", "BOT_LLM_MODEL", "BOT_LLM_API_KEY")
    missing = [name for name in names if not os.environ.get(name, "").strip()]
    if missing:
        print("FAIL：缺少环境变量 " + ", ".join(missing), file=sys.stderr)
        print(
            "请先 export，或用 set -a; source <配置文件>; set +a 加载。",
            file=sys.stderr,
        )
        return 2

    opener = DiagnosticOpener()
    try:
        model = DirectModel(
            *(os.environ[name] for name in names),
            prompt_path=os.environ.get("BOT_PROMPT_FILE") or None,
            opener=opener,
        )
    except (ValueError, OSError):
        print(
            "FAIL：配置无效。BASE_URL 需为 HTTPS API 根路径（本机测试可用 HTTP），"
            "客户端会追加 /chat/completions；如设置 BOT_PROMPT_FILE，请检查文件可读。",
            file=sys.stderr,
        )
        return 2

    print("正在使用 Bot 实际客户端和提示词探测（超时 15 秒）……", flush=True)
    started = time.monotonic()
    try:
        intent = model.plan("请列出近期会议。", [], None, now=time.time())
    except (ModelUnavailable, AttributeError):
        print(
            "FAIL："
            + (
                opener.failure
                or "响应无法通过 Bot 意图协议校验；检查模型的工具调用/JSON 输出。"
            ),
            file=sys.stderr,
        )
        return 1
    if intent.action != "meetings":
        print(
            f"FAIL：请求成功，但预期意图为 meetings，实际为 {intent.action}。",
            file=sys.stderr,
        )
        return 1
    print(
        f"PASS：连通性、鉴权、模型和 Bot 意图输出均通过（{time.monotonic() - started:.1f}s）。"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
