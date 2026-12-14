from __future__ import annotations

import codecs
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

FILE_LIMIT = 256 * 1024
HIDDEN_NAMES = {"venv", "node_modules", "__pycache__", "credentials", "secrets", "id_rsa", "id_ed25519"}
SECRET_SUFFIXES = {".key", ".pem", ".p12", ".pfx", ".kdbx"}
REPARSE_POINT = 0x400


def _tool(name: str, description: str, required: tuple[str, ...], **properties) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object", "properties": properties,
                "required": list(required), "additionalProperties": False,
            },
        },
    }


PATH = {"type": "string", "description": "Path relative to the workspace; use / as the separator."}
TEXT = {"type": "string"}
LINE = {"type": "integer", "minimum": 1}
TOOLS = [
    _tool("list_files", "List one directory. Use . for the workspace root.", (), path=PATH),
    _tool("read_file", "Read UTF-8 source with one-based inclusive line numbers. Defaults to 80 lines.",
          ("path",), path=PATH, start_line=LINE, end_line=LINE),
    _tool("write_file", "Create a new UTF-8 file; existing files require replace_text.",
          ("path", "content"), path=PATH, content=TEXT),
    _tool("replace_text", "Replace one exact and unique block. Omit display line numbers; use LF.",
          ("path", "old", "new"), path=PATH, old=TEXT, new=TEXT),
    _tool("delete_file", "Delete one regular file using the configured deletion mode. Use only for requested deletions.",
          ("path",), path=PATH),
    _tool("run_tests", "Execute python -m unittest discover -v. Defaults to the workspace root.",
          (), path=PATH),
]


def _hidden(name: str) -> bool:
    lower = name.casefold()
    return lower.startswith(".") or lower in HIDDEN_NAMES or Path(lower).suffix in SECRET_SUFFIXES


def _link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & REPARSE_POINT)


