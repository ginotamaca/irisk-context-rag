# irisk-context-rag

Python RAG tool that gives AI coding agents, and Business Analysts through a web UI, evidence from approved documents. It returns evidence; the agent or reader reasons and answers, so this tool never calls an LLM.

Current work follows `docs/future-implementation-plan.md` (F1 to F9), from `docs/future-task.txt`: read it before starting a milestone. `docs/rag-implementation-plan.md`, from `docs/task.txt`, stays the record of the core built in M1 to M9a, and its rules hold unless the future plan changes them.

## Rules

1. **One prompt, one milestone.** Implement one milestone, test it, update the plan, summarize the result and stop. Never continue automatically.
2. **Explain before changing the machine.** Before running a command that installs, downloads or starts something, say what it does, where it writes and how to undo it. Gino is not experienced with Python.
3. **Ask before starting or stopping the service.** An agent may recommend `irisk-rag start`, `irisk-rag serve` (which starts Qdrant if it isn't running) or `irisk-rag stop`, but must explain the command and get Gino's approval first. Automated tests use their own throwaway Qdrant instance, never the real one.
4. **Developed on Windows, runs on macOS and Linux.** Every path, dependency and script must work on macOS (Apple Silicon), where F1 to F7 are proven, and on Linux, the server target from F8. A milestone can close on Windows, but record its Mac check as not run in the plan's progress log and don't treat that behaviour as proven. End every milestone summary by reminding Gino of what's still under "Pending Mac checks" in the future plan.
5. **No private documents in the repo.** Test fixtures are synthetic. Config with real paths and all indexed data live outside the repo.
6. **Commit each milestone once its tests pass, then push it.** Gino approved commits on 2026-11-03 and pushing each commit on 2026-12-03, so don't ask again. The remote is `origin`, the test repo https://github.com/ginotamaca/irisk-context-rag: push straight to `master` with `git push`, with no branches or pull requests. Don't force-push without asking. The repo is public since 2026-12-03, so anything pushed is public (rule 5). Commits use GitHub's no-reply address, `192309348+ginotamaca@users.noreply.github.com`, set in this repo's git config: a fresh clone needs `git config user.email` set to it before its first commit.
7. **Back up each major step as a zip in Downloads.** After each milestone's commit, and after a commit that records a Mac check or changes a plan, zip the whole repo folder with `.git`, so the history survives, and without `.venv` and caches, which `uv sync` and the tests rebuild. Keep earlier backups, and tell Gino the zip's path. Gino asked for this on 2026-11-24, after the working folder disappeared with its history, and kept it on 2026-12-03 as a second copy beside GitHub. From the repo folder, in PowerShell, with Windows' own `tar.exe`, because Git's `tar` can't write zips:

   ```text
   & "$env:SystemRoot\System32\tar.exe" -a -c -f "$env:USERPROFILE\Downloads\irisk-context-rag-backup-<yyyy-mm-dd>-<commit>-<step>.zip" --exclude .venv --exclude .cache --exclude __pycache__ --exclude .pytest_cache --exclude .ruff_cache -C .. irisk-context-rag
   ```

   To restore, unzip it, or clone the GitHub repo, then run `uv sync`. Gino can't use git on the Mac: he downloads the milestone's commit from GitHub as a zip, by a link to `archive/<full commit ID>.zip` in its guide, and copies it over `~/irisk-context-rag`. Never the latest `master`, which may hold a later milestone's code. Next, the guide has him run `uv run scripts/mac_setup.py --tests`. It writes `config.toml` from `mac-setup.txt`, his settings file in the working folder, which git ignores. It also sets up what's missing and runs the three test suites, so new Terminal windows need no environment variables. Steps Gino follows go in a guide there, not in chat.

## Commands

```text
uv sync                    create or update .venv/ from uv.lock
uv run irisk-rag doctor    read-only check of this machine and the config
uv run pytest              offline tests
uv run pytest -m models    tests with the real embedding models; the first run downloads about 67 MB into .cache/test-models
uv run pytest -m qdrant    tests with a throwaway Qdrant on free ports; the first run downloads the binary (about 30 MB) into .cache/test-qdrant, and one test also needs the models from -m models
uv run pytest -m network   checks that need the internet, such as Mac package availability
uv run ruff check .        lint
```

## Claude Code plugins and MCP servers

`.claude/settings.json` enables Astral's `astral` plugin for this repo, added on 2026-12-03: skills for uv, ruff and ty, and ty's language server, which `uvx` downloads on first use. When working with Python, use the `uv`, `ruff` or `ty` skill when relevant. ty isn't one of the checks above. On 2026-12-03 it reported 62 findings, 18 in `src/` and 44 in tests, and the ones checked were type hints it reads more strictly than the code needs, not bugs. Fix one only in code a milestone already changes.

`.mcp.json` adds Mantine's docs server, `@mantine/mcp-server`, run through `npx`, added on 2026-12-03 for the UI in F3. It searches Mantine's docs and component props, and Claude Code asks once to approve it. It serves the current Mantine release, 9 on 2026-12-03, so check that it matches the version F3 installs.

The official `mcp-server-dev` plugin, added on 2026-12-03 for F4 and the later security milestone, has skills for designing MCP tools, serving them over HTTP and signing agents in. It recommends the third-party FastMCP 3 package, but FD7 chose the official MCP Python SDK, which stands unless Gino changes it. Its version facts were last checked in March 2026, so F4 checks them against the current MCP spec, through context7, first.

The official `microsoft-docs` plugin, added on 2026-12-03 for F5 to F7, connects Microsoft's Learn docs server (`https://learn.microsoft.com/api/mcp`, no sign-in) and adds skills that search it. Use it for Graph, SharePoint, MSAL and Entra; routine Windows shell questions don't need it. Its queries go to Microsoft, so keep them generic: no tenant, site, folder or file names (rule 5).

The official `qdrant-skills` plugin, added on 2026-12-03, has 33 skills from Qdrant. Those that apply here cover search quality and hybrid search (`evaluate`), model migration (FD10), deployment options and sizing (F8), version upgrades (server and client pinned together at 1.20.0) and multitenancy (each project is a tenant). The ones about Qdrant Cloud, hybrid cloud and edge don't apply. Their advice doesn't override a recorded decision: no reranking model (section 1 of the core plan), no similarity cut-off (D26) and REST rather than gRPC (D20) stand until Gino changes them.
