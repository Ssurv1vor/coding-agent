"use strict";

const byId = (id) => document.getElementById(id);
const promptField = byId("prompt");
const conversation = byId("conversation");
const messages = byId("messages");
const composer = byId("composer");
const send = byId("send");
const reset = byId("new-chat");
const errorLine = byId("error");
const toggle = byId("activity-toggle");
const activity = byId("activity");
const openWorkspace = byId("open-workspace");
const workspaceDialog = byId("workspace-dialog");
const fileDialog = byId("file-dialog");
const historyPanel = byId("history-panel");
const historyList = byId("history-list");
const historyToggle = byId("history-toggle");

const toolNames = {
  list_files: "查看目录", read_file: "读取文件", write_file: "创建文件",
  replace_text: "修改文件", delete_file: "删除文件", run_tests: "运行测试",
};
const actionNames = {created: "已新增", modified: "已修改", deleted: "已删除"};
let state = null;
let connected = false;
let posting = false;
let lastMessages = "";
let lastHistory = "";
let folder = ".";
let listingRequest = 0;
let previewRequest = 0;

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function inline(parent, text) {
  for (const part of text.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g)) {
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      parent.append(element("code", part.slice(1, -1)));
    } else if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      parent.append(element("strong", part.slice(2, -2)));
    } else {
      parent.append(document.createTextNode(part));
    }
  }
}

function formatReply(container, text) {
  let code = null;
  let list = null;
  for (const line of text.split("\n")) {
    if (line.trimStart().startsWith("```")) {
      if (code) {
        code = null;
      } else {
        const block = element("pre");
        code = element("code");
        block.append(code);
        container.append(block);
      }
      list = null;
    } else if (code) {
      code.append(document.createTextNode(`${line}\n`));
    } else if (/^\s*[-*] /.test(line)) {
      if (!list) {
        list = element("ul");
        container.append(list);
      }
      const item = element("li");
      inline(item, line.replace(/^\s*[-*] /, ""));
      list.append(item);
    } else {
      list = null;
      const heading = /^#{1,6} (.+)$/.exec(line);
      const paragraph = element(heading ? "h3" : "p");
      inline(paragraph, heading ? heading[1] : line || "\u00a0");
      container.append(paragraph);
    }
  }
}

function renderMessages(items, reopened) {
  const snapshot = JSON.stringify(items);
  if (snapshot === lastMessages) return;
  lastMessages = snapshot;
  const atBottom = conversation.scrollHeight - conversation.scrollTop - conversation.clientHeight < 100;
  messages.hidden = items.length === 0;
  byId("welcome").hidden = items.length !== 0;
  messages.replaceChildren(...items.map((item) => {
    const isUser = item.role === "user";
    const article = element("article", "", `message ${item.role}${item.status === "error" ? " is-error" : ""}`);
    const label = element("p", isUser ? "你" : "智能体", "message-label");
    const body = element("div", isUser ? item.content : "", "message-body");
    if (!isUser) formatReply(body, item.content);
    article.append(label, body);
    return article;
  }));
  if (reopened || atBottom || items.at(-1)?.role === "user") conversation.scrollTop = conversation.scrollHeight;
}

function renderHistory() {
  const items = state.conversations ?? [];
  const snapshot = JSON.stringify([state.conversation_id, items]);
  if (snapshot === lastHistory) return;
  lastHistory = snapshot;
  byId("history-empty").hidden = items.length !== 0;
  historyList.replaceChildren(...items.map((entry) => {
    const item = element("li");
    const button = element("button", "", "history-entry");
    button.type = "button";
    button.dataset.id = entry.id;
    button.title = `${entry.title}\n${entry.workspace}`;
    if (entry.id === state.conversation_id) button.setAttribute("aria-current", "true");
    const workspace = entry.workspace.replace(/[/\\]+$/, "").split(/[/\\]/).at(-1) || entry.workspace;
    button.append(element("span", entry.title, "history-title"), element("span", workspace, "history-workspace"));
    item.append(button);
    return item;
  }));
}

