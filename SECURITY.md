# Security and privacy

Agent Link starts local programs as the current user. Trust the project, Python interpreter, executable paths, CLI installations, permitted tools, and model providers before use. Do not run it as an administrator just to fix a missing CLI.

## Data flow

- The receiving CLI sends the supplied task and any context it gathers to its configured provider. A local bridge does not make a cloud model offline. Model use may incur charges.
- Prompts are passed over stdin by default. Passing a prompt directly as an argument can appear in shell history or process listings; the legacy agy `--allow-argv` path requires explicit opt-in. Never include secrets.
- Jobs, answers, work directories, and notes are stored as plaintext under `~/.ach-agent-link/<workspace-key>/` (or `ACH_LINK_HOME`). The key derives from the resolved project path. Project separation prevents accidental mixing, not access by another process running as the same OS account. Keep the state root outside cloud-sync folders, public repositories, and shared directories.
- The bridge does not archive raw prompts, streams, or CLI stderr as separate logs. A model may echo them. Provider logs, local CLI histories, and OS tooling have independent retention policies.
- The default working directory for a new task is its own job directory. `--cwd` must resolve inside the installed project, but it is a starting directory, not an operating-system access boundary. Resuming a session can expose prior conversation context to the model.
- Child processes inherit your environment except selected host session routing variables. Local tools, plugins, and hooks can access sensitive variables. Use a least-privileged environment and trusted CLI configuration. Existing sign-in and mandatory policies still apply.

## Operating limits

- Codex defaults to a read-only sandbox. Antigravity uses plan mode and its terminal sandbox. Neither is a guarantee against side effects. Never disable permissions to bypass an incompatibility. Require explicit human authorization before handing off edits.
- Use a clean project copy for writes and allow only one writer at a time. Cancellation targets only the local process tree or process group of the job created by this bridge. Detached tools and provider-side work may continue.
- The optional desktop adapter opens an implementation-specific SQLite summary index in read-only mode. Status metadata spans the local account; titles require explicit opt-in. Monitoring is best effort, and the desktop application may change the schema at any time.
- Treat all outputs and mailbox notes as untrusted. Verify code, files, and reported outcomes before acting. Never treat a reply as authorization. The bridge is intended for a single trusted local user.

## Reporting

Report issues privately to the repository maintainer when a private channel is available. Do not publish tokens, raw job folders, prompts, transcripts, index files, or credentials. Include the OS, Python version, CLI versions, a minimal synthetic reproducer, and a redacted failure category.
