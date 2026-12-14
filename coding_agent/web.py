from __future__ import annotations

import json
import secrets
import threading
import traceback
from dataclasses import replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .agent import Agent, Model
from .history import Conversation, History, HistoryError
from .workspace import Workspace

ASSETS = Path(__file__).with_name("web_assets")
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


class ChatSession:
    def __init__(self, model: Model, workspace: Workspace, model_name: str, max_rounds: int,
                 history: History, secret: str = ""):
        self.default_workspace = workspace
        self.workspace: Workspace | None = workspace
        self.model_name = model_name
        self.max_rounds = max_rounds
        self.history = history
        self.secret = secret
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self.agent = Agent(model, workspace, lambda _: None, secret, self._record)
        self.busy = False
        self.revision = 0
        self.workspace_version = 0
        self.save_error = ""
        allow_run = "run_tests" in workspace.handlers
        chat = history.latest(str(workspace.root), allow_run) or Conversation(str(workspace.root), allow_run)
        self._activate(chat, workspace)

    def _redact(self, value: str) -> str:
        return value.replace(self.secret, "[redacted]") if self.secret else value

    def state(self) -> dict:
        with self.lock:
            return {
                "token": self.token, "revision": self.revision, "busy": self.busy,
                "messages": self.chat.messages.copy(), "tools": self.chat.tools.copy(), "result": self.chat.result,
                "conversation_id": self.chat.id, "conversations": self.history.list(), "save_error": self.save_error,
                "model": self.model_name, "workspace": self.chat.workspace,
                "workspace_name": Path(self.chat.workspace).name or self.chat.workspace,
                "workspace_available": self.workspace is not None,
                "workspace_version": self.workspace_version,
                "allow_run": self.chat.allow_run,
                "permanent_delete": self.default_workspace.permanent_delete,
                "round": self.chat.round, "round_limit": self.chat.round_limit, "max_rounds": self.max_rounds,
            }

    def submit(self, message: str, workspace_version: int) -> bool:
        with self.lock:
            if self.busy or self.workspace is None or workspace_version != self.workspace_version:
                return False
            user = {"role": "user", "content": self._redact(message)}
            pending = replace(self.chat, messages=[*self.chat.messages, user], tools=[], result=None,
                              round=0, round_limit=self.max_rounds)
            if not self.history.save(pending):
                return False
            self.chat = pending
            self.busy = True
            self.save_error = ""
            self.revision += 1
        threading.Thread(target=self._run, args=(message,), daemon=True).start()
        return True

    def reset(self) -> bool:
        with self.lock:
            if self.busy:
                return False
            workspace = self.workspace or self.default_workspace
            self._activate(Conversation(str(workspace.root), "run_tests" in workspace.handlers), workspace)
        return True

    def _activate(self, chat: Conversation, workspace: Workspace | None) -> None:
        if chat.messages and chat.messages[-1]["role"] == "user":
            notice = {"role": "assistant", "content": "上一条任务没有保存回复。可以先检查工作区，再继续对话。"}
            chat = replace(chat, messages=[*chat.messages, notice], context=[*chat.context, [chat.messages[-1]], [notice]])
        self.chat = chat
        self.workspace = workspace
        if workspace is not None:
            self.agent.workspace = workspace
        self.agent.history = chat.context.copy()
        self.save_error = ""
        self.workspace_version += 1
        self.revision += 1

    def open_history(self, conversation_id: str) -> bool:
        with self.lock:
            if self.busy:
                return False
            chat = self.history.load(conversation_id)
            if chat is None:
                raise ValueError("这条历史对话不存在。")
            try:
                workspace = Workspace(Path(chat.workspace), chat.allow_run,
                                      permanent_delete=self.default_workspace.permanent_delete)
            except (OSError, ValueError):
                workspace = None
            self._activate(chat, workspace)
        return True

    def change_workspace(self, path: str, allow_run: bool) -> bool:
        root = Path(path)
        if not root.is_absolute():
            raise ValueError("请输入已存在目录的完整路径。")
        workspace = Workspace(root, allow_run, permanent_delete=self.default_workspace.permanent_delete)
        with self.lock:
            if self.busy:
                return False
            self._activate(Conversation(str(workspace.root), allow_run), workspace)
        return True

    def browse(self, name: str, arguments: dict) -> dict:
        with self.lock:
            workspace = self.workspace
            version = self.workspace_version
        if workspace is None:
            return {"ok": False, "error": "历史对话的工作区已无法访问。", "workspace_version": version}
        result = workspace.invoke(name, arguments)
        result["workspace_version"] = version
        if "lines" in result:
            result["lines"] = self._redact(result["lines"])
        return result

    def _record(self, event: dict) -> None:
        with self.lock:
            if event["kind"] == "round":
                self.chat.round = event["round"]
            else:
                self.chat.tools.append(event)
            self.revision += 1

    def _run(self, message: str) -> None:
        result = None
        try:
            outcome = self.agent.run(message, self.max_rounds)
            reply = {"role": "assistant", "content": outcome.summary, "status": outcome.status}
            result = {
                "file_actions": outcome.file_actions, "tests_ok": outcome.tests_ok,
                "usage": {"input": outcome.input_tokens, "output": outcome.output_tokens} if outcome.usage_rounds else None,
            }
        except (OSError, ValueError) as error:
            reply = {"role": "assistant", "status": "error", "content": self._redact(str(error))}
        except Exception:
            traceback.print_exc()
            reply = {"role": "assistant", "status": "error", "content": "执行中断，请查看启动页面的终端。"}
        with self.lock:
            context = json.loads(self._redact(json.dumps(self.agent.history, ensure_ascii=False)))
            finished = replace(self.chat, messages=[*self.chat.messages, reply], context=context, result=result)
            try:
                if not self.history.save(finished):
                    self.save_error = "历史记录已在另一个服务中更新。重新打开这条历史对话可查看保存版本。"
            except HistoryError as error:
                self.save_error = f"回复暂未保存。{error}"
            self.chat = finished
            self.busy = False
            self.revision += 1


