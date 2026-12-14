from __future__ import annotations

import json
import secrets
import threading
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .agent import Agent, Model
from .workspace import Workspace

ASSETS = Path(__file__).with_name("web_assets")
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


class ChatSession:
    def __init__(self, model: Model, workspace: Workspace, model_name: str, max_rounds: int,
                 secret: str = ""):
        self.workspace = workspace
        self.model_name = model_name
        self.max_rounds = max_rounds
        self.secret = secret
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self.agent = Agent(model, workspace, lambda _: None, secret, self._record)
        self.messages: list[dict] = []
        self.tools: list[dict] = []
        self.busy = False
        self.round = 0
        self.result: dict | None = None
        self.revision = 0
        self.workspace_version = 0

    def _redact(self, value: str) -> str:
        return value.replace(self.secret, "[redacted]") if self.secret else value

    def state(self) -> dict:
        with self.lock:
            return {
                "token": self.token, "revision": self.revision, "busy": self.busy,
                "messages": self.messages.copy(), "tools": self.tools.copy(), "result": self.result,
                "model": self.model_name, "workspace": str(self.workspace.root),
                "workspace_name": self.workspace.root.name or str(self.workspace.root),
                "workspace_version": self.workspace_version,
                "allow_run": "run_tests" in self.workspace.handlers,
                "round": self.round, "max_rounds": self.max_rounds,
            }

    def submit(self, message: str, workspace_version: int) -> bool:
        with self.lock:
            if self.busy or workspace_version != self.workspace_version:
                return False
            self.busy = True
            self.tools = []
            self.result = None
            self.round = 0
            self.messages.append({"role": "user", "content": self._redact(message)})
            self.revision += 1
        threading.Thread(target=self._run, args=(message,), daemon=True).start()
        return True

    def reset(self) -> bool:
        with self.lock:
            if self.busy:
                return False
            self._reset()
        return True

    def _reset(self) -> None:
        self.agent.reset()
        self.messages.clear()
        self.tools.clear()
        self.result = None
        self.round = 0
        self.revision += 1

    def change_workspace(self, path: str, allow_run: bool) -> bool:
        root = Path(path)
        if not root.is_absolute():
            raise ValueError("请输入已存在目录的完整路径。")
        workspace = Workspace(root, allow_run)
        with self.lock:
            if self.busy:
                return False
            self.workspace = workspace
            self.agent.workspace = workspace
            self.workspace_version += 1
            self._reset()
        return True

    def browse(self, name: str, arguments: dict) -> dict:
        with self.lock:
            workspace = self.workspace
            version = self.workspace_version
        result = workspace.invoke(name, arguments)
        result["workspace_version"] = version
        if "lines" in result:
            result["lines"] = self._redact(result["lines"])
        return result

    def _record(self, event: dict) -> None:
        with self.lock:
            if event["kind"] == "round":
                self.round = event["round"]
            else:
                self.tools.append(event)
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
            self.messages.append(reply)
            self.result = result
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
                self._json(session.state())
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
                self._error("智能体正在执行任务，或工作区已经切换。请刷新后重试。", HTTPStatus.CONFLICT)
                return
            self._json(session.state(), HTTPStatus.ACCEPTED)

        def log_message(self, format, *args) -> None:
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve(session: ChatSession, port: int, emit) -> None:
    with make_server(session, port) as server:
        emit(f"对话页面 · http://127.0.0.1:{server.server_port}")
        emit(f"工作区 · {session.workspace.root}")
        emit("按 Ctrl+C 关闭。")
        server.serve_forever()
