# irisk-context-rag

Local-first Python RAG tool that gives AI coding agents an on-demand project memory. It returns evidence; the agent reasons and answers, so this tool never calls an LLM.

Requirements are in `docs/task.txt`. Architecture, decisions and progress are in `docs/rag-implementation-plan.md`: read it before starting a milestone.

## Rules

1. **One prompt, one milestone.** Implement one milestone, test it, update the plan, summarize the result and stop. Never continue automatically.
2. **Explain before changing the machine.** Before running a command that installs, downloads or starts something, say what it does, where it writes and how to undo it. Gino is not experienced with Python.
3. **Ask before starting or stopping the service.** An agent may recommend `irisk-rag start` or `irisk-rag stop`, but must explain the command and get Gino's approval first. Automated tests use their own throwaway Qdrant instance, never the real one.
4. **Developed on Windows, runs on macOS.** Every path, dependency and script must work on macOS (Apple Silicon). Gino has skipped Mac checks for now, so a milestone can close on Windows, but record its Mac check as not run in the plan's progress log and don't treat that behaviour as proven. End every milestone summary by reminding Gino of what's still under "Pending Mac checks" in the plan.
5. **No private documents in the repo.** Test fixtures are synthetic. Config with real paths and all indexed data live outside the repo.
6. **Commit each milestone locally once its tests pass.** Gino approved this on 2026-11-03, so don't ask again. There's no remote, and nothing is pushed unless Gino asks.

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