function renderActivity() {
  byId("activity-empty").hidden = state.tools.length !== 0;
  byId("round").textContent = state.round ? `${state.round}${state.round_limit ? ` / ${state.round_limit}` : ""} 轮` : "";
  const toolList = byId("tools");
  const previous = [...toolList.children];
  toolList.replaceChildren(...state.tools.map((tool, index) => {
    const item = element("li", "", tool.ok ? "tool" : "tool failed");
    const title = element("div", "", "tool-title");
    title.append(element("span", toolNames[tool.name] ?? tool.name), element("span", tool.ok ? "完成" : "失败", "tool-status"));
    item.append(title);
    if (tool.detail) item.append(element("div", tool.detail, "tool-detail"));
    if (tool.output) {
      const output = element("details", "", "tool-output");
      output.open = previous[index]?.querySelector("details")?.open ?? false;
      output.append(element("summary", "测试输出"), element("pre", tool.output));
      item.append(output);
    }
    return item;
  }));
  const rows = [];
  if (state.result) {
    const {file_actions: actions, tests_ok: tests, usage} = state.result;
    const changes = Object.entries(actions ?? {});
    for (const [path, action] of changes) rows.push(`${actionNames[action]} ${path}`);
    if (tests !== null) rows.push(tests ? "测试通过" : "测试未通过");
    if (tests === null && changes.length && state.allow_run) rows.push("最近一次文件变更尚未运行测试");
    if (usage) rows.push(`Token · 输入 ${usage.input.toLocaleString()} / 输出 ${usage.output.toLocaleString()}`);
  }
  byId("result").hidden = rows.length === 0;
  byId("result-items").replaceChildren(...rows.map((row) => element("li", row)));
}

function updateControls() {
  promptField.readOnly = state?.workspace_available === false;
  send.disabled = !connected || posting || !!state?.busy || promptField.readOnly || !promptField.value.trim();
  reset.disabled = !connected || posting || !!state?.busy;
  openWorkspace.disabled = reset.disabled;
  historyList.querySelectorAll("button").forEach((button) => { button.disabled = reset.disabled; });
}

function render(data) {
  if (state?.token === data.token && state.revision >= data.revision) return;
  const projectChanged = state?.token !== data.token || state?.workspace_version !== data.workspace_version;
  const completed = (state?.busy && !data.busy) || (data.result && data.messages.length !== state?.messages.length);
  state = data;
  byId("model-name").textContent = state.model;
  byId("workspace-name").textContent = state.workspace_name;
  byId("workspace-path").textContent = state.workspace;
  byId("workspace-path").title = state.workspace;
  const workspaceModes = ["文件管理"];
  if (state.allow_run) workspaceModes.push("已启用测试");
  if (state.permanent_delete) workspaceModes.push("直接删除");
  byId("workspace-mode").textContent = state.workspace_available === false ? "工作区不可用 · 可查看历史" : workspaceModes.join(" · ");
  if (projectChanged) {
    if (fileDialog.open) fileDialog.close();
    setFilesOpen(false);
    loadFolder(".");
  } else if (completed) {
    loadFolder(folder);
  }
  renderMessages(state.messages, projectChanged);
  renderHistory();
  byId("working").hidden = !state.busy;
  byId("working-label").textContent = state.round ? `正在处理 · 第 ${state.round} 轮` : "正在开始任务…";
  renderActivity();
  const storageError = byId("storage-error");
  storageError.textContent = state.save_error ?? "";
  storageError.hidden = !state.save_error;
  updateControls();
}

function showError(message) {
  errorLine.textContent = message;
  errorLine.hidden = !message;
}

async function request(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "请求失败，请重试。");
  return data;
}

async function refresh() {
  try {
    const data = await request("/api/state");
    if (!connected && errorLine.dataset.connection === "true") {
      showError("");
      delete errorLine.dataset.connection;
    }
    connected = true;
    render(data);
  } catch {
    connected = false;
    errorLine.dataset.connection = "true";
    showError("本地服务连接中断。请检查运行智能体的终端。");
  } finally {
    byId("model").classList.toggle("ready", connected);
    updateControls();
    window.setTimeout(refresh, state?.busy ? 400 : 1800);
  }
}

async function post(path, body, reportError = showError) {
  posting = true;
  updateControls();
  reportError("");
  try {
    const data = await request(path, {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Chat-Token": state.token},
      body: JSON.stringify(body),
    });
    render(data);
    return true;
  } catch (error) {
    reportError(error.message);
    return false;
  } finally {
    posting = false;
    updateControls();
  }
}

composer.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (send.disabled) return;
  const text = promptField.value;
  if (new TextEncoder().encode(text.trim()).length > 6500) {
    showError("这条消息超过 6.5 KB，请缩短后发送。");
    return;
  }
  const requestBody = {message: text, workspace_version: state.workspace_version};
  if (await post("/api/chat", requestBody) && promptField.value === text) {
    promptField.value = "";
    updateControls();
  }
  promptField.focus();
});

promptField.addEventListener("input", updateControls);
promptField.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    if (!send.disabled) composer.requestSubmit();
  }
});

reset.addEventListener("click", async () => {
  if (await post("/api/reset", {})) {
    promptField.value = "";
    updateControls();
    promptField.focus();
  }
});

historyList.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-id]");
  if (!button || button.disabled) return;
  if (await post("/api/history", {id: button.dataset.id})) {
    promptField.value = "";
    updateControls();
    setHistoryOpen(false);
    promptField.focus();
  }
});

