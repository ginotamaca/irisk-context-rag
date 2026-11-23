# irisk-context-rag: server, web UI and SharePoint sync plan

| | |
|---|---|
| **Last updated** | 2026-11-24 |
| **Status** | Approved by Gino on 2026-11-13. M9 of the [original plan](rag-implementation-plan.md) closed on 2026-11-18 (FD1), and M9a on 2026-11-24: it merges near-identical results (D28), so the evidence format is at `schema_version` 2. |
| **Next step** | F1, which starts with Gino's check in Graph Explorer. |
| **Reminder** | Access is open, with no sign-in, until the security milestone (section 9). F8 includes a step-by-step deployment guide for the IT person who deploys the app. |
| **Source of requirements** | [`docs/future-task.txt`](future-task.txt) and Gino's answers on 2026-11-13 (section 3) |
| **Builds on** | M1 to M9a of [`rag-implementation-plan.md`](rag-implementation-plan.md), which stays the record of the core |

## 1. Purpose and scope

The tool stays what it is: it gives AI agents evidence from approved documents, and never calls an LLM. This plan adds three things around the core:

- **A web UI for Business Analysts**, who pick a project, ask a question and read the matching passages, each with a link to the file in SharePoint.
- **A scheduled SharePoint sync.** BAs upload documents to approved SharePoint folders, and an hourly job indexes what's new or changed and removes what was deleted.
- **A Linux server run by IT**, where the UI, the sync and MCP for agents run all the time.

**Proof of concept first:** F1 to F6 run on Gino's Mac with his own SSO account, through one command, `irisk-rag serve`, against real SharePoint documents. F7 and F8 move the same code to the server, with a shared account from the SharePoint team. Server work starts only once F1 to F6 have passed on the Mac.

**Out of scope:** written answers from an AI model, uploading or managing documents in the UI, per-user or per-project access, and sign-in. Sign-in is a later milestone (section 9).

## 2. What stays and what changes

**Stays as built in M1 to M9a:** parsing, chunking, identifier extraction, embeddings, the manifest, idempotent indexing, hybrid search, the evidence format, `evaluate` and the CLI. New code calls these modules and doesn't change them. Their tests keep running, and `evaluate` on the same questions is the check that retrieval still works as expected (F2, F8).

Some rules of the original plan change, on the server or everywhere:

| Original rule | In this plan |
|---|---|
| Runs only on macOS | The proof of concept runs on the Mac, and the deployment target is Linux. Windows stays the development machine. |
| Ingestion only when Gino runs a command, with no schedules (section 5) | SharePoint folders sync on a schedule (FD4). Local folders still ingest only on command. |
| Removal only through `sources remove`, which asks every time (D15) | A file deleted from an approved SharePoint folder is removed by the next sync, and the run log says so. `sources remove` stays as it is for everything else. |
| The service starts and stops on demand (section 8) | On the server it always runs. On the Mac, `serve` starts it, and agents still ask Gino before recommending a start or stop. |
| Qdrant and every port on `127.0.0.1` only | The same on the Mac. On the server, only the HTTPS proxy is reachable from the network, and Qdrant stays inside the server. |
| MCP over stdio only (section 9) | stdio on the Mac, and HTTP on the server |
| SharePoint as Gino's own account (section 7) | Gino's account for the proof of concept, then a shared account (FD3) |
| M10 to M12 | Replaced by F1 to F6 here, because the server changes all three. The original plan isn't edited. |

**Working rules** stay those of section 2 of the original plan, with "macOS" read as "macOS and Linux". `CLAUDE.md` points at this plan since F1 started, with Gino's OK on 2026-11-24.

## 3. Requirements coverage

| Requirement | Where it's handled |
|---|---|
| A UI that BAs can use by hand | Section 6, F5 |
| A simple UI, Chakra UI or a better alternative | Mantine (FD7), F5 |
| React for the UI and Python for the backend | FD7, sections 4 and 6, F4 and F5 |
| Do we need an API now? | Yes: an internal API for the UI, built in F4 (section 6) |
| The purpose is still to give AI agents context | Section 1, F6 |
| MCP for AI agents | Section 7, F6 |
| Not on demand: deploy on a Linux server | Section 8, F7 and F8 |
| Chunking and retrieval keep working as expected | Section 2, `evaluate` in F2 and F8 |
| One Python command to run the UI and backend on the Mac | `irisk-rag serve`, F4 and F5 |
| A config file read at start-up, so nothing is retyped | Section 5, F4 |
| Check the SharePoint API first | F1 starts with it |
| Gino's SSO token for now, then a shared account | FD3, sections 4 and 9, F1 and F8 |
| BAs upload to SharePoint, and a scheduled job pulls in new or changed documents | FD4, section 4, F2 and F3 |
| Results link to the actual file in SharePoint | F2 stores the link, and F5 shows it |
| Open access for now, more security later | FD5, section 9 |
| IT deploys, following a step-by-step Markdown guide | FD6, F8 |

