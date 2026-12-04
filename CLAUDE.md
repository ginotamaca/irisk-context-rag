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
7. **GitHub is the only backup.** Gino stopped the zip backups in Downloads on 2026-12-03, because every commit is pushed (rule 6). Don't make them unless he asks again.
8. **Mac checks go through `docs/guides/mac-check.md`, never through chat.** It holds only the current check: each new one replaces its contents, and older ones stay in git history (Gino, 2026-12-03). `docs/guides/copilot-mac-check.md` holds the steps and the prompt for Copilot, and stays the same between checks. Gino can't use git on the Mac. He downloads the latest `master` with GitHub's **Download ZIP** button, and Copilot copies `~/Downloads/irisk-context-rag-master` over his working folder, so push the guide with the code it checks. `master` may then hold unfinished later work, which Gino accepts because this is a test repo (2026-12-03). Record a check's results against the code pushed when he ran it. The working folder may be anywhere, not only `~/irisk-context-rag`. His settings are in `mac-setup.txt` in that folder, which git ignores. `uv run scripts/mac_setup.py --tests` writes `config.toml` from it, sets up what's missing and runs the three test suites, so new Terminal windows need no environment variables. Since 2026-12-03 he runs the checks with GitHub Copilot's agent mode, from `docs/guides/copilot-mac-check.md`, within about 1,500 AI credits. So each guide must work when an agent reads it from the folder, with short outputs. Each guide's Results block is a short numbered list that he can fill in and send.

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

The search page (F3) is in `ui/`, on Windows only, as the Mac has no Node.js (FD8). Its built files in `src/irisk_context_rag/web/static/` are committed, and the offline `pytest` fails while they're older than `ui/`'s sources or `ui/src/api/openapi.json` differs from the API:

```text
uv run scripts/export_openapi.py   after an API change: the description the UI's types come from
cd ui && npm test                  component tests (Vitest)
cd ui && npm run build             type-check, then build into the package: commit the result
cd ui && npm run e2e               Playwright in the installed Edge, against tests/ui_server.py
```

## Claude Code plugins and MCP servers

`.claude/settings.json` enables Astral's `astral` plugin for this repo, added on 2026-12-03: skills for uv, ruff and ty, and ty's language server, which `uvx` downloads on first use. When working with Python, use the `uv`, `ruff` or `ty` skill when relevant. ty isn't one of the checks above. On 2026-12-03 it reported 62 findings, 18 in `src/` and 44 in tests, and the ones checked were type hints it reads more strictly than the code needs, not bugs. Fix one only in code a milestone already changes.

`.mcp.json` adds Mantine's docs server, `@mantine/mcp-server`, run through `npx`, added on 2026-12-03 for the UI in F3. It searches Mantine's docs and component props, and Claude Code asks once to approve it. It serves the current Mantine release, 9 on 2026-12-03, so check that it matches the version F3 installs.

The official `mcp-server-dev` plugin, added on 2026-12-03 for F4 and the later security milestone, has skills for designing MCP tools, serving them over HTTP and signing agents in. It recommends the third-party FastMCP 3 package, but FD7 chose the official MCP Python SDK, which stands unless Gino changes it. Its version facts were last checked in March 2026. F4 checked the current ones through context7 on 2026-12-05: spec version 2026-07-28 and SDK `mcp` 2.3.0, which the future plan's section 7 records.

The official `microsoft-docs` plugin, added on 2026-12-03 for F5 to F7, connects Microsoft's Learn docs server (`https://learn.microsoft.com/api/mcp`, no sign-in) and adds skills that search it. Use it for Graph, SharePoint, MSAL and Entra; routine Windows shell questions don't need it. Its queries go to Microsoft, so keep them generic: no tenant, site, folder or file names (rule 5).

The official `qdrant-skills` plugin, added on 2026-12-03, has 33 skills from Qdrant. Those that apply here cover search quality and hybrid search (`evaluate`), model migration (FD10), deployment options and sizing (F8), version upgrades (server and client pinned together at 1.20.0) and multitenancy (each project is a tenant). The ones about Qdrant Cloud, hybrid cloud and edge don't apply. Their advice doesn't override a recorded decision: no reranking model (section 1 of the core plan), no similarity cut-off (D26) and REST rather than gRPC (D20) stand until Gino changes them.
