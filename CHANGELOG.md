# Changelog

## 1.0.0 - 2026-12-29

- Initial independent release of ACH-agent-link: a zero-dependency Python skill/CLI bridge between OpenAI Codex CLI and Google Antigravity CLI.
- Bidirectional task handoff with `--role ask|review|execute`, explicit `--model` and `--effort` routing, read-only review enforcement, and scoped write execution requiring `--cwd` and `--edit`.
- Durable per-workspace job store with foreground and background execution, heartbeats, bounded waits, cancellation, and structured failure classification.
- Local notes (`leave`, `inbox`, `seen`) and optional read-only Antigravity desktop conversation summaries with idle-session verification for `--session` routing.
- Platform-aware executable discovery for macOS, Windows, and Linux, including `~/.gemini/bin`, nvm bins, Homebrew, ChatGPT.app / Codex.app bundled Codex, and npm node shims.
- Workspace-scoped private state directories, atomic JSON writes, exclusive edit and session locks, recursion protection, and deterministic skill/source packaging.
- Offline unittest suite using fake CLIs with no network, login, or model billing requirements.