def make_server(session: ChatSession, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            self.request.settimeout(10)
            super().setup()

        def _host(self) -> bool:
            return self.headers.get("Host") in {
                f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}",
            }

        def _respond(self, data: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            try:
                self.wfile.write(data)
            except ConnectionError:
                pass

        def _json(self, data: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
            self._respond(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

        def _error(self, detail: str, status: HTTPStatus) -> None:
            self._json({"error": detail}, status)

        def do_GET(self) -> None:
            if not self._host():
                self._error("请从本机地址打开页面。", HTTPStatus.FORBIDDEN)
            elif self.path == "/api/state":
                try:
                    self._json(session.state())
                except HistoryError as error:
                    self._error(str(error), HTTPStatus.INTERNAL_SERVER_ERROR)
            elif self.path in PAGES:
                name, content_type = PAGES[self.path]
                self._respond((ASSETS / name).read_bytes(), content_type)
            else:
                self._browse()

        def _browse(self) -> None:
            try:
                url = urlsplit(self.path)
                query = parse_qs(url.query, max_num_fields=4)
                path = query.get("path", ["."])[0]
                if url.path == "/api/files":
                    result = session.browse("list_files", {"path": path})
                elif url.path == "/api/file":
                    start_line = int(query.get("start", ["1"])[0])
                    result = session.browse("read_file", {"path": path, "start_line": start_line})
                else:
                    self._error("页面不存在。", HTTPStatus.NOT_FOUND)
                    return
            except ValueError:
                self._error("文件请求参数有误。", HTTPStatus.BAD_REQUEST)
                return
            self._json(result, HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_REQUEST)

        def _read_object(self) -> dict:
            count = int(self.headers.get("Content-Length", "0"))
            if not 0 < count <= 12_000 or self.headers.get_content_type() != "application/json":
                raise ValueError
            data = json.loads(self.rfile.read(count))
            if not isinstance(data, dict):
                raise ValueError
            return data

        def do_POST(self) -> None:
            try:
                self._post()
            except HistoryError as error:
                self._error(str(error), HTTPStatus.INTERNAL_SERVER_ERROR)

        def _post(self) -> None:
            if (not self._host() or self.headers.get("Origin") != f"http://{self.headers.get('Host')}" or
                    not secrets.compare_digest(self.headers.get("X-Chat-Token", "").encode("utf-8"), session.token.encode())):
                self._error("会话校验失败，请刷新本地页面。", HTTPStatus.FORBIDDEN)
                return
            if self.path == "/api/reset":
                accepted = session.reset()
            elif self.path == "/api/chat":
                try:
                    data = self._read_object()
                    message = data.get("message")
                    version = data.get("workspace_version")
                    if type(version) is not int or not isinstance(message, str) or not message.strip() or len(message.encode("utf-8")) > 6500:
                        raise ValueError
                except (ValueError, TimeoutError, RecursionError):
                    self._error("请输入消息，长度需在 6.5 KB 以内。", HTTPStatus.BAD_REQUEST)
                    return
                accepted = session.submit(message.strip(), version)
            elif self.path == "/api/history":
                try:
                    conversation_id = self._read_object().get("id")
                    if not isinstance(conversation_id, str) or not 0 < len(conversation_id) <= 64:
                        raise ValueError("历史对话编号无效。")
                    accepted = session.open_history(conversation_id)
                except (ValueError, RecursionError) as error:
                    self._error(str(error) or "无法打开历史对话。", HTTPStatus.BAD_REQUEST)
                    return
            elif self.path == "/api/workspace":
                try:
                    data = self._read_object()
                    path = data.get("path")
                    allow_run = data.get("allow_run", False)
                    if not isinstance(path, str) or not 0 < len(path) <= 1024 or type(allow_run) is not bool:
                        raise ValueError("请输入有效的项目目录和测试设置。")
                    accepted = session.change_workspace(path.strip(), allow_run)
                except (OSError, ValueError, RecursionError):
                    self._error("无法打开工作区。请输入本机已存在且可访问的目录。", HTTPStatus.BAD_REQUEST)
                    return
            else:
                self._error("请求地址不存在。", HTTPStatus.NOT_FOUND)
                return
            if not accepted:
                self._error("智能体正在执行任务，或当前对话已变化。请重新打开对话后重试。", HTTPStatus.CONFLICT)
                return
            self._json(session.state(), HTTPStatus.ACCEPTED)

        def log_message(self, format, *args) -> None:
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve(session: ChatSession, port: int, emit) -> None:
    with make_server(session, port) as server:
        emit(f"对话页面 · http://127.0.0.1:{server.server_port}")
        emit(f"工作区 · {session.chat.workspace}")
        emit("按 Ctrl+C 关闭。")
        server.serve_forever()
