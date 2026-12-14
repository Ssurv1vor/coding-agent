编程智能体
GitHub 仓库
https://github.com/Ssurv1vor/coding-agent

运行
在项目目录打开终端。需要 Python 3.10 或以上，无需安装依赖。
没有 .env 时，用 Copy-Item .env.example .env 创建。默认使用 deepseek-flash，填 DEEPSEEK_API_KEY。使用百炼北京区时，设 AGENT_PROVIDER=qwen，填 DASHSCOPE_API_KEY 和 DASHSCOPE_WORKSPACE_ID。

网页对话
python -m coding_agent web
打开 http://127.0.0.1:8765。默认使用固定的 workspace/。在左侧点击「更换」可打开已有项目，也可以用 web --workspace <目录> 启动。左侧可浏览目录和预览文本，右侧显示工具记录。
直接发消息让智能体查询、新建、修改或删除项目文件。删除默认移到工作区的 .agent-trash。要永久删除，在 .env 设 AGENT_DELETE_MODE=permanent，重启后生效。
点击「新对话」可另开会话，点击左侧「历史对话」中的记录可继续聊。重启后会恢复启动工作区最近的对话，其他工作区的历史也可查看。记录保存在本地 .chat-history.sqlite3，由 Git 忽略。
可在切换目录时勾选运行 unittest，或用 --allow-run 启用。测试代码以当前用户权限执行，请选择可信目录。

python -m coding_agent check
python -m coding_agent run --workspace <目录> --allow-run "修复失败的测试"

实现
model.py 调用模型，agent.py 管理工具调用和上下文。每次任务默认最多 50 轮。workspace.py 执行文件操作，web.py 提供本机对话服务，history.py 保存会话。模型接收任务及相关工具输出，.env 由 Git 忽略。