byId("suggestions").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-prompt]");
  if (!button) return;
  promptField.value = button.dataset.prompt;
  updateControls();
  promptField.focus();
});

function setActivity(open) {
  activity.classList.toggle("open", open);
  toggle.setAttribute("aria-expanded", String(open));
}

toggle.addEventListener("click", () => setActivity(!activity.classList.contains("open")));
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !fileDialog.open && !workspaceDialog.open) {
    setFilesOpen(false);
    setHistoryOpen(false);
  }
  if (event.key === "Escape" && activity.classList.contains("open")) {
    setActivity(false);
    toggle.focus();
  }
});

function setFilesOpen(open) {
  byId("file-browser").classList.toggle("open", open);
  byId("files-toggle").setAttribute("aria-expanded", String(open));
  if (open) setHistoryOpen(false);
}

function setHistoryOpen(open) {
  historyPanel.classList.toggle("open", open);
  historyToggle.setAttribute("aria-expanded", String(open));
  if (open) setFilesOpen(false);
}

historyToggle.addEventListener("click", () => setHistoryOpen(!historyPanel.classList.contains("open")));

async function loadFolder(path) {
  const id = ++listingRequest;
  const status = byId("file-status");
  folder = path;
  byId("file-folder").textContent = path === "." ? "工作区根目录" : path;
  byId("file-folder").title = path;
  byId("parent-folder").hidden = path === ".";
  status.textContent = "读取中…";
  byId("file-list").replaceChildren();
  try {
    const listing = await request(`/api/files?${new URLSearchParams({path})}`);
    if (id !== listingRequest || listing.workspace_version !== state.workspace_version) return;
    const entries = listing.entries.map((name) => ({name: name.replace(/\/$/, ""), directory: name.endsWith("/")}));
    entries.sort((first, second) => Number(second.directory) - Number(first.directory) || first.name.localeCompare(second.name));
    byId("file-list").replaceChildren(...entries.map(({name, directory}) => {
      const item = element("li");
      const button = element("button", "", "file-entry");
      button.type = "button";
      button.title = name;
      const icon = element("span", directory ? "▸" : "·", "file-icon");
      icon.setAttribute("aria-hidden", "true");
      button.append(icon, element("span", name));
      const relative = path === "." ? name : `${path}/${name}`;
      button.addEventListener("click", () => directory ? loadFolder(relative) : openFile(relative));
      item.append(button);
      return item;
    }));
    status.textContent = listing.omitted ? `还有 ${listing.omitted} 项未显示` : entries.length ? "" : "当前目录为空";
  } catch (error) {
    if (id === listingRequest) status.textContent = error.message;
  }
}

async function openFile(path, start = 1) {
  const id = ++previewRequest;
  const next = byId("preview-next");
  byId("preview-title").textContent = path;
  byId("preview-text").textContent = "读取中…";
  byId("preview-range").textContent = "";
  next.hidden = true;
  if (!fileDialog.open) fileDialog.showModal();
  try {
    const file = await request(`/api/file?${new URLSearchParams({path, start})}`);
    if (id !== previewRequest || file.workspace_version !== state.workspace_version) return;
    byId("preview-text").textContent = file.lines || "文件为空";
    byId("preview-range").textContent = file.last_line_shown ? `第 ${start}–${file.last_line_shown} 行 / 共 ${file.total_lines} 行` : "";
    if (file.last_line_shown && file.last_line_shown < file.total_lines) {
      next.onclick = () => openFile(path, file.last_line_shown + 1);
      next.hidden = false;
    }
  } catch (error) {
    if (id === previewRequest) byId("preview-text").textContent = error.message;
  }
}

byId("files-toggle").addEventListener("click", () => setFilesOpen(!byId("file-browser").classList.contains("open")));
byId("reload-files").addEventListener("click", () => loadFolder(folder));
byId("parent-folder").addEventListener("click", () => loadFolder(folder.split("/").slice(0, -1).join("/") || "."));
document.querySelectorAll("[data-close]").forEach((button) => button.addEventListener("click", () => byId(button.dataset.close).close()));

function showWorkspaceError(message) {
  const error = byId("workspace-error");
  error.textContent = message;
  error.hidden = !message;
}

openWorkspace.addEventListener("click", () => {
  byId("workspace-input").value = state.workspace;
  byId("allow-tests").checked = state.allow_run;
  showWorkspaceError("");
  workspaceDialog.showModal();
  byId("workspace-input").select();
});

byId("workspace-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (posting) return;
  const path = byId("workspace-input").value.trim();
  const allowRun = byId("allow-tests").checked;
  if (await post("/api/workspace", {path, allow_run: allowRun}, showWorkspaceError)) {
    workspaceDialog.close();
    promptField.value = "";
    updateControls();
    promptField.focus();
  }
});

refresh();