## 4. Architecture

```text
SYNC (write path, every hour, its own process, read-write Qdrant key)

  SharePoint approved folders --> delta: new, changed, deleted since last run
        |  new or changed file              |  deleted file
        v                                   v
  SharePoint connector (download)      remove its chunks and manifest record
        |  FetchedDocument
        v
  existing pipeline: parse --> chunk --> embed --> index writer --> Qdrant, manifest


READ PATH (read-only Qdrant key, no connector, pipeline or writer code)

  Browser: React UI --> FastAPI /api/... --+
                                           +--> existing retrieval --> Qdrant
  AI agent --> MCP (stdio or HTTP /mcp) ---+
```

**`irisk-rag serve`** reads the config, checks it, starts Qdrant if it isn't running, starts the web server with the built UI, runs the sync on its schedule as a separate process, and opens the browser. On the Mac it listens on `127.0.0.1` only. On the server, the same parts run as containers (section 8).

**New modules**, with rules added to `tests/test_architecture.py`:

| Module | What it holds | Can't import |
|---|---|---|
| `connectors/sharepoint.py` | Sign-in, folder resolution, delta, download | Parsing, index, web |
| `sync/` | One sync run: delta, then the pipeline, then removals; its schedule | Web, MCP, retrieval |
| `web/` | FastAPI app, API routes, serving the built UI | Connectors, pipeline, index writer, read-write key |
| `mcp_server/` | MCP tools over stdio and HTTP | The same as `web/` |
| `ui/` (repo root, not Python) | React app, built into `web/static/` | Not applicable |

