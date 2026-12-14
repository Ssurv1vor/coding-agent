from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .agent import DEFAULT_MAX_ROUNDS, MAX_MODEL_ROUNDS, Agent, Outcome
from .model import ChatClient, ModelConfig, ModelError, load_settings
from .workspace import Workspace

PROJECT = Path(__file__).resolve().parents[1]


def _emit(message: str) -> None:
    print(message, flush=True)


def _options() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="使用模型工具调用在本地完成小型 Python 编程任务。")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="在指定工作区执行任务")
    run.add_argument("task", help="任务描述")
    run.add_argument("--workspace", type=Path, required=True, help="允许读取和修改的目录")
    run.add_argument("--allow-run", action="store_true", help="允许在工作区运行 unittest")
    check = commands.add_parser("check", help="发出短请求，检查模型连接和 Key")
    web = commands.add_parser("web", help="启动本地对话页面")
    web.add_argument("--workspace", type=Path, help="真实项目目录，默认使用本项目的 workspace/ 目录")
    web.add_argument("--allow-run", action="store_true", help="允许在指定的工作区运行 unittest")
    web.add_argument("--port", type=int, default=8765, help="本地网页端口，默认 8765")
    for command in (run, check, web):
        command.add_argument("--provider", choices=("deepseek", "qwen"), help="覆盖 .env 的模型服务商")
    for command in (run, web):
        command.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS,
                             choices=range(1, MAX_MODEL_ROUNDS + 1), metavar=f"1..{MAX_MODEL_ROUNDS}",
                             help=f"默认任务轮次上限（默认 {DEFAULT_MAX_ROUNDS}）")
    return parser.parse_args()


def _print_outcome(outcome: Outcome) -> None:
    _emit("\n[总结] " + outcome.summary)
    if outcome.changed_files:
        _emit("改动文件 · " + ", ".join(sorted(outcome.changed_files)))
    if outcome.tests_ok is not None:
        _emit("最后一次测试 · " + ("通过" if outcome.tests_ok else "未通过"))
    elif outcome.changed_files:
        _emit("测试状态 · 最近一次修改尚未验证")
    if outcome.usage_rounds:
        _emit(f"用量 · 输入 {outcome.input_tokens} / 输出 {outcome.output_tokens} tokens"
              f"（{outcome.usage_rounds}/{outcome.rounds} 轮有用量数据）")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    args = _options()
    try:
        settings = load_settings(PROJECT / ".env")
        config = ModelConfig.from_settings(settings, args.provider)
        client = ChatClient(config)
        _emit(f"[模型] {config.provider} / {config.model}")
        if args.command == "check":
            client.complete([{"role": "user", "content": "Reply with OK."}])
            _emit("模型 API 连接成功。")
            return 0
        delete_mode = settings.get("AGENT_DELETE_MODE", "recover").lower()
        if delete_mode not in {"recover", "permanent"}:
            raise ValueError("AGENT_DELETE_MODE 只接受 recover 或 permanent")
        permanent_delete = delete_mode == "permanent"
        if args.command == "web":
            from .history import History
            from .web import ChatSession, serve

            if not 1 <= args.port <= 65535:
                raise ValueError("端口必须在 1 至 65535 之间")
            root = args.workspace
            if root is None:
                root = PROJECT / "workspace"
                root.mkdir(exist_ok=True)
            workspace = Workspace(root, allow_run=args.allow_run, permanent_delete=permanent_delete)
            history = History(PROJECT / ".chat-history.sqlite3")
            session = ChatSession(client, workspace, config.model, args.max_rounds, history, secret=config.key)
            serve(session, args.port, _emit)
            return 0

        workspace = Workspace(args.workspace, args.allow_run, permanent_delete=permanent_delete)
        outcome = Agent(client, workspace, _emit, config.key).run(args.task, args.max_rounds)
        _print_outcome(outcome)
        return 0 if outcome.status == "finished" and outcome.tests_ok is not False else 2
    except (ModelError, OSError, ValueError) as error:
        print(f"错误 · {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已停止。请检查停止前产生的文件改动。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
