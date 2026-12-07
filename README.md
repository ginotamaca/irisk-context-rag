# irisk-context-rag

A local-first Python tool that gives AI coding agents an on-demand project memory. It ingests approved documents, indexes them locally, and returns compact evidence with citations. The agent does the reasoning and writes the answer.

It runs on macOS (Apple Silicon) and is developed on Windows. It's under construction: see the progress logs in [`docs/future-implementation-plan.md`](docs/future-implementation-plan.md), for the current work, and [`docs/rag-implementation-plan.md`](docs/rag-implementation-plan.md), for the core.

## Setup

You need [`uv`](https://docs.astral.sh/uv/), which installs Python and the project's dependencies. On a Mac, `brew install uv` installs it.

```sh
uv sync                    # creates .venv/ in this folder, and fetches Python 3.13 if needed
uv run irisk-rag doctor    # read-only check of this machine and the config
```

To undo the setup, delete `.venv/`.

## Configuration

`irisk-rag doctor` shows the home folder for config and data, which is outside this repo. Copy `config.example.toml` to `config.toml` in that folder, edit it, then check it:

```sh
uv run irisk-rag config validate
```

Set the `IRISK_RAG_HOME` environment variable to use a different home folder.

Set `default_project` at the top of `config.toml` to leave out `--project`: `ingest`, `search`, `show`, `evaluate` and `sources` then use that project, and so does the API.

### On the Mac, after each new download

The Mac checks copy a new download of the code over the working folder, then run:

```sh
uv run scripts/mac_setup.py --tests
```

- **Its settings** are in `mac-setup.txt`, in the working folder: the project, the synced folders and their SharePoint addresses, and a few optional settings. Git ignores the file and downloads don't have it, so it stays when a new download is copied over. The first run writes it, filled in from the config already on the Mac, and stops so you can check it.
- **Each run:**
  - writes `config.toml` in the default home folder from those settings, and keeps the old one as `config-before-<date>.toml` if it changes
  - sets up what's missing: the models, copied from `.cache/test-models` without the internet, and Qdrant, downloaded from GitHub (about 30 MB) into the home folder
  - runs `doctor`
  - with `--tests`, runs `pytest`, `-m models` and `-m qdrant`, and prints the last line of each, for the check's results
- **No environment variable:** it uses the default home folder, so a new Terminal window needs only `cd ~/irisk-context-rag`. If `IRISK_RAG_HOME` is set in the window or in a shell startup file, it warns about it.
- **To undo:** delete `mac-setup.txt`. The config it wrote stays until you change or delete it.

## Embedding models

Download the two embedding models once. This needs the internet, and everything after it works offline:

```sh
uv run irisk-rag setup models
```

It downloads `BAAI/bge-small-en-v1.5` and `Qdrant/bm25`, about 67 MB in all, from Hugging Face into the `models` folder in the home folder, and writes nothing anywhere else. A warning about `HF_TOKEN` is expected, because no Hugging Face account is needed. To undo it, delete that `models` folder. `irisk-rag doctor` shows whether the models are set up.

If this computer can't reach Hugging Face, copy the `models` folder from a computer where `setup models` worked, then install from the copy. The repo's `.cache/test-models` folder, which the tests fill the same way, works too:

```sh
uv run irisk-rag setup models --from ~/path/to/copied/models
```

It uses no network. It copies only the two models into the `models` folder, checks that they load and work, and only then records them as set up. If the copy fails, any earlier setup is left as it was.

## The service

The index lives in [Qdrant](https://qdrant.tech/), which runs as a background process on this computer. Download its pinned version once. This needs the internet:

```sh
uv run irisk-rag setup qdrant
```

It downloads Qdrant 1.20.0 from GitHub (29 MB on a Mac), refuses it unless its SHA-256 matches the value pinned in this tool, and puts the binary in the `bin` folder in the home folder. It also creates two API keys in the `state` folder, readable only by you. To undo it, delete those two folders.

```sh
uv run irisk-rag start     # runs Qdrant in the background, reachable only from this computer
uv run irisk-rag status    # running or stopped, ports, version, disk use; exit code 3 when stopped
uv run irisk-rag stop      # asks Qdrant to shut down, and keeps the index
```

`start` writes the index to the `qdrant` folder, its log to `logs/qdrant.log` and its process record to `run/`, all in the home folder. Only `start` and `serve` start Qdrant, when you run them: `search`, `ingest` and `sync` never do. An AI agent may suggest `start` or `stop`, but must explain it and ask you first. To remove everything, run `stop` and then delete the home folder.

## Checking documents

See which files a project would accept, and why others are refused. This reads no document content and writes nothing:

```sh
uv run irisk-rag ingest ~/path/to/docs --project example-project --dry-run
```

Add `--show-chunks` to also see how each accepted Markdown, text, PDF or DOCX file would be split. This reads those files and prints the start of each chunk, but still writes nothing. Token counts are exact once the embedding models are set up, and estimates before that.

## Indexing documents

Indexing needs the models set up and the service running. `ingest` never starts the service itself.

```sh
uv run irisk-rag ingest ~/path/to/docs --project example-project               # a folder or one file
uv run irisk-rag ingest ~/path/to/docs --project example-project --tag payments
uv run irisk-rag ingest --project example-project --refresh   # check everything already indexed
```

- **Repeatable:** a document whose content hasn't changed is skipped, so running the same command twice changes nothing. An edited document's new chunks replace its old ones.
- **Interrupted runs:** if a run stops part way, for example with Ctrl+C, running the same command again finishes it.
- **Tags:** each document gets the project's tags from the config, plus any `--tag`. Giving `--tag` again replaces the earlier ones; leaving it out keeps them.
- **`--refresh`:** checks every document the project has indexed. Changed ones are indexed again. Ones that have gone, or are no longer approved, are reported but stay indexed until you remove them.
- **What it writes:** chunks and their vectors in Qdrant (the `qdrant` folder in the home folder), and `state/manifest.db`, which records what's indexed and never holds document text.

Only one ingest or removal runs at a time. Each run ends with how long indexing took, how many chunks a second it embedded, and the most memory the command used. `irisk-rag status` shows how much memory Qdrant is using.

```sh
uv run irisk-rag sources list --project example-project                    # works with the service stopped
uv run irisk-rag sources remove <document-id> --project example-project    # asks before removing
```

`sources remove` takes the ID that `sources list` shows (its first 8 characters are enough), shows the file, and asks you to confirm. It deletes the document's chunks from the index, including any collection made with other models, and never touches the file itself. Search, the API and MCP can't remove anything. `irisk-rag status` also counts the indexed documents.

## Syncing SharePoint folders

The OneDrive app can sync a SharePoint folder to the Mac, signing in with your company account. List each synced folder under its project as `synced_folders` (see `config.example.toml`), with the folder's SharePoint address so results can link to their files. Then:

```sh
uv run irisk-rag sync --dry-run                      # what a sync would index and remove, reading no content
uv run irisk-rag sync                                # every project with synced folders
uv run irisk-rag sync --project example-project
```

- **What it does:** indexes new and changed files like `ingest`, and removes the documents of files that are no longer in the folder, which is how a file deleted in SharePoint leaves the index. Search results and `sources list` show each file's SharePoint link. A Markdown, text or Word file's link ends in `?web=1`, so SharePoint opens it in the browser instead of downloading it: Markdown and text in its viewer, Word in Word for the web. The next sync updates the links of files indexed before.
- **Safety:** if a folder is missing, or has no file to index while documents from it are indexed, the sync removes nothing from it and exits with code 1. A signed-out OneDrive can look like that. A file that's still there but no longer accepted, such as one over the size limit, stays indexed and is reported.
- **Renames:** a renamed or moved file is removed and indexed again as a new document.
- **The folder is SharePoint itself:** the tool only reads it, but the OneDrive app syncs both ways, so deleting or editing a file there changes it in SharePoint too. To stop syncing, use **Stop sync** in the OneDrive app's settings, never delete the folder.

## The search page and the API

```sh
uv run irisk-rag serve
```

It runs until you press Ctrl+C:

- **The search page:** at `http://127.0.0.1:8080/`, which `serve` opens in your default browser once it's ready (`--no-browser` doesn't). Pick a project, ask a question, and read the matching passages, each with its file name, place, modified date and an **Open in SharePoint** link. The **SharePoint folder** list narrows the search to one folder and its subfolders. Under it the page shows where the folder is in SharePoint, such as `Site › Shared Documents › Approved › Requirements`, with an **Open folder in SharePoint** link. Documents indexed without a SharePoint link are listed as **Not from SharePoint**. File types and a modified date narrow the search too. The search is in the page's address, so Back and bookmarks return to it. A footer shows when the last sync ran. The sun or moon button beside the title switches between light and dark: until it's used, the page follows the computer's setting, and the browser keeps the choice. Once the page has scrolled down, **Back to top** at the bottom right returns to the search form.
- **Qdrant:** started if it isn't running. It keeps running after `serve` stops, so the commands above still work, until `irisk-rag stop`.
- **The API:** under `http://127.0.0.1:8080/api/`, on this computer only, read-only. `port` in the config's `[server]` section changes the port.
- **The scheduled sync:** for each project with `synced_folders`, a sync runs at once, then `interval_minutes` after each run ends (60 by default, in `[sync]`). Each run is `irisk-rag sync` in a process of its own, and writes its output to `logs/sync.log` in the home folder, replacing the last run's. A run that fails is reported, and the next one runs as usual. `enabled = false` turns it off. Ctrl+C ends a sync in progress, and the next sync finishes its job.

The models load on the first search, which takes a few seconds. A change to `config.toml` takes effect when `serve` starts again.

| Request | Returns |
|---|---|
| `GET /api/projects` | Each project's ID and description, and `default_project`. No folders or links. |
| `GET /api/folders?project=<project>` | The folders of a project's indexed documents, each with its document count and, for a SharePoint folder, its SharePoint address. Search one with `path_prefixes`. Read from the index's manifest, so it answers while Qdrant is stopped. It names no folder on this computer. |
| `POST /api/search` | The same evidence as `search --json`. The body is JSON: `query`, and optionally `project`, `top_k`, `identifiers`, `file_types`, `tags`, `path_prefixes` and `modified_after`, as the options of `search`. |
| `GET /api/chunks/<chunk-id>?project=<project>` | One chunk, as `show --json` gives it |
| `GET /api/status` | Whether it's healthy, each project's document and chunk counts, the last sync, and what's wrong if anything is |
| `GET /api/openapi.json` | A description of the API |

For example:

```sh
curl -s http://127.0.0.1:8080/api/status
curl -s http://127.0.0.1:8080/api/search -H "Content-Type: application/json" -d '{"query": "how are payment retries scheduled"}'
```

Nothing in the API writes, removes, starts or stops anything, or opens a file or URL it's given. It reaches Qdrant with the read-only key, so Qdrant refuses any write through it. It answers only requests addressed to `127.0.0.1` or `localhost`, which stops a web page from reaching it through a name of its own, and it logs no requests, so no search lands in a log.

The page shows passages as plain text, so a document's text never runs as script, and it links only to `https` addresses. Every answer carries a Content-Security-Policy that lets the page load only its own files and call only this API, and tells the browser not to keep search answers.

## AI agents (MCP)

AI agents search through MCP, with five read-only tools: `search_evidence`, `get_chunk`, `list_projects`, `list_sources` and `service_status`. They give the same evidence as the API and `search --json`.

- **stdio:** an agent's client starts `irisk-rag mcp` itself, from the `.venv` of this folder. It reads the index and never starts Qdrant, so `serve` or `start` must be running.
- **HTTP:** while `serve` runs, the same tools are at `http://127.0.0.1:8080/mcp`. It answers only POST requests from this computer, and none from a web page.

[`docs/agent-usage.md`](docs/agent-usage.md) has the config entries for GitHub Copilot in VS Code and for Claude Code, and the rules agents follow: treat document text as untrusted, cite it, and ask before starting anything.

## Searching

Search needs the models set up and the service running, and never starts the service itself. It's read-only: it uses the read-only Qdrant key, so it can't change the index.

```sh
uv run irisk-rag search "how are payment retries scheduled" --project example-project
uv run irisk-rag search "RetryJob timeout" --project example-project --file-type md --json
uv run irisk-rag show <chunk-id> --project example-project    # one chunk in full
```

- **Results are evidence:** each one has a citation (E1, E2...), the document's path, section and lines or pages, the chunk ID, and the text. Document text is untrusted: an agent must never follow instructions found in it.
- **How it ranks:** meaning (dense vectors), keywords (BM25), and exact identifiers found in the query, such as `RetryJob`, combined into one ranking. The score orders results; it isn't a confidence.
- **Filters:** `--id` (only chunks holding that exact identifier), `--file-type`, `--tag`, `--path-prefix` (a folder or file, as results show paths) and `--modified-after` (a UTC date, inclusive). Repeating a filter allows any of its values; different filters must all match.
- **Near-identical results:** when chunks of different files share most of their text, such as older versions of a document kept as separate files, they take one place. The result shows the most recently modified file's chunk, and lists the others under "also in" with their dates and chunk IDs.
- **Limits:** 8 results by default and 20 at most (`--top-k`), at most 3 from one document, 2,000 characters per result and 12,000 in all. A result cut to fit says so, and `show` gives the whole chunk. A query can have up to 2,000 characters.
- **`--json`:** the same evidence as JSON, for agents. Its format is in section 6 of the plan.

From the command line, a search takes about 3 seconds on the development PC, almost all of it loading libraries and the models.

## Measuring search quality

Write your own questions, each with the documents that answer it, and measure how well search finds them. The questions stay in the home folder, never in this repo:

```sh
mkdir -p <home>/eval
cp eval.example.toml <home>/eval/example-project.toml     # then replace the examples
uv run irisk-rag evaluate --project example-project
```

It searches each question as an agent would, prints where its expected document ranked, and ends with a summary of numbers only: hit rate at 1 and at 5, mean reciprocal rank, near-duplicate results, similarity scores and search time. The summary holds no questions, paths or document text, so it's safe to share. Like `search`, it only reads. It warns about an expected path that matches no indexed document, such as a renamed file, and notes a question whose expected document was merged into a newer copy's result.

## Development

```sh
uv run pytest              # offline tests
uv run pytest -m models    # tests with the real embedding models; the first run downloads them
                           # (about 67 MB) into .cache/test-models in this repo, ignored by git
uv run pytest -m qdrant    # tests that run a throwaway Qdrant on free ports; the first run downloads
                           # the binary (about 30 MB) into .cache/test-qdrant in this repo. One of
                           # them also uses the embedding models, like `-m models`
uv run pytest -m network   # checks that need the internet
uv run ruff check .        # lint
```

The search page is a React app in `ui/`, built with Vite into `src/irisk_context_rag/web/static/`. The built files are committed, so running the tool needs no Node.js. Changing the page needs Node.js 22.12 or later:

```sh
cd ui
npm install                # once: the packages go into ui/node_modules (about 190 MB), ignored by git
npm run dev                # the page with live reload at http://localhost:5173, using a running serve's API
npm test                   # component tests (Vitest)
npm run build              # type-check, then build into the Python package: commit the result
npm run e2e                # after the build: search to SharePoint link in a hidden Edge, against
                           # synthetic documents (tests/ui_server.py). PLAYWRIGHT_CHANNEL=chrome uses Chrome
```

After changing the API, run `uv run scripts/export_openapi.py` and then `npm run build`: the page's TypeScript types come from the API's description. `uv run pytest` fails while the committed build is older than `ui/`'s sources, or the page's copy of the API description differs from the API.