class Workspace:
    def __init__(self, root: Path, allow_run: bool = False, *, permanent_delete: bool = False):
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("工作区必须是目录")
        self.permanent_delete = permanent_delete
        self.handlers = {
            "list_files": self.list_files,
            "read_file": self.read_file,
            "write_file": self.write_file,
            "replace_text": self.replace_text,
            "delete_file": self.delete_file,
        }
        if allow_run:
            self.handlers["run_tests"] = self.run_tests
        self.specs = [tool for tool in TOOLS if tool["function"]["name"] in self.handlers]

    def _path(self, path: str, *, root_allowed: bool = False) -> Path:
        if path == "." and root_allowed:
            return self.root
        if not isinstance(path, str) or not path or len(path) > 512:
            raise ValueError("请输入有效的工作区相对路径")
        path = path.replace("\\", "/")
        if path.startswith("/") or re.search(r'[<>:"|?*\x00-\x1f]', path):
            raise ValueError("请输入有效的工作区相对路径")
        parts = PurePosixPath(path).parts
        if not parts:
            raise ValueError("需要指定文件或目录")
        target = self.root
        for part in parts:
            if (_hidden(part) or part.rstrip(" .") != part or
                    re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])(?:\..*)?", part, re.I)):
                raise ValueError("路径包含受保护或无效的名称")
            target = target / part
            try:
                info = target.lstat()
            except FileNotFoundError:
                continue
            if _link(info):
                raise ValueError("路径包含链接或重解析点")
        resolved = target.resolve()
        if not resolved.is_relative_to(self.root):
            raise ValueError("路径超出工作区")
        if any(_hidden(part) for part in resolved.relative_to(self.root).parts):
            raise ValueError("路径包含受保护的名称")
        return target

    def invoke(self, name: str, arguments: dict) -> dict:
        handler = self.handlers.get(name)
        if handler is None:
            return {"ok": False, "error": "该工具未启用"}
        try:
            return handler(**arguments)
        except (OSError, TypeError, ValueError) as error:
            return {"ok": False, "error": str(error)[:500]}

    def list_files(self, path: str = ".") -> dict:
        target = self._path(path, root_allowed=True)
        entries = []
        for item in sorted(target.iterdir(), key=lambda item: item.name.casefold()):
            if _hidden(item.name):
                continue
            try:
                info = item.lstat()
            except FileNotFoundError:
                continue
            if _link(info):
                continue
            suffix = "/" if stat.S_ISDIR(info.st_mode) else ""
            entries.append(item.name + suffix)
        return {"ok": True, "path": path, "entries": entries[:100], "omitted": max(0, len(entries) - 100)}

    def _read_text(self, target: Path) -> tuple[str, bool, bool]:
        if not target.is_file():
            raise ValueError("需要指定普通文件")
        with target.open("rb") as handle:
            raw = handle.read(FILE_LIMIT + 1)
        if len(raw) > FILE_LIMIT or b"\0" in raw:
            raise ValueError("仅支持 256 KiB 以内的 UTF-8 文本文件")
        text = raw.decode("utf-8-sig")
        crlf = "\r\n" in text and "\n" not in text.replace("\r\n", "")
        return text, raw.startswith(codecs.BOM_UTF8), crlf

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> dict:
        text, _, _ = self._read_text(self._path(path))
        if type(start_line) is not int or start_line < 1:
            raise ValueError("start_line 必须是正整数")
        if end_line is None:
            end_line = start_line + 79
        if type(end_line) is not int or end_line < start_line:
            raise ValueError("end_line 必须大于等于 start_line")

        lines = text.splitlines()
        selection = []
        remaining = 2400
        for number, line in enumerate(lines[start_line - 1:min(end_line, start_line + 99)], start_line):
            if remaining <= 0:
                break
            shown = line[:remaining]
            selection.append(f"{number}: {shown}" + ("…" if shown != line else ""))
            remaining -= len(shown) + 1
        return {
            "ok": True, "path": path, "total_lines": len(lines), "lines": "\n".join(selection),
            "last_line_shown": start_line + len(selection) - 1 if selection else None,
        }

    @staticmethod
    def _save(target: Path, data: bytes, *, create: bool) -> None:
        if len(data) > FILE_LIMIT or b"\0" in data:
            raise ValueError("仅支持 256 KiB 以内的 UTF-8 文本文件")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
            temporary = Path(handle.name)
        try:
            temporary.write_bytes(data)
            if create:
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    raise ValueError("文件已存在，请使用 replace_text") from None
            else:
                temporary.chmod(stat.S_IMODE(target.stat().st_mode))
                temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)

    def write_file(self, path: str, content: str) -> dict:
        if not isinstance(content, str):
            raise ValueError("content 必须是文本")
        target = self._path(path)
        self._save(target, content.encode("utf-8"), create=True)
        return {"ok": True, "path": target.relative_to(self.root).as_posix(), "action": "created"}

    def replace_text(self, path: str, old: str, new: str) -> dict:
        if not isinstance(old, str) or not old or not isinstance(new, str):
            raise ValueError("old 必须是非空文本，new 必须是文本")
        target = self._path(path)
        text, bom, crlf = self._read_text(target)
        if crlf:
            old = old.replace("\r\n", "\n").replace("\n", "\r\n")
            new = new.replace("\r\n", "\n").replace("\n", "\r\n")
        position = text.find(old)
        if position < 0 or text.find(old, position + 1) >= 0:
            raise ValueError("原文本需精确匹配且仅出现一次，请重新读取对应代码")
        updated = text[:position] + new + text[position + len(old):]
        self._save(target, updated.encode("utf-8-sig" if bom else "utf-8"), create=False)
        return {"ok": True, "path": target.relative_to(self.root).as_posix(), "action": "modified"}

    def delete_file(self, path: str) -> dict:
        target = self._path(path)
        if not stat.S_ISREG(target.lstat().st_mode):
            raise ValueError("删除操作需要指定普通文件")
        result = {"ok": True, "path": target.relative_to(self.root).as_posix(), "action": "deleted"}
        if self.permanent_delete:
            target.unlink()
            return {**result, "permanent": True}

        trash = self.root / ".agent-trash"
        trash.mkdir(exist_ok=True)
        info = trash.lstat()
        if _link(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("回收目录无效")
        entry = Path(tempfile.mkdtemp(dir=trash))
        moved = entry / target.name
        try:
            target.rename(moved)
        except OSError:
            entry.rmdir()
            raise
        return {**result, "recovery_path": moved.relative_to(self.root).as_posix()}

    def run_tests(self, path: str = ".") -> dict:
        directory = self._path(path, root_allowed=True)
        if not directory.is_dir():
            raise ValueError("测试起始路径必须是目录")
        command = [sys.executable, "-B", "-s", "-X", "utf8", "-m", "unittest", "discover", "-s", str(directory), "-v"]
        allowed_env = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "SYSTEMDRIVE"}
        environment = {key: value for key, value in os.environ.items() if key.upper() in allowed_env}
        with tempfile.TemporaryFile() as output:
            try:
                result = subprocess.run(
                    command, cwd=self.root, env=environment, stdin=subprocess.DEVNULL,
                    stdout=output, stderr=subprocess.STDOUT, timeout=25, check=False,
                )
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": "执行单元测试超过 25 秒"}
            size = output.tell()
            output.seek(0)
            raw = output.read(4400)
            if size > 4400:
                output.seek(-2200, os.SEEK_END)
                raw = raw[:2200] + b"\n... output clipped ...\n" + output.read(2200)
        report = raw.decode("utf-8", errors="replace")
        no_tests = bool(re.search(r"^Ran 0 tests? in ", report, re.MULTILINE))
        return {
            "ok": result.returncode == 0 and not no_tests, "exit_code": result.returncode,
            "command": "python -m unittest discover -v", "output": report, "no_tests": no_tests,
        }