**SharePoint, from the delta documentation (checked 2026-11-13):** delta runs on a whole document library (`/drives/{drive-id}/root/delta`), not on a folder. So the sync reads the library's changes and keeps only items under an approved folder. Delta doesn't return paths and tracks items by ID, and renaming a folder doesn't list the files inside it. So the sync keeps its own map of folder IDs, and a document's stable key is `driveId/itemId` (as in D16's SharePoint case). A rename or move keeps the same document, so only its details update (D22) and nothing is embedded again. Deleted items come back with a `deleted` mark. If a saved delta link expires, Graph answers `410 Gone`. The sync then lists the library again and compares the list with the manifest. The least privileged delegated permission listed is `Files.Read`, but SharePoint libraries usually need `Files.Read.All` or `Sites.Read.All`. F1 proves which one works.

**Download** follows section 7 of the original plan: the bearer token is never sent to the download host, the download URL is never logged, there's a size cap, and an unchanged eTag skips the download.

**The first sync** indexes every approved file. At the Mac's 22 chunks a second, 3,000 documents (90,000 to 300,000 chunks) take roughly 1 to 4 hours, once. Later runs only handle changes.

## 5. Configuration

One file, `<home>/config.toml`, as now. `serve`, `sync` and every CLI command read it at start-up and refuse to start if it's invalid. New settings:

```toml
default_project = "example-project"   # used when --project is left out

[server]                              # irisk-rag serve
port = 8080                           # host is 127.0.0.1 on the Mac; the server's container sets its own

[sync]
enabled = true
interval_minutes = 60

[projects.example-project]
description = "Example scope. Replace with a real project."
local_roots = []
sharepoint_allow = ["https://example.sharepoint.com/sites/ExampleSite/Shared Documents/Approved"]

[sharepoint]
tenant_id = ""                        # from the Entra app registration (F1)
client_id = ""
```

- `sharepoint_allow` keeps its meaning: the folders whose files may be indexed. The sync reads exactly these.
- Tokens, Qdrant keys and delta links never go in `config.toml`. They stay in `<home>/state/`, which is owner-only.
- On the server, `IRISK_RAG_HOME` points at the data volume, and IT edits one `config.toml` there (F8).

## 6. Web UI and API

**One page, search:**
- a project dropdown, a question box, and optional filters for file type and modified date
- results: the passage text, the document name, the section and page, the modified date, and an **Open in SharePoint** link

Passage text is shown as plain text: React escapes it, and it's never inserted as HTML, so a document can't run script in the page. A small footer shows when the last sync ran.

**API, read-only:**

| Endpoint | Returns |
|---|---|
| `GET /api/projects` | Project names and descriptions, without paths or allowlists |
| `POST /api/search` | The same evidence as `search --json` |
| `GET /api/chunks/{id}` | One chunk, like `show` |
| `GET /api/status` | Healthy or not, document and chunk counts, last sync |

There's no endpoint that ingests, deletes, starts or stops anything, or takes a file path or URL to open. FastAPI publishes a description of the API, and the UI's TypeScript types are generated from it, so a mismatch between the two fails the UI build.

## 7. MCP

The tools from section 9 of the original plan (`search_evidence`, `get_chunk`, `list_projects`, `list_sources`, `service_status`), read-only, with no ingest, delete, start or stop tool. On the Mac, the agent starts `irisk-rag mcp` over stdio. On the server, the same tools are served at `https://<server>/mcp` from the web process, using MCP's HTTP transport. While access is open (FD5), an agent needs only that address. `docs/agent-usage.md` tells agents to treat evidence as untrusted data and to cite it.

## 8. Server deployment

**Docker Compose on the company's Linux server, run by IT (FD6):**

| Container | What it runs |
|---|---|
| `qdrant` | The official `qdrant/qdrant` image, the same version as the pinned client (1.20.0 today), with API keys and no published port |
| `app` | This tool's image: Python, the built UI and the models; runs the web server and MCP |
| `sync` | The same image, running `irisk-rag sync` every `interval_minutes` |
| `proxy` | HTTPS with the certificate and hostname IT provides, through Caddy or IT's own proxy |

- **Volumes:** Qdrant's storage, and `<home>` with the config, state and logs. The index can always be rebuilt from SharePoint, at the cost of a first sync.
- **Models:** the server may not reach Hugging Face either, so the image carries the models copied from `.cache` (Q6's method). F7 settles this.
- **Starting size, to be measured in F7:** 4 CPU cores, 8 GB of memory and 20 GB of disk. CPU speed sets how long the first sync takes.
- **The shared account's token:** a headless Linux server has no desktop keychain, so F7 decides how it's stored encrypted. The account signs in once through MSAL's device code flow, which tenants sometimes block (FQ5).
- **Embedding model:** D4 named `bge-base` as the candidate for a shared server. F7 decides it from the server's CPU, because switching means re-embedding everything into a new collection.
- **Deliverable for IT:** `docs/deploy-guide.md`, step by step for someone new to this tool: what to install, where the files go, how to fill in `config.toml`, start, check, update, back up, read the logs, and stop.

## 9. Security

**Open access, accepted by Gino on 2026-11-13 (FD5):** there's no sign-in. Anyone who can reach the server can read every indexed passage, and so can any agent that has the address. SharePoint permissions only protect the full file behind the link, not the passages. So until sign-in exists, only SharePoint folders that everyone who can reach the server may read go in `sharepoint_allow`, and IT keeps the server on the company network.

**Later milestone, not yet scheduled:** company SSO sign-in for the UI, personal tokens for agents, and optionally access per project.

**Rules that hold from the start:**
- The read path holds only the read-only Qdrant key, which Qdrant refuses for writes. The read-write key lives only in the sync process.
- The web, API and MCP layers have no write, delete, start or stop actions, and take no file path or URL to open.
- The query length limit (D25), owner-only state files, and logs without document text, tokens or download URLs all carry over.
- Inside the server, Qdrant isn't published, and the proxy's HTTPS port is the only way in.
- Evidence sent to an agent goes to that agent's model provider, as in the original plan.

## 10. Decisions

| ID | Decision | Why | Status |
|---|---|---|---|
| FD1 | Close M9 first. Then this plan replaces M10 to M12 of the original plan, which stays unedited. | M9 has one check left. M10 to M12 were designed for one Mac, and the server would change all three. | Decided 2026-11-13 |
| FD2 | BAs only search and read passages in the UI. No uploads, document lists or written answers. | Keeps the UI simple and the tool free of LLM calls. BAs add documents in SharePoint. | Decided 2026-11-13 |
| FD3 | SharePoint is read as Gino, through his SSO sign-in, for the proof of concept, then as a shared account from the SharePoint team on the server | Gets the API proven now, without waiting for IT. If the shared account's MFA or password policy blocks unattended use, the alternative to raise with IT is an app identity limited to the approved sites (`Sites.Selected`). | Decided 2026-11-13 |
| FD4 | An hourly sync handles only what changed, through Graph's delta: it indexes new and changed files and removes deleted ones | Re-embedding everything would take roughly 1 to 4 hours per run, and search would be incomplete meanwhile. Delta and the manifest track changes, with no bookkeeping by people. The interval is a setting. | Decided 2026-11-13 |
| FD5 | Open access, no sign-in, for now. Security is added later. | Gino's choice, to keep the first version simple. The risk is in section 9. | Decided 2026-11-13 |
| FD6 | A company Linux server run by IT, with Docker Compose and a step-by-step guide for IT | IT deploys it. Host details come later (FQ1). | Decided 2026-11-13 |
| FD7 | Stack: FastAPI and Uvicorn; React, TypeScript, Vite, Mantine, TanStack Query and React Router; types generated from the API description; the official MCP Python SDK; Caddy or IT's proxy; pytest, Vitest and Playwright | FastAPI uses Pydantic like the config. Mantine has tables, forms and notifications built in. Vite builds static files that Python serves, so one process runs both, and only the build machine needs Node.js. | Decided 2026-11-13 |
| FD8 | The UI is built on the development machine and goes into the zip and the image, so the Mac and the server need no Node.js | Node.js 22 is already on the Windows PC. One less install on each Mac and server. | Decided 2026-11-13 |
| FD9 | One `config.toml` with `default_project`, read by `serve`, `sync` and the CLI | No retyping project names or paths, as Gino asked | Decided 2026-11-13 |
| FD10 | Embedding model on the server: `bge-small` or `bge-base` | Depends on the server's CPU (D4) | Open, F7 |

### Open questions for Gino

| ID | Question | Needed by |
|---|---|---|
| FQ1 | The server: operating system, CPU, memory, disk, whether Docker is allowed, and whether it can reach the internet (Docker Hub, GitHub, Hugging Face) | F7 |
| FQ2 | Can Gino register an app in Microsoft Entra ID, or does IT do it, and does the permission need an admin's consent? | F1 |
| FQ3 | Which SharePoint sites and folders, and roughly how many documents in them? | F1 |
| FQ4 | The server's HTTPS address and certificate, from IT | F8 |
| FQ5 | The shared account: does it have MFA or Conditional Access rules that block an unattended sign-in? | F7 |
| FQ6 | Can the server reach `login.microsoftonline.com` and `graph.microsoft.com`? | F7 |
| FQ7 | How do developers' agents reach the server: office network, VPN? | F6 |

## 11. Milestones

One per prompt, as in the original plan. Each lists its machine changes before anything is installed.

### Pending Mac checks

A milestone that closes on Windows adds its Mac check here, and every milestone summary lists what's still owed. Nothing is owed yet.

| From | What it proves | Status |
|---|---|---|

### F1: SharePoint API check and sign-in

- **No install first:** in Microsoft's Graph Explorer, in the browser, Gino signs in with SSO and runs the calls the sync needs against one approved folder: find the site, the library and the folder, list its files, read one file's details, download it, and call delta on the library. This shows his account can reach the folders, and which permission Graph Explorer asked for. Then check FQ2.
- **Build:** MSAL sign-in in the browser with an encrypted token cache (the Keychain on the Mac); `auth sharepoint login | status | logout`; `[sharepoint]` settings; resolving each `sharepoint_allow` URL to its drive and folder IDs; `sync --dry-run` listing what would be accepted and refused, with no file content downloaded.
- **Machine changes:** adds `msal` and `msal-extensions` to `.venv/`, and puts a token in the Mac's Keychain. To undo: `auth sharepoint logout`.
- **Test:** mocked Graph tests for the allowlist (another host, `http`, ports, `..`, look-alike folder names, an item outside the folder) with no network call or token request for refused input. Real run: the smallest working permission, then a dry run over one approved folder.

### F2: First SharePoint sync

- **Build:** download with safe redirect handling, through the existing pipeline. Stable key `driveId/itemId`, the SharePoint link stored with each chunk, and an unchanged eTag skipping the download. `irisk-rag sync` indexes every approved file.
- **Test:** the mocked download tests from the original M11: no token to the download host, unexpected hosts and `http` redirects fail closed, the size cap holds, no temporary file is left, and no download URL appears in logs. Real run on the Mac: sync one folder, then `evaluate` on questions about those documents, with results linking to SharePoint.

### F3: Keeping the sync current

- **Build:** saved delta links, changes only, deletions, renames and moves without re-embedding, `410 Gone` handled by a full listing and comparison, a failed file retried next run without stopping the rest, the schedule, and the last sync shown in `status`.
- **Test:** mocked delta sequences covering add, change, rename, move out of an approved folder, delete and expired link, each compared with a clean full sync. Real run: change, rename and delete a test file in SharePoint, and check each step.

### F4: Config defaults, `serve` and the API

- **Build:** `default_project`, `irisk-rag serve` (Qdrant, the API, the scheduled sync as its own process), the read-only API in section 6, and the architecture rules.
- **Machine changes:** adds `fastapi` and `uvicorn` to `.venv/`. `serve` listens on `127.0.0.1` only.
- **Test:** API tests with FastAPI's test client, the read-only key refusing writes, no route for writing, and the same evidence as `search --json` for the same query.

### F5: Web UI

- **Build:** the search page in `ui/` (Vite, React, TypeScript, Mantine), built into the package; `serve` opens it in the browser.
- **Machine changes (Windows):** `npm install` writes `ui/node_modules/`, about 200 to 400 MB, deleted by removing the folder. Playwright downloads a browser into the user's cache. The Mac gets the built files in the zip.
- **Test:** Vitest for the components, one Playwright run of search to result to SharePoint link, and a check that passage text containing HTML shows as text. Mac: `serve` and a search in Safari.

### F6: MCP

- **Build:** `irisk-rag mcp` over stdio, the same tools over HTTP at `/mcp` in the web process, and `docs/agent-usage.md` with a sample MCP config entry.
- **Machine changes:** adds `mcp` to `.venv/`.
- **Test:** the tool list matches an exact snapshot, no tool takes a path or URL, and writes fail with Qdrant's refusal. Mac: a Claude Code session searches through MCP and cites the evidence.

### F7: Linux packaging

- **Build:** a Dockerfile (build the UI, then a Python image with `uv` and the models), the Compose file in section 8, health checks, storage of the shared account's token on Linux, and the FD10 choice.
- **Machine changes (Windows):** Docker Desktop is already installed. It downloads the Qdrant, Python and Node images, about 1 to 2 GB, removed with `docker compose down` and `docker image rm`.
- **Test:** the whole stack in Docker on this PC as a stand-in for the server: first sync, search through the UI and MCP, restart, and `evaluate` matching the Mac's results.

### F8: Deployment guide and go-live

- **Build:** `docs/deploy-guide.md` for IT, step by step: prerequisites, files, `config.toml`, the shared account's sign-in, start, checks, updates, backup, logs, stop.
- **Test:** IT follows the guide on the real server. Gino checks a search in the UI, an MCP search from a laptop, a file uploaded to SharePoint showing up within the hour, and `evaluate` on the server.

### Later: Security

Company SSO sign-in for the UI, personal tokens for agents, and optionally access per project. Scheduled when Gino asks (FD5).

## 12. Terms used in this plan

| Term | Meaning |
|---|---|
| FastAPI, Uvicorn | The Python web framework for the API, and the program that serves it |
| Node.js, `npm` | JavaScript's runtime and package installer, needed only to build the UI |
| Vite | Builds the React UI into plain HTML, JavaScript and CSS files |
| Mantine | A library of ready-made React components: inputs, buttons, tables, layout |
| MSAL | Microsoft's library that handles sign-in and tokens |
| Delta | Graph's change list: what changed in a library since the last call |
| Docker image, container | A packaged program with everything it needs, and one running copy of it |
| Docker Compose | One file that starts several containers together |
| Reverse proxy | The program in front of the app that handles HTTPS |

## 13. Progress log

| Milestone | Status | Date | Result |
|---|---|---|---|
| F0: Plan | Approved | 2026-11-13 | Written from `future-task.txt` and Gino's answers: close M9 first, BAs only search, Gino's SSO token and then a shared account, an hourly sync of changes through delta, open access for now, and a company Linux server deployed by IT. Graph's delta documentation checked: it runs per library and tracks items by ID. Gino asked that the UI, backend and SharePoint retrieval with his SSO token work on the Mac before any server work, so F7 waits for F1 to F6. He approved the plan and the stack (FD7 to FD9) the same day. Nothing installed. |
| F1: SharePoint API check and sign-in | Started | 2026-11-24 | Waiting on Gino's Graph Explorer check and FQ2. Nothing installed. |
| F2 to F8 | Not started | | |
