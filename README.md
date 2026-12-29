# ACH-agent-link

**让 Codex 和 Antigravity 跨模型配合：一个执行，另一个审查。**

ACH-agent-link 是一个零第三方依赖的本地 Skill / CLI 桥，让本机的 **OpenAI Codex CLI** 和 **Google Antigravity CLI（`agy`）** 互相派发任务、交叉代码审查、管理后台任务、交换本地留言，并可选地只读查看 Antigravity 会话摘要状态。它按需启动，没有常驻服务、监听端口或后台监控。

## 先了解三件事

1. 两端都通过各自的命令行工具工作。安装桌面应用后，仍需确认命令行可用并已登录；调用可能消耗订阅额度或产生费用。
2. 对方 CLI 启动的是独立的新会话，不会继承你当前窗口的记忆。要去追问已有会话，请使用 `--session` 或 `--project` 显式路由。
3. 默认只读：Codex 使用只读沙箱，agy 使用 plan 模式；修改文件必须显式传 `--cwd` 与 `--edit`。

## 环境要求

- Python 3.10 或更高版本（仅使用标准库）
- [Codex CLI](https://developers.openai.com/codex/cli/) 与 [Antigravity CLI](https://antigravity.google/docs/cli/using/)，并在各自工具中完成登录
- macOS 自带的 `python3` 通常是 3.9，需要另装 3.10+（`brew install python@3.12` 或 `uv python install 3.12`），之后用 `python3.12` 运行命令
- 支持 macOS、Windows、Linux

## 安装

**方法一：源码安装。** 克隆或解压源码后，在仓库目录中运行安装器，把 `../my-project` 换成一个已存在的项目目录：

```sh
python3.12 install.py --workspace "../my-project"
cd "../my-project"
python3.12 .agents/skills/agent-link/bin/agent_link.py doctor
```

**方法二：Skill 压缩包安装。** 将 `agent-link-skill-<version>.zip` 解压后的整个 `agent-link` 目录放到两端共同打开的项目的 `.agents/skills/` 下，确认路径为 `.agents/skills/agent-link/SKILL.md`，然后在项目根目录运行：

```sh
python3.12 .agents/skills/agent-link/bin/agent_link.py doctor
```

安装器不会覆盖不同版本的已有安装；文件完全一致时幂等通过。`--check` 可只校验不写入。

## 从一句话开始

装好后，在 Codex 或 Antigravity 里直接用自然语言说话即可（旧会话没识别时可加 `$agent-link` 或 `/agent-link`）：

| 在哪说 | 可以怎么说 |
| --- | --- |
| Codex | 「这个任务你先执行，做完后让反重力的 Gemini Neon 严格审查一遍。」 |
| Codex | 「调用反重力的模型来写这个模块，写完后你帮我做代码审查。」 |
| Codex | 「帮我看看反重力现在在跑什么，刚才那个任务怎么样了？」 |
| Codex | 「接着刚才反重力那个对话，再追问一句……」 |
| 反重力 | 「这个需求你来执行，改完后叫 Codex 帮我 review 一遍。」 |
| 反重力 | 「调用 Codex 来执行这个改动，然后你来审查它的代码。」 |
| 任一端 | 「把这个丢给对面后台跑着，回头我再看结果。」 |
| 任一端 | 「给对面留句话：下次记得核对导出格式。」 / 「看看有没有新留言？」 |

## 常用命令

脚本路径为 `.agents/skills/agent-link/bin/agent_link.py`。

| 命令 | 用途 |
| --- | --- |
| `doctor` | 检查两端可执行文件、参数能力、版本和可选桌面索引，输出 JSON，不消耗额度 |
| `models [agy\|codex]` | 列出本机可用模型 ID（不消耗额度）；Codex 无静态列表，会返回提示 |
| `ask codex\|agy` | 从 UTF-8 stdin 或位置参数接收任务，输出 JSON 任务结果 |
| `ask ... --role ask\|review\|execute` | 切换协作角色；`review` 强制只读，禁止与 `--edit` 同时使用 |
| `ask ... --model ID --effort LEVEL` | 指定模型与推理强度（`none\|low\|medium\|high\|xhigh\|max`） |
| `ask ... --cwd DIR --edit` | 在项目内指定目录执行并允许修改；`--edit` 必须搭配 `--cwd` |
| `ask ... --background --timeout 600` | 后台执行，立即返回 12 位任务 ID |
| `ask ... --session ID [--project ID]` | 只读接续已存在的空闲 Antigravity 会话 |
| `ask ... --allow-argv` | 仅旧版 agy 需要时的显式降级开关（提示正文会出现在进程列表） |
| `list` / `get ID` / `wait ID --seconds 90` / `stop ID` | 查看最近任务、读取结果、等待完成、请求取消 |
| `leave` / `inbox` / `seen ID` | 本地留言：写入、查看未读、标记已读 |
| `desktop [--titles] [--id SESSION] [--watch 秒]` | 只读查看 Antigravity 最近 8 条会话状态 |

`ask` 的退出码：`0` 成功，`2` 取消或超时，`1` 失败。所有输出为 UTF-8 JSON。

## 跨模型执行与审查

- **本端执行，对方审查**：当前窗口先实现并本地验证，再调用 `--role review --cwd <目录>` 让另一端严格只读挑错，返回 `APPROVE / NEEDS_CHANGES` 结论与逐条问题。
- **对方执行，本端审查**：确认用户授权后，调用 `--role execute --cwd <目录> --edit` 让对方落地改动，完成后由本端独立检查真实文件变更和测试结果。
- 同一时间只允许一个写入者；不要两边并发修改同一目录或同一会话。

## 可执行文件发现与配置

环境变量：

- `ACH_LINK_CODEX` / `ACH_LINK_AGY`：指定绝对路径的可执行文件
- `ACH_LINK_HOME`：指定本地状态根目录（必须是绝对路径），默认 `~/.ach-agent-link`
- `ACH_LINK_INDEX`：指定 Antigravity 会话摘要 SQLite 索引路径，默认 `~/.gemini/antigravity/conversation_summaries.db`

搜索顺序：系统 `PATH` 优先，然后查找各平台常见位置（不会隐式搜索当前目录）：

- macOS / Linux：`~/.local/bin`、`~/.antigravity/bin`、`/opt/homebrew/bin`、`/usr/local/bin`、`/usr/bin`、`~/.gemini/bin`、`~/.nvm/versions/node/*/bin`（版本号从新到旧）；Codex 还会查找 `/Applications` 与 `~/Applications` 下 ChatGPT.app / Codex.app 内置的 CLI
- npm 生成的 `#!/usr/bin/env node` 脚本会优先使用同目录的 `node`，否则回退到 PATH 上的 `node`
- Windows：额外查找 `%APPDATA%/npm`、`%LOCALAPPDATA%/Programs/Antigravity/bin`、`%LOCALAPPDATA%/Antigravity/bin`，并支持 Codex 的标准 npm 目录布局，直接用本地 `node.exe` 启动 `codex.js`

## 隐私与卸载

- 状态按工作区路径哈希隔离保存在 `~/.ach-agent-link/<hash>/`，目录权限要求 `0700`，拒绝符号链接；任务元数据、回答和留言以明文保存在本机。
- 提示词通过标准输入传给子进程，不单独归档原文；错误信息只包含受控错误码或非敏感描述。
- 卸载前先结束任务，然后删除项目中的 `.agents/skills/agent-link`；默认保留本地结果和留言。如需彻底清理，可删除对应的 `~/.ach-agent-link/<hash>/` 目录。
- 更多边界说明见 [SECURITY.md](SECURITY.md)。

## 开发与测试

```sh
python3.12 -m unittest discover -s tests -v
python3.12 tools/package.py
```

测试完全离线，使用 `tests/fake_cli.py` 模拟两端命令行，不需要登录或真实模型账号。打包脚本生成确定性的源码包、Skill 包和 `SHA256SUMS` 到 `dist/<version>/`。

## 许可证

MIT，见 [LICENSE](LICENSE)。
