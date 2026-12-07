# irisk-context-rag: server, web UI and SharePoint sync plan

| | |
|---|---|
| **Last updated** | 2026-12-07 |
| **Status** | Approved by Gino on 2026-11-13, and reordered with his approval on 2026-11-24 (FD11): the proof of concept reads SharePoint through folders the OneDrive app syncs to the Mac, and Graph comes after it. M9 of the [original plan](rag-implementation-plan.md) closed on 2026-11-18 (FD1), and M9a on 2026-11-24: it merges near-identical results (D28), so the evidence format is at `schema_version` 2. |
| **Next step** | On hold since 2026-12-07: Gino is preparing a demo, so work that needs IT or techops (F5 onward, Graph, F8 and F9) waits until he says. Meanwhile, Copilot searches the documents from his work repos through `irisk-rag search` ("F4 follow-up: Copilot searching without MCP" in the progress log), and his first try there is still to be reported. The search page's SharePoint folder list, built on 2026-12-07, waits for its Mac check ("SharePoint folder" under "Pending Mac checks"). After the hold: F5, once IT has registered the app (FQ2): the SharePoint API check in Graph Explorer, then the sign-in. F1 to F4 passed on the Mac by 2026-12-07, so the proof of concept is complete, with F4's agent side shown by `scripts/mcp_check.py`: Copilot itself can't use MCP on Gino's Mac until his organisation's admins turn on **MCP servers in Copilot** ("Copilot through MCP" under "Pending Mac checks"). |
| **Reminder** | Access is open, with no sign-in, until the security milestone (section 9). F9 includes a step-by-step deployment guide for the IT person who deploys the app. |
| **Source of requirements** | [`docs/future-task.txt`](future-task.txt) and Gino's answers on 2026-11-13 and 2026-11-24 (section 3) |
| **Builds on** | M1 to M9a of [`rag-implementation-plan.md`](rag-implementation-plan.md), which stays the record of the core |

## 1. Purpose and scope

The tool stays what it is: it gives AI agents evidence from approved documents, and never calls an LLM. This plan adds three things around the core:

- **A web UI for Business Analysts**, who pick a project, ask a question and read the matching passages, each with a link to the file in SharePoint.
- **A scheduled SharePoint sync.** BAs upload documents to approved SharePoint folders, and an hourly job indexes what's new or changed and removes what was deleted.
- **A Linux server run by IT**, where the UI, the sync and MCP for agents run all the time.

**Proof of concept first:** F1 to F4 run on Gino's Mac, through one command, `irisk-rag serve`, against real SharePoint documents that the OneDrive app syncs to the Mac with Gino's SSO (FD11). F5 to F7 then read SharePoint through Graph, which the server needs because OneDrive has no Linux app, and F8 and F9 move the code to the server, with a shared account from the SharePoint team. Graph and server work start only once F1 to F4 have passed on the Mac.

**Out of scope:** written answers from an AI model, uploading or managing documents in the UI, per-user or per-project access, and sign-in. Sign-in is a later milestone (section 9).

## 2. What stays and what changes

**Stays as built in M1 to M9a:** parsing, chunking, identifier extraction, embeddings, the manifest, idempotent indexing, hybrid search, the evidence format, `evaluate` and the CLI. New code calls these modules and doesn't change them. Their tests keep running, and `evaluate` on the same questions is the check that retrieval still works as expected (F1, F6, F9).

Some rules of the original plan change, on the server or everywhere:

| Original rule | In this plan |
|---|---|
| Runs only on macOS | The proof of concept runs on the Mac, and the deployment target is Linux. Windows stays the development machine. |
| Ingestion only when Gino runs a command, with no schedules (section 5) | Approved SharePoint folders sync on a schedule (FD4): on the Mac, the copies the OneDrive app keeps (FD11), and on the server, through Graph. Other local folders still ingest only on command. |
| Removal only through `sources remove`, which asks every time (D15) | A file deleted from an approved SharePoint folder is removed by the next sync, whether OneDrive or Graph reports it, and the run log says so. A synced folder taken out of the config leaves its documents, which `sources prune` removes after asking once for the list (FD13). `sources remove` stays as it is for everything else. |
| The service starts and stops on demand (section 8) | On the server it always runs. On the Mac, `serve` starts it, and agents still ask Gino before recommending a start or stop. |
| Qdrant and every port on `127.0.0.1` only | The same on the Mac. On the server, only the HTTPS proxy is reachable from the network, and Qdrant stays inside the server. |
| MCP over stdio only (section 9) | stdio from `irisk-rag mcp`, and HTTP at `/mcp` from `serve`: on `127.0.0.1` on the Mac, and through the proxy on the server (F4) |
| SharePoint as Gino's own account (section 7) | Gino's account through the OneDrive app on the Mac (FD11), then a shared account through Graph on the server (FD3) |
| M10 to M12 | Replaced by F4 to F7 here, because the server changes all three. The original plan isn't edited. |

**Working rules** stay those of section 2 of the original plan, with "macOS" read as "macOS and Linux". `CLAUDE.md` points at this plan since F1 started, with Gino's OK on 2026-11-24.

## 3. Requirements coverage

| Requirement | Where it's handled |
|---|---|
| A UI that BAs can use by hand | Section 6, F3 |
| A simple UI, Chakra UI or a better alternative | Mantine (FD7), F3 |
| React for the UI and Python for the backend | FD7, sections 4 and 6, F2 and F3 |
| Do we need an API now? | Yes: an internal API for the UI, built in F2 (section 6) |
| The purpose is still to give AI agents context | Section 1, F4 |
| MCP for AI agents | Section 7, F4 |
| Not on demand: deploy on a Linux server | Section 8, F8 and F9 |
| Chunking and retrieval keep working as expected | Section 2, `evaluate` in F1, F6 and F9 |
| One Python command to run the UI and backend on the Mac | `irisk-rag serve`, F2 and F3 |
| A config file read at start-up, so nothing is retyped | Section 5, F2 |
| Check the SharePoint API first | Moved after the proof of concept on 2026-11-24 (FD11). F5 starts with it. |
| Gino's SSO token for now, then a shared account | Gino's SSO through the OneDrive app (FD11, F1), then through Graph (F5), then a shared account (FD3, section 9, F8 and F9) |
| BAs upload to SharePoint, and a scheduled job pulls in new or changed documents | FD4, section 4: OneDrive-synced folders in F1 and F2, then Graph in F6 and F7 |
| Results link to the actual file in SharePoint | F1 stores the link, and F3 shows it |
| Open access for now, more security later | FD5, section 9 |
| IT deploys, following a step-by-step Markdown guide | FD6, F9 |
| Gino can't register an Entra app (2026-11-24) | FD11: OneDrive-synced folders until IT registers the app (FQ2) |

## 4. Architecture

```text
SYNC ON THE MAC (F1 to F4): its own process, hourly from F2, read-write Qdrant key

  SharePoint approved folders --OneDrive app, Gino's SSO--> synced folders on the Mac
        |  new or changed file                  |  file gone from its folder
        v                                       v
  local connector (approval rules)         remove its chunks and manifest record
        |  FetchedDocument, with its SharePoint link
        v
  existing pipeline: parse --> chunk --> embed --> index writer --> Qdrant, manifest


SYNC THROUGH GRAPH (F5 to F7, and the server): the same, with Graph in place of OneDrive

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
| `connectors/sharepoint.py` | Sign-in, folder resolution, delta, download (F5 to F7) | Parsing, index, web |
| `sync/` | One sync run: the synced folders' changes (F1) or Graph's delta (F6, F7), then the pipeline, then removals; its schedule (F2) | Web, MCP, retrieval |
| `retrieval/access.py` | The reads the API and MCP share, so they answer the same way (F4) | Connectors, pipeline, index writer, read-write key, starting or stopping Qdrant |
| `web/` | FastAPI app, API routes, serving the built UI, and MCP's HTTP endpoint at `/mcp` | Connectors, pipeline, index writer, read-write key |
| `mcp_server/` | MCP tools over stdio and HTTP | The same as `web/`, and `web/` itself |
| `ui/` (repo root, not Python) | React app, built into `web/static/` | Not applicable |

**OneDrive-synced folders, from F1 (FD11):**

- The OneDrive app syncs each approved SharePoint folder to the Mac with Gino's SSO, under `~/Library/CloudStorage/`. The tool reads those files as it reads any local root, with the same approval rules, and never writes to them. The sync is two-way, so a file changed or deleted in that folder changes in SharePoint too: the folder has to be treated as SharePoint itself, not as a copy.
- Config pairs each synced folder with the SharePoint URL it mirrors (section 5). A file's link is that URL plus the file's path inside the folder. The URL only builds links, and nothing fetches it.
- One sync run ingests the paired folders. New and changed files go through the pipeline, unchanged ones are skipped as in section 5 of the original plan, and an indexed file that's gone from its folder is removed. A file that's still there but no longer accepted, such as one over the size limit, stays indexed and is reported, as `--refresh` does.
- A folder that's missing, or has no file to accept while documents from it are indexed, removes nothing, and the run reports it and exits with code 1. A signed-out or stopped OneDrive would otherwise look as if every file had been deleted. Finder's `.DS_Store` doesn't count as a file to accept.
- A folder taken out of the config leaves its documents in the index, because a sync reads only the folders in the config. `irisk-rag sources prune [--project] [--dry-run]` removes them: the documents with a SharePoint link that no folder in the config holds, synced or local. It lists them under the folder they came from and asks once, and a sync points to it while any are indexed (FD13).
- The stable key stays the local path (D16), so a renamed or moved file is removed and indexed again under a new ID. Graph's `driveId/itemId` avoids that from F6.
- OneDrive may keep a file in the cloud until something opens it. Reading it makes OneDrive download it, which F1 checks on the Mac.
- When a folder moves to Graph in F6, its documents' keys change, so they're indexed again once and their OneDrive records are removed.

**SharePoint through Graph, from the delta documentation (checked 2026-11-13):** delta runs on a whole document library (`/drives/{drive-id}/root/delta`), not on a folder. So the sync reads the library's changes and keeps only items under an approved folder. Delta doesn't return paths and tracks items by ID, and renaming a folder doesn't list the files inside it. So the sync keeps its own map of folder IDs, and a document's stable key is `driveId/itemId` (as in D16's SharePoint case). A rename or move keeps the same document, so only its details update (D22) and nothing is embedded again. Deleted items come back with a `deleted` mark. If a saved delta link expires, Graph answers `410 Gone`. The sync then lists the library again and compares the list with the manifest. The least privileged delegated permission listed is `Files.Read`, but SharePoint libraries usually need `Files.Read.All` or `Sites.Read.All`. F5 proves which one works.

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
sharepoint_allow = ["https://example.sharepoint.com/sites/ExampleSite/Shared Documents/Approved"]   # Graph, from F5

[[projects.example-project.synced_folders]]                # OneDrive on the Mac, from F1
local = "~/Library/CloudStorage/<OneDrive folder>/Approved"
sharepoint_url = "https://example.sharepoint.com/sites/ExampleSite/Shared Documents/Approved"

[sharepoint]
tenant_id = ""                        # from the Entra app registration (F5)
client_id = ""
```

- `sharepoint_allow` keeps its meaning: the folders whose files may be indexed through Graph. The Graph sync reads exactly these.
- `synced_folders` pairs a folder the OneDrive app syncs with the SharePoint folder it mirrors. `local` follows the rules for local roots, and `sharepoint_url` the rules for `sharepoint_allow`. Built in F1 with these names. The real path stays in Gino's config only.
- Tokens, Qdrant keys and delta links never go in `config.toml`. They stay in `<home>/state/`, which is owner-only.
- On the server, `IRISK_RAG_HOME` points at the data volume, and IT edits one `config.toml` there (F9).

## 6. Web UI and API

**One page, search:**
- a project dropdown, a question box, and optional filters for file type and modified date
- a SharePoint folder dropdown, added on 2026-12-07 at Gino's request, which searches one folder and its subfolders, shows where it is in SharePoint, and links to it there
- results: the passage text, the document name, the section and page, the modified date, and an **Open in SharePoint** link

Passage text is shown as plain text: React escapes it, and it's never inserted as HTML, so a document can't run script in the page. A small footer shows when the last sync ran.

**API, read-only:**

| Endpoint | Returns |
|---|---|
| `GET /api/projects` | Project names and descriptions, without paths or allowlists |
| `GET /api/folders` | A project's folders, from the manifest, with SharePoint addresses but no local paths (added 2026-12-07) |
| `POST /api/search` | The same evidence as `search --json` |
| `GET /api/chunks/{id}` | One chunk, like `show` |
| `GET /api/status` | Healthy or not, document and chunk counts, last sync |

There's no endpoint that ingests, deletes, starts or stops anything, or takes a file path or URL to open. FastAPI publishes a description of the API, and the UI's TypeScript types are generated from it, so a mismatch between the two fails the UI build.

## 7. MCP

The tools from section 9 of the original plan (`search_evidence`, `get_chunk`, `list_projects`, `list_sources`, `service_status`), read-only, with no ingest, delete, start or stop tool. On the Mac, the agent starts `irisk-rag mcp` over stdio. On the server, the same tools are served at `https://<server>/mcp` from the web process, using MCP's HTTP transport. While access is open (FD5), an agent needs only that address. `docs/agent-usage.md` tells agents to treat evidence as untrusted data and to cite it.

**As built in F4:**

- **Versions, checked through context7 on 2026-12-05:** MCP's current version is 2026-07-28. Its Streamable HTTP has no sessions and no GET stream, and it adds `server/discover`. The official SDK is `mcp` 2.3.0 (MIT), pinned as `mcp>=2.3.0,<3`. Its server class is `MCPServer`, and it speaks 2026-07-28 and the handshake of every earlier version, so older clients connect too.
- **One read path:** the tools and the API call `retrieval/access.py`, moved there from `web/app.py`, so they return the same evidence as `search --json` and the search page. Tool errors carry the same messages. While Qdrant is stopped, a tool also tells the agent not to start it, but to ask the user first.
- **stdio:** `irisk-rag mcp` loads the config, prints its errors to stderr, and serves until the client closes it. While it runs, the SDK points the process's own stdout at stderr, so stray output can't break the protocol.
- **HTTP:** `serve` answers at `/mcp`, stateless and in JSON, as 2026-07-28 expects. It takes only POST, so GET and DELETE get 405, and only for the host names the API accepts. It refuses any request with an `Origin` header, which every request from a web page has, and bodies over 64 KB. Answers are `no-store`. The endpoint is outside the API's description, so the UI's types don't change.
- **Hints:** each tool is annotated read-only, idempotent and closed-world. Copilot still asks before each call, and nothing relies on the hints.
- **Agent config (FD14):** `docs/agent-usage.md` has the entries for Copilot and Claude Code, the rules to copy into a repo's agent instructions, and what to do when something fails.

## 8. Server deployment

**Docker Compose on the company's Linux server, run by IT (FD6):**

| Container | What it runs |
|---|---|
| `qdrant` | The official `qdrant/qdrant` image, the same version as the pinned client (1.20.0 today), with API keys and no published port |
| `app` | This tool's image: Python, the built UI and the models; runs the web server and MCP |
| `sync` | The same image, running `irisk-rag sync` every `interval_minutes` |
| `proxy` | HTTPS with the certificate and hostname IT provides, through Caddy or IT's own proxy |

- **Volumes:** Qdrant's storage, and `<home>` with the config, state and logs. The index can always be rebuilt from SharePoint, at the cost of a first sync.
- **Models:** the server may not reach Hugging Face either, so the image carries the models copied from `.cache` (Q6's method). F8 settles this.
- **Starting size, to be measured in F8:** 4 CPU cores, 8 GB of memory and 20 GB of disk. CPU speed sets how long the first sync takes.
- **The shared account's token:** a headless Linux server has no desktop keychain, so F8 decides how it's stored encrypted. The account signs in once through MSAL's device code flow, which tenants sometimes block (FQ5).
- **Embedding model:** D4 named `bge-base` as the candidate for a shared server. F8 decides it from the server's CPU, because switching means re-embedding everything into a new collection.
- **Deliverable for IT:** `docs/deploy-guide.md`, step by step for someone new to this tool: what to install, where the files go, how to fill in `config.toml`, start, check, update, back up, read the logs, and stop.

## 9. Security

**Open access, accepted by Gino on 2026-11-13 (FD5):** there's no sign-in. Anyone who can reach the server can read every indexed passage, and so can any agent that has the address. SharePoint permissions only protect the full file behind the link, not the passages. So until sign-in exists, only SharePoint folders that everyone who can reach the server may read go in `sharepoint_allow`, and IT keeps the server on the company network.

**Later milestone, not yet scheduled:** company SSO sign-in for the UI, personal tokens for agents, and optionally access per project.

**Rules that hold from the start:**
- The read path holds only the read-only Qdrant key, which Qdrant refuses for writes. The read-write key lives only in the sync process.
- The web, API and MCP layers have no write, delete, start or stop actions, and take no file path or URL to open.
- MCP over HTTP answers no request from a web page (F4): it refuses any `Origin` header, as well as other host names.
- The query length limit (D25), owner-only state files, and logs without document text, tokens or download URLs all carry over.
- Synced folders are read like any local root, with the same approval rules, and never written. They hold full copies of the files on the Mac, which FileVault protects, as it does the index.
- Inside the server, Qdrant isn't published, and the proxy's HTTPS port is the only way in.
- Evidence sent to an agent goes to that agent's model provider, as in the original plan.

## 10. Decisions

| ID | Decision | Why | Status |
|---|---|---|---|
| FD1 | Close M9 first. Then this plan replaces M10 to M12 of the original plan, which stays unedited. | M9 has one check left. M10 to M12 were designed for one Mac, and the server would change all three. | Decided 2026-11-13 |
| FD2 | BAs only search and read passages in the UI. No uploads, document lists or written answers. | Keeps the UI simple and the tool free of LLM calls. BAs add documents in SharePoint. | Decided 2026-11-13 |
| FD3 | SharePoint is read as Gino, through his SSO sign-in, for the proof of concept, then as a shared account from the SharePoint team on the server | Gets the API proven now, without waiting for IT. If the shared account's MFA or password policy blocks unattended use, the alternative to raise with IT is an app identity limited to the approved sites (`Sites.Selected`). | Decided 2026-11-13. For the proof of concept, FD11 replaces the sign-in with the OneDrive app on 2026-11-24. |
| FD4 | An hourly sync handles only what changed, through Graph's delta: it indexes new and changed files and removes deleted ones | Re-embedding everything would take roughly 1 to 4 hours per run, and search would be incomplete meanwhile. Delta and the manifest track changes, with no bookkeeping by people. The interval is a setting. | Decided 2026-11-13 |
| FD5 | Open access, no sign-in, for now. Security is added later. | Gino's choice, to keep the first version simple. The risk is in section 9. | Decided 2026-11-13 |
| FD6 | A company Linux server run by IT, with Docker Compose and a step-by-step guide for IT | IT deploys it. Host details come later (FQ1). | Decided 2026-11-13 |
| FD7 | Stack: FastAPI and Uvicorn; React, TypeScript, Vite, Mantine, TanStack Query and React Router; types generated from the API description; the official MCP Python SDK; Caddy or IT's proxy; pytest, Vitest and Playwright | FastAPI uses Pydantic like the config. Mantine has tables, forms and notifications built in. Vite builds static files that Python serves, so one process runs both, and only the build machine needs Node.js. | Decided 2026-11-13 |
| FD8 | The UI is built on the development machine and goes into the zip and the image, so the Mac and the server need no Node.js. Since F3, the built files are committed under `src/irisk_context_rag/web/static/`, because the Mac gets the code from `master`'s Download ZIP. They have fixed names, so a new build changes the same files, and the build records a fingerprint of `ui/`'s sources, which the offline `pytest` checks, as it checks the UI's copy of the API description. | Node.js 22 is already on the Windows PC. One less install on each Mac and server. Without the checks, a change to `ui/` or the API pushed without a rebuild would reach the Mac unnoticed. | Decided 2026-11-13. Committed build and its checks added in F3, 2026-12-04, as Gino asked |
| FD9 | One `config.toml` with `default_project`, read by `serve`, `sync` and the CLI | No retyping project names or paths, as Gino asked | Decided 2026-11-13 |
| FD10 | Embedding model on the server: `bge-small` or `bge-base` | Depends on the server's CPU (D4) | Open, F8 |
| FD11 | The proof of concept reads SharePoint through folders the OneDrive app syncs to the Mac, ingested by the local connector. Graph follows the proof of concept, as F5 to F7, and comes before the server. | Gino can't create an Entra app registration, which the tool's own sign-in needs. The OneDrive app is Microsoft's, already allowed, and signs in with Gino's SSO, so the tool needs no registration, tokens or Graph calls, and its local ingestion is proven (M2 to M7). Limits: a rename counts as a new document (D16), the sync is two-way so the folder must be treated as SharePoint itself, and OneDrive has no Linux app, so the server still needs Graph and IT's registration. Rejected: borrowing another app's client ID, which gets around IT's restriction, and Graph Explorer's token, which expires in about an hour. | Decided 2026-11-24 |
| FD12 | A synced file is a local document: its key stays its local path (D16) and `source.type` stays `local`. Its SharePoint link is a detail, stored with each chunk as `url` and in the manifest as `web_url`, and a link that appears or changes is updated in place, like a new path (D22). | It reuses the proven local path. A new folder URL, or a file first indexed through `local_roots`, gains its link without embedding again. The payload version stays 1, so nothing already indexed is embedded again. The manifest moves to format 2 to add `web_url`: the first `ingest` or `sync` upgrades it in place, and `status` and `sources list` read format 1 unchanged until then. | Decided 2026-12-03, when it held in F1's Mac check |
| FD13 | Switching a synced folder: `sources prune` removes the documents of a synced folder that's no longer in the config, and nothing else. A document of a folder still in the config stays even when the folder is missing, and so does one indexed without a link. It lists them by folder and asks once for the list, with no option to skip the question (D15), so Gino runs it himself, and a guide's agent stops and gives him the command. | Gino moved the Mac to a SharePoint folder holding only useful documents on 2026-12-03, and a sync doesn't remove a folder taken out of the config. Rejected: clearing the index, which also drops the documents indexed without a link and means deleting files by hand, and `sources remove` 113 times. The command serves the next switch, and F6's move to Graph. | Decided 2026-12-03 |
| FD14 | Copilot's entry for the MCP server goes in Copilot's own user config, `~/.copilot/mcp-config.json`, and runs `<folder>/.venv/bin/irisk-rag mcp` by its full path. Claude Code's goes in user scope, with `claude mcp add --scope user`. | VS Code's Copilot agent has read its own config since 1.143, and 1.146 deprecated the old `servers` format of `.vscode/mcp.json` and the profile's `mcp.json`. A repo's `.mcp.json` is shared with everyone who clones it, can't set a working folder, and works only in that repo, while the tool serves agents in any repo. The full path needs no `PATH` in the agent's process, and never installs packages while the server starts. Rejected: `uv run`, for those two reasons, and adding the entry to this repo's `.mcp.json`, whose Mantine server already fails on the Mac without Node.js. | Decided 2026-12-05: reported before the install, which Gino approved |

### Open questions for Gino

| ID | Question | Needed by |
|---|---|---|
| FQ1 | The server: operating system, CPU, memory, disk, whether Docker is allowed, and whether it can reach the internet (Docker Hub, GitHub, Hugging Face) | F8 |
| FQ2 | Who registers the app in Microsoft Entra ID, and does the permission need an admin's consent? **Partly answered 2026-11-24:** Gino can't register apps, so IT does. Consent is still open. | F5 |
| FQ3 | Which SharePoint sites and folders, and roughly how many documents in them? | F1 |
| FQ4 | The server's HTTPS address and certificate, from IT | F9 |
| FQ5 | The shared account: does it have MFA or Conditional Access rules that block an unattended sign-in? | F8 |
| FQ6 | Can the server reach `login.microsoftonline.com` and `graph.microsoft.com`? | F8 |
| FQ7 | How do developers' agents reach the server: office network, VPN? | F9 |

## 11. Milestones

One per prompt, as in the original plan. Each lists its machine changes before anything is installed.

### Pending Mac checks

A milestone that closes on Windows adds its Mac check here, and every milestone summary lists what's still owed. The current check's steps are in [`guides/mac-check.md`](guides/mac-check.md), which each new check replaces, and [`guides/copilot-mac-check.md`](guides/copilot-mac-check.md) has the prompt for GitHub Copilot, which runs them. Older guides are in git history.

| From | What it proves | Status |
|---|---|---|
| F1 | Sync on the Mac, from a zip of the commit unpacked over `~/irisk-context-rag` so its `.cache` stays: `uv run pytest`, `-m models` and `-m qdrant`; `config validate` with the real synced folder; `sync --dry-run`, then `sync` of the folder's 373 cloud-only files, which makes OneDrive download them; a second `sync` that changes nothing; a search whose link opens the file in SharePoint; `status` showing the last sync; `evaluate` on questions about those documents; and, if Gino can upload to the folder, a test file added, changed, renamed and deleted in SharePoint, each followed by a sync. Steps: `guides/f1-mac-check.md`, in git history up to `a1fa783` | Passed 2026-12-03, without the optional `evaluate` and changes in SharePoint |
| F2 | `serve` on the Mac with the real synced folder: the offline, `-m models` and `-m qdrant` tests; Qdrant started by `serve`; the first scheduled sync, then one on schedule after a short interval; the API's status, search and chunk answers, with SharePoint links; the default project; a request with another host name refused; Ctrl+C ending `serve` and leaving Qdrant running. Steps: `guides/f2-mac-check.md`, in git history up to `a1fa783` | Passed 2026-12-03, without the optional test file in SharePoint |
| Folder switch | `sources prune` on the Mac, as Gino switches to another synced folder: the offline, `-m models` and `-m qdrant` tests; the dry run listing the old folder's 113 documents and keeping the 12 indexed without a link; Gino's own run removing them; the first sync of the new folder; a search whose link opens a file of the new folder in SharePoint; `status`. Run by GitHub Copilot's agent mode. Steps: `guides/mac-check.md`, in git history up to `a625ff6` | Passed 2026-12-03 |
| F3 | The search page on the Mac, from `master`'s Download ZIP, with no Node.js: the offline, `-m models` and `-m qdrant` tests, whose offline run checks that the committed build matches `ui/`'s sources; `serve` opening the page in the default browser; the page's files served with their types; in Chrome, the default project and the last sync in the footer, a search with passages, **Open in SharePoint** opening the file, a file type filter, Back returning to the previous search, and the full passage where one was cut; Ctrl+C. Run by GitHub Copilot's agent mode, with Gino doing the Chrome part, his choice over Safari on 2026-12-04. Steps: `guides/mac-check.md`, in git history up to `bc039c7` | Passed 2026-12-04. A Markdown file's link downloads the file instead of opening it in SharePoint (open finding) |
| Light and dark | F3's follow-up on the Mac, from `master`'s Download ZIP: the offline, `-m models` and `-m qdrant` tests; the early colour script served as JavaScript; in Chrome, the page following the Mac's appearance, the switch both ways with everything readable, dark kept after a reload with no white flash, and **Back to top** on a long results page. Run by GitHub Copilot's agent mode, with Gino doing the Chrome part. Steps: `guides/mac-check.md`, in git history up to `e1e3c15` | Passed 2026-12-04 |
| F4 | MCP on the Mac, from `master`'s Download ZIP, through `scripts/mcp_check.py`, which stands in for an agent's client: the offline, `-m models` and `-m qdrant` tests; with Gino's `serve` running, the script starting `irisk-rag mcp` over stdio and listing the five tools, the projects and the service's status, a search with Gino's question, `get_chunk` for a passage that was cut, and the same results over HTTP at `http://127.0.0.1:8080/mcp`; with `serve` and Qdrant stopped by Gino, the tool's message and nothing started; the output holding no document text. Run by GitHub Copilot's agent mode in the terminal, with Gino starting and stopping `serve`. Steps: [`guides/mac-check.md`](guides/mac-check.md). The first run, through Copilot's own MCP, is in git history up to `1cdc693` | First run 2026-12-07, on `1cdc693`: the tests passed (1459, 23 and 40), the config entry was added and `serve` ran its first sync, then Copilot couldn't start the server, as Gino's organisation turns MCP servers off. Script check passed 2026-12-07, on `fb1f9b6` |
| Markdown, text and Word links | F4's follow-up, in the same Mac check as F4: a cited `.md`, `.txt` or `.docx` file's link opens in the browser rather than downloading, in SharePoint's viewer or Word for the web, after `serve`'s first sync has updated the links. The script prints one such link and checks that `?web=1` ends every `.md`, `.txt` and `.docx` link and no other. Steps: [`guides/mac-check.md`](guides/mac-check.md), step 3 | Passed 2026-12-07, in F4's script check on `fb1f9b6` |
| SharePoint folder | The search page's folder dropdown on the Mac, from `master`'s Download ZIP: the offline, `-m models` and `-m qdrant` tests; `scripts/folder_check.py` with `serve` running, which counts Gino's folders without names, checks their SharePoint addresses lie under the synced folder's, and searches each folder for results inside it only; in Chrome, the place under the dropdown, **Open folder in SharePoint** opening the synced folder and then a subfolder, a search of a subfolder, and the folder kept after a reload. Run by GitHub Copilot's agent mode, with Gino doing the Chrome part. Steps: [`guides/mac-check.md`](guides/mac-check.md) | Not run |
| Copilot through MCP | F4 with Copilot as the agent: Copilot's agent mode starting the `irisk-rag` entry already in `~/.copilot/mcp-config.json` (or `$COPILOT_HOME`'s), searching through the tools and answering with citations and SharePoint links, over stdio and HTTP. Needs Gino's organisation to turn on **MCP servers in Copilot**, off on 2026-12-07. Steps: the first run's guide, in git history up to `1cdc693`, from its step 5 | Waiting for the organisation's MCP policy |

### F1: OneDrive-synced folders

- **Check first, nothing installed by the tool:** on the Mac, Gino opens one approved folder in SharePoint and clicks **Sync**, or **Add shortcut to My files**. The OneDrive app signs in with his SSO, and the folder appears in Finder. He reports the folder's real path under `~/Library/CloudStorage/`, how many files it holds, and whether they show as cloud-only. If the button is missing or the app is blocked, F1 stops for Gino and IT to decide. If the Mac doesn't have the OneDrive app, installing it is Gino's or IT's call.
- **Build:** `synced_folders` in config, validated as section 5 says. `irisk-rag sync [--project P] [--dry-run]` runs one sync of the paired folders, as section 4 describes: ingest through the local connector and the existing pipeline, removal of files gone from their folder, and the guard against a missing or empty folder. Each chunk stores its SharePoint link, which `search`, `show` and the evidence return in `source.url`. The run is logged, and `status` shows the last sync. Without `--project`, every project with synced folders syncs.
- **Machine changes:** no new dependencies. On the Mac, the OneDrive app keeps the synced folder, which Gino sets up and can end with OneDrive's **Stop sync**. `sync` writes to Qdrant and the manifest as `ingest` does. To undo: `sources remove`, or delete the index as in M7.
- **Test (Windows):** synthetic folders only. A new file is indexed, a changed one updated, and an unchanged one skipped. A file deleted from its folder is removed and logged, and a renamed one is removed and indexed again. A missing folder, or an empty one while the index holds its files, removes nothing. Files the approval rules refuse aren't indexed. Links encode spaces and non-English names correctly. No code opens a synced file for writing.
- **Test (Mac):** sync one approved folder for real, including cloud-only files, then `evaluate` on questions about its documents, with each result's link opening the file in SharePoint. If Gino can upload to the folder: add, change, rename and delete a test file in SharePoint, wait for OneDrive, sync, and check each step.

### F2: Config defaults, `serve`, the API and the hourly sync

- **Build:** `default_project`, `irisk-rag serve` (Qdrant, the API, and F1's sync every `interval_minutes` as its own process), the read-only API in section 6, and the architecture rules.
- **Machine changes:** adds `fastapi` and `uvicorn` to `.venv/`. `serve` listens on `127.0.0.1` only.
- **Test:** API tests with FastAPI's test client, the read-only key refusing writes, no route for writing, and the same evidence as `search --json` for the same query. The schedule runs the sync, and a failed run doesn't stop the server. Mac: `serve` with the synced folder, and a sync on schedule.

### F3: Web UI

- **Build:** the search page in `ui/` (Vite, React, TypeScript, Mantine), built into the package; `serve` opens it in the browser.
- **Machine changes (Windows):** `npm install` writes `ui/node_modules/`, about 200 to 400 MB, deleted by removing the folder. Playwright downloads a browser into the user's cache. The Mac gets the built files in the zip. As built: 190 MB in `ui/node_modules/`, and Playwright drives the Edge already installed, so it downloads nothing.
- **Test:** Vitest for the components, one Playwright run of search to result to SharePoint link, and a check that passage text containing HTML shows as text. Mac: `serve` and a search in Chrome, which Gino chose over Safari on 2026-12-04.

### F4: MCP

- **Check first:** that GitHub Copilot's agent mode on Gino's account may use MCP servers, as an organisation's Copilot policy can turn them off. VS Code's current MCP configuration, through context7, before writing the entry. VS Code also reads a workspace's `.mcp.json`, and this repo's starts Mantine's docs server through `npx`, which the Mac lacks (CLAUDE.md), so F4 decides where the `irisk-rag` entry goes.
- **Build:** `irisk-rag mcp` over stdio, the same tools over HTTP at `/mcp` in the web process, and `docs/agent-usage.md` with sample MCP config entries for GitHub Copilot in VS Code, which Gino uses on the Mac, and for Claude Code.
- **Check first, as done on 2026-12-05:** MCP's spec, the SDK and VS Code's MCP config, through context7 (section 7 and FD14). Copilot Business and Enterprise seats need their organisation's **MCP servers in Copilot** policy, which is off by default, while Free, Pro, Pro+ and Max don't. The Mac check found, on 2026-12-07, that Gino's Copilot comes from his organisation, whose policy turns MCP servers off, so `scripts/mcp_check.py` checks the server on the Mac instead (Gino's choice), and Copilot through MCP waits for the policy.
- **Machine changes:** adds `mcp` to `.venv/`. As built: `mcp` and `mcp-types` 2.3.0, and 11 packages they need (`httpx2`, `httpcore2`, `truststore`, `jsonschema`, `jsonschema-specifications`, `referencing`, `rpds-py`, `attrs`, `pyjwt`, `python-multipart`, `sse-starlette`), all prebuilt and under MIT, BSD-3 or Apache-2.0 licences. Windows also gets `pywin32` (PSF). `.venv/` grew from 258 to 279 MB on Windows, 13 MB of it `pywin32`, and grows about 5 MB on the Mac. On the Mac, the check adds one entry to `~/.copilot/mcp-config.json`. To undo: `uv remove mcp`, and delete the entry.
- **Test:** the tool list matches an exact snapshot, no tool takes a path or URL, and writes fail with Qdrant's refusal. Mac: GitHub Copilot's agent mode in VS Code adds the MCP server from `docs/agent-usage.md`, then searches through it and cites the evidence (Gino, 2026-12-05, as he uses Copilot on the Mac). Unlike the earlier checks, Copilot reads passages from his documents, which is what the tool is for. The results hold no document text.
- **The proof of concept is complete** once F1 to F4 have passed on the Mac.

### F5: SharePoint API check and sign-in

- **Prerequisite:** IT has registered the app (FQ2), because Gino can't.
- **No install first:** in Microsoft's Graph Explorer, in the browser, Gino signs in with SSO and runs the calls the sync needs against one approved folder: find the site, the library and the folder, list its files, read one file's details, download it, and call delta on the library. This shows his account can reach the folders, and which permission Graph Explorer asked for. Then confirm that IT granted that permission.
- **Build:** MSAL sign-in in the browser with an encrypted token cache (the Keychain on the Mac); `auth sharepoint login | status | logout`; `[sharepoint]` settings; resolving each `sharepoint_allow` URL to its drive and folder IDs; `sync --dry-run` listing what would be accepted and refused, with no file content downloaded.
- **Machine changes:** adds `msal` and `msal-extensions` to `.venv/`, and puts a token in the Mac's Keychain. To undo: `auth sharepoint logout`.
- **Test:** mocked Graph tests for the allowlist (another host, `http`, ports, `..`, look-alike folder names, an item outside the folder) with no network call or token request for refused input. Real run: the smallest working permission, then a dry run over one approved folder.

### F6: First SharePoint sync through Graph

- **Build:** download with safe redirect handling, through the existing pipeline. Stable key `driveId/itemId`, the SharePoint link stored with each chunk, and an unchanged eTag skipping the download. `irisk-rag sync` indexes every approved file. Folders read through OneDrive until now move to Graph here: their documents get new keys, so they're indexed again once and their OneDrive records are removed, as `sources prune` does (FD13).
- **Test:** the mocked download tests from the original M11: no token to the download host, unexpected hosts and `http` redirects fail closed, the size cap holds, no temporary file is left, and no download URL appears in logs. Real run on the Mac: sync one folder, then `evaluate` on questions about those documents, with results linking to SharePoint.

### F7: Keeping the Graph sync current

- **Build:** saved delta links, changes only, deletions, renames and moves without re-embedding, `410 Gone` handled by a full listing and comparison, and a failed file retried next run without stopping the rest. It runs on F2's schedule, and `status` shows the last sync as in F1.
- **Test:** mocked delta sequences covering add, change, rename, move out of an approved folder, delete and expired link, each compared with a clean full sync. Real run: change, rename and delete a test file in SharePoint, and check each step.

### F8: Linux packaging

- **Build:** a Dockerfile (build the UI, then a Python image with `uv` and the models), the Compose file in section 8, health checks, storage of the shared account's token on Linux, and the FD10 choice.
- **Machine changes (Windows):** Docker Desktop is already installed. It downloads the Qdrant, Python and Node images, about 1 to 2 GB, removed with `docker compose down` and `docker image rm`.
- **Test:** the whole stack in Docker on this PC as a stand-in for the server: first sync, search through the UI and MCP, restart, and `evaluate` matching the Mac's results.

### F9: Deployment guide and go-live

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
| OneDrive app | Microsoft's file app. Besides a person's own files, it can sync a SharePoint folder to a computer, in both directions |
| Docker image, container | A packaged program with everything it needs, and one running copy of it |
| Docker Compose | One file that starts several containers together |
| Reverse proxy | The program in front of the app that handles HTTPS |

## 13. Progress log

| Milestone | Status | Date | Result |
|---|---|---|---|
| F0: Plan | Approved | 2026-11-13 | Written from `future-task.txt` and Gino's answers: close M9 first, BAs only search, Gino's SSO token and then a shared account, an hourly sync of changes through delta, open access for now, and a company Linux server deployed by IT. Graph's delta documentation checked: it runs per library and tracks items by ID. Gino asked that the UI, backend and SharePoint retrieval with his SSO token work on the Mac before any server work, so F7 waits for F1 to F6. He approved the plan and the stack (FD7 to FD9) the same day. Nothing installed. |
| F0a: Reorder | Approved | 2026-11-24 | Gino can't create an Entra app registration, which the tool's own sign-in needs (FQ2). So the proof of concept reads SharePoint through folders the OneDrive app syncs to the Mac (FD11), and Graph follows it. Milestones renumbered: F1 is new, F2 to F4 were F4 to F6, F5 to F7 were F1 to F3, and F8 and F9 were F7 and F8. The F0 row above uses the old numbers. Gino approved the new order the same day. Nothing installed. |
| F1: OneDrive-synced folders | Done, Mac check passed 2026-12-03 | 2026-11-24 | Gino's check: the Sync button worked, the OneDrive app signed in with his SSO, and the folder appeared in Finder under Locations with 373 files, all cloud-only. He keeps its path private, so it goes only in his config. FQ3's total across all approved folders wasn't given. Built: `synced_folders` in config, approved like local roots; each synced file's SharePoint link, encoded once, in the chunks (`url`), the manifest (`web_url`), evidence `source.url`, `search`, `show` and `sources list` (FD12); `irisk-rag sync [--project] [--dry-run]` as section 4 describes; the last sync in `status`; and manifest format 2, upgraded in place. A folder inside another is walked once. New architecture rules keep `sync/` from retrieval, MCP, the web layer and starting or stopping Qdrant, and a check proves the code that reads documents opens files read-only and changes none. No new dependencies. On Windows: 1127 offline tests pass with the same 14 skips, ruff is clean, and the lockfile is unchanged. `-m qdrant` and `-m models` weren't run here, because their downloads went with the lost `.cache/`; the Mac check runs them. A mutation check broke 16 rules: tests caught 15. The miss, that a sync only touches documents from its own folder, was hidden by the empty-folder guard in its test; the test now has a file in the folder, and all 16 are caught. Mac check, 2026-12-03, run by GitHub Copilot's agent mode from the guide, on `6ed857c`'s code (a download of `master`, where only docs had changed since), set up by `scripts/mac_setup.py`: `pytest` 1296 passed, the 14 tests Windows skips included, `-m models` 23 and `-m qdrant` 36. The folder now holds 405 files: the dry run accepted 113 and refused 292. The first sync indexed the 113 into 2095 chunks in 4 min 12 s, with none failed, and the second changed nothing (113 unchanged). A search result's link opened its file in SharePoint, and `status` showed the last sync, completed. `evaluate` and the changes in SharePoint were skipped, as optional. FD12 held. |
| Public repo | Done | 2026-12-03 | Gino can't use git on the Mac, so the GitHub repo is public and he downloads `master` as a zip, as the guides in `docs/guides/` say. First, the 13 commits were rewritten to carry GitHub's no-reply address instead of his work email, and force-pushed with his approval. Their files, dates and messages are unchanged, but every commit ID changed: F1 is now `45bdb5c` (was `a55e1e9`), and the restored baseline is `f123384` (was `8d21e77`). Backup zips made before this keep the old IDs. Nothing installed. |
| F2: Config defaults, `serve`, the API and the hourly sync | Done, Mac check passed 2026-12-03 | 2026-12-03 | Built: `default_project`, which `ingest`, `search`, `show`, `evaluate`, `sources` and the API use when no project is named; `[server] port` (8080, which can't be one of Qdrant's ports) and `[sync] enabled` and `interval_minutes` (60, from 5 to 1440). `irisk-rag serve` checks the config and the port, starts Qdrant if it isn't running, runs the read-only API on 127.0.0.1 and the sync for the projects with synced folders, and stops on Ctrl+C. Qdrant keeps running after it, for the CLI, until `irisk-rag stop`. The sync runs when `serve` starts, then `interval_minutes` after each run ends, so runs never overlap. Each run is `irisk-rag sync` as a child process (`python -m irisk_context_rag`), so the API's process never holds the read-write key, and a run that fails is reported and the schedule goes on. Its output replaces `logs/sync.log`. The API is section 6's four routes and `/api/openapi.json`. Search and show come from the same retrieval code as the CLI (a shared `search_target`), the models load on the first search, and errors are 400, 404, 413, 422, 502 or 503, without Qdrant's message. It refuses requests whose host name isn't `127.0.0.1` or `localhost`, which stops a web page from reaching it through a name of its own (DNS rebinding), and JSON bodies without a JSON content type or over 64 KB. It logs no requests, and the Swagger pages, which load scripts from a CDN, are off. New architecture rules keep `web/` from the connectors, parsing, chunking, the pipeline, the sync, the writer, the read-write key, starting or stopping Qdrant, `serve` and the CLI. Adds `fastapi` 0.165 and `uvicorn` 0.55 (plain, nothing to compile). On Windows: 1250 offline tests pass with the same 14 skips, `-m models` 23, `-m network` 4 (FastAPI and Uvicorn have Mac builds), and `-m qdrant` 36, among them the API's connection refused writes by the real Qdrant, and `serve` run as a command: Qdrant started, the first scheduled sync with the real models, then search through the API with the SharePoint link. Those downloads went into `.cache/` again. ruff is clean. Mac check, 2026-12-03, run by GitHub Copilot's agent mode right after F1's, on the same code and setup, with the sync every 5 minutes: the tests as in F1. `serve` started, and its first scheduled sync was done in 2.4 s and the second, 5 minutes later, in 1.8 s, both with nothing new. `/api/status` was healthy, with 125 documents and 2258 chunks in the project: the 113 synced, and 12 indexed before in the same project. Its last sync was completed, with 113 unchanged. A search through the API without a project gave 8 results, and the first link opened its file in SharePoint. `/api/chunks` returned that chunk, and a request with another host name got 400. Ctrl+C stopped the API and the schedule and left Qdrant running, and `search` without `--project` worked. No test file was uploaded to SharePoint, as that was optional. |
| Mac setup script | Done, used on the Mac 2026-12-03 | 2026-12-03 | Gino downloads each commit as a zip, and new Terminal windows lost what he'd set before, such as `IRISK_RAG_HOME`. `scripts/mac_setup.py` writes `config.toml` in the default home folder from `mac-setup.txt`, a settings file in the working folder that git ignores and downloads don't overwrite. The first run fills that file in from the config already on the Mac. Each run keeps the old config if it changes, sets up what's missing (the models copied from `.cache/test-models`, and Qdrant), runs `doctor` and, with `--tests`, the three test suites, printing their last lines for the results. No environment variable is needed, and it warns if `IRISK_RAG_HOME` is set. Mac checks from F2 on use it. On Windows: 32 tests, and a real run into a throwaway home folder. Also loosened an F2 schedule test that failed now and then, because Windows can end a timed wait one clock tick early. On 2026-12-03 it set up the Mac for F1's check, tests included, with Gino's real folder. |
| Folder switch: `sources prune` | Done, Mac check passed 2026-12-03 | 2026-12-03 | Gino is switching the Mac's synced folder to one holding only useful documents, and a sync doesn't remove a folder taken out of the config. He chose a new command over clearing the index or 113 runs of `sources remove`, kept the 12 documents indexed without a link, and kept D15: he runs the removal himself, and Copilot stops and gives him the command (FD13). Built: `irisk-rag sources prune [--project] [--dry-run]`. It removes the documents with a SharePoint link that no folder in the config holds, synced or local, comparing each folder as written and as resolved, in one Unicode form. It lists them under the folder they came from and asks once. Then it lists them again under the ingest lock, removes only those it listed, and records a `prune` run, which `status` shows as the last change. `sync` and its dry run point to it while any are indexed. The ingest lock's message now names sync and removal too. No new dependencies. On Windows: 1307 offline tests pass with the same 14 skips, `-m qdrant` 36, ruff is clean, and the lockfile is unchanged. `-m models` wasn't run, as nothing it covers changed. A mutation check broke 13 rules, and tests caught 9 at first. The 4 misses now have tests, and all 13 are caught: each folder compared only as written, only as resolved, the file's path in another Unicode form, and removing a document added while it asked. Code in `508e1a7`. Mac check, 2026-12-03, run by GitHub Copilot's agent mode from `guides/mac-check.md`, on `master` at `b19e670` (the code of `508e1a7`, from the Download ZIP button): `pytest` 1321 passed, the 14 tests Windows skips included, `-m models` 23 and `-m qdrant` 36. The config was updated with no warning. The dry run listed the old folder's 113 documents and 2095 chunks, and kept the project's 12 others. Gino's own run removed exactly those, and the 12 stayed. The new folder's dry run accepted 14 files and refused 1. The first sync indexed the 14 into 200 chunks in 27.7 s, with none failed, as OneDrive downloaded them. A search result's link opened its file in the new folder in SharePoint, and `status` showed 26 documents in the project and the last sync, completed. FD13 held. |
| One Mac guide | Done | 2026-12-03 | At Gino's request, `docs/guides/` holds one guide, `mac-check.md`, with the current Mac check, and each new check replaces its contents. `copilot-mac-check.md` keeps the steps and the prompt for Copilot, which stay the same from one check to the next. Gino downloads the latest `master` with GitHub's Download ZIP button rather than a link to one commit, and the prompt copies `irisk-context-rag-master`. He accepts that `master` may hold unfinished later work, because this is a test repo, and guides no longer need a second commit for their own download link. It also explains the settings in `mac-setup.txt`, and the comment the setup script writes there points to it. The F1, F2 and first folder-switch guides are in git history up to `a1fa783`. |
| F3: Web UI | Done, Mac check passed 2026-12-04 | 2026-12-04 | Gino approved the install, chose the installed Edge for Playwright, and kept Node.js 22.16 by pinning React Router 7.18 and jsdom 29.1, as React Router 8 and jsdom 30 need Node 22.22. TypeScript is 5.9, since openapi-typescript needs 5. Mantine is 9.8.3, the 9.x that Mantine's docs server describes, on React 19.3. Built: the search page in `ui/` (Vite, React, TypeScript, Mantine, TanStack Query, React Router): a project dropdown showing the default project, a question box where Enter searches and Shift+Enter starts a line, file type and modified-date filters, and results with the citation, file name (not its Mac path), section and page or lines, modified date, the passage as plain text, **Open in SharePoint** in a new tab with no access to the page, a button for the full passage where one was cut (`/api/chunks`), and the other documents with the same text. The search is in the page's address, so Back and bookmarks return to it. It warns above the form when `/api/status` reports a problem, shows the API's reason when a search fails, and shows the last sync in a footer. Links are only `https`. The TypeScript types come from the API's description, saved as `ui/src/api/openapi.json` by `scripts/export_openapi.py`, so a mismatch fails the build. `npm run build` writes `index.html`, `assets/index.js` (478 KB) and `assets/index.css` (253 KB) into `src/irisk_context_rag/web/static/`, committed under FD8, and the same sources give the same files. The app serves them at `/` and `/assets/`, and every answer carries a Content-Security-Policy (scripts only from this server, inline styles for Mantine), `nosniff` and `no-referrer`. API answers are `no-store`, so search results stay out of the browser's cache, and the page's files are `no-cache`. `serve` prints the page's address and opens it in the default browser once it listens, and `--no-browser` doesn't. No new Python dependencies. On Windows: 37 Vitest tests; Playwright's 2 runs in a hidden Edge against the real app over synthetic synced documents (`tests/ui_server.py`), from search to result to the SharePoint link, with passage text holding HTML shown as text and nothing refused by the policy; 1352 offline tests pass with the same 14 skips, `-m qdrant` 36, ruff is clean, and the lockfile is unchanged. `-m models` wasn't run, as nothing it covers changed. A mutation check broke 19 rules, and tests caught all 19, among them the passage inserted as HTML, `javascript:` links, a missing `noopener`, inline styles refused, cached API answers, a UI change without a rebuild, an API change without a new description, and the browser opened before `serve` listens. The portability check now skips `node_modules`, where npm keeps its own `.cmd` and `.sh` launchers. Mac check, 2026-12-04, run by GitHub Copilot's agent mode from `guides/mac-check.md`, on `master` at `bc039c7` (F3's code of `3028ac8`, from the Download ZIP button), with the page tried in Chrome as Gino chose: `pytest` 1366 passed, the 14 tests Windows skips included, `-m models` 23 and `-m qdrant` 36. `serve` opened the page in Chrome by itself, and its first scheduled sync was done in 4.8 s. `/`, `/assets/index.js` and `/assets/index.css` answered 200 as HTML, JavaScript and CSS. In Chrome: the page and the project, the footer's last sync, a search with passages, **Open in SharePoint** opening a PDF in SharePoint, a file type filter, Back, and the full passage all worked. Ctrl+C stopped `serve` with its new last line. Finding: a Markdown file's link downloads the file rather than opening it in SharePoint, as SharePoint does for a direct link to a file it doesn't open in the browser. The link itself is right. |
| F3 follow-up: light and dark, Back to top | Done, Mac check passed 2026-12-04 | 2026-12-04 | Gino asked for both with F3's Mac results, and left the dark colours to me. Built: a sun or moon button beside the title switches the page between light and dark. Until it's used, the page follows the computer's setting, and Mantine keeps the choice in the browser's local storage for the page's address. Dark mode uses GitHub's dark colours, from its Primer design system. `ui/public/assets/color-scheme.js` sets the scheme before the page is drawn, as Mantine's `ColorSchemeScript` would, but from a file, because the Content-Security-Policy refuses inline script. `ui/src/theme.css` repeats the dark colours, so that first drawing uses them before the app runs, and a test keeps it equal to `theme.ts`. **Back to top** appears at the bottom right once the page has scrolled 300 px. No new package. Tests: 10 new component tests, 47 in all. 4 new Playwright tests in Edge, 6 in all: the switch and a reload, the early script alone with the app blocked, a computer set to dark, and Back to top on a narrow window. Offline `pytest` 1353 passed and 14 skipped, `-m qdrant` 36. Mac check, 2026-12-04, run by GitHub Copilot's agent mode from `guides/mac-check.md`, on `master` at `57b578b` from the Download ZIP button, with the page tried in Chrome: `pytest` 1367 passed, the 14 tests Windows skips included, `-m models` 23 and `-m qdrant` 36. `serve`'s first scheduled sync was done in 1.4 s. `/`, `/assets/color-scheme.js`, `/assets/index.js` and `/assets/index.css` answered 200 as HTML, JavaScript, JavaScript and CSS. In Chrome: the page followed the Mac's appearance, the switch worked both ways, a search was readable in dark, a reload stayed dark with no white flash, **Back to top** appeared on a scrolled page and returned to the top, and the choice was kept after the tab was closed. Nothing else looked wrong. Ctrl+C stopped `serve` with its usual last line. |
| F4: MCP | Done, Mac check passed 2026-12-07 through `scripts/mcp_check.py`; Copilot through MCP waits for the organisation's policy | 2026-12-05 | Gino resumed F4 on 2026-12-05, approved the install, and asked for one extra search over HTTP in the Mac check. Checked first, through context7: MCP's current version is 2026-07-28, without HTTP sessions or a GET stream; the SDK is `mcp` 2.3.0; VS Code's Copilot agent has read its own MCP config since 1.143, and 1.146 deprecated the old `.vscode/mcp.json` format, so the entry goes in `~/.copilot/mcp-config.json` (FD14). Copilot Business and Enterprise seats need their organisation's MCP policy, which is off by default. Built: the five tools of section 7 in `mcp_server/`, read-only, each annotated as such, answering through `retrieval/access.py`, which now holds the API's reads, moved from `web/app.py` unchanged, plus `list_sources`' pages of 50. `irisk-rag mcp` serves them over stdio. `serve` serves them at `/mcp` over HTTP: stateless, JSON, POST only, the API's host names, no request with an `Origin` header, bodies up to 64 KB, `no-store`. It prints the address on start. While Qdrant is stopped, a tool tells the agent to ask the user before starting it. `docs/agent-usage.md` has the config entries for Copilot in VS Code and Claude Code, over stdio and HTTP, the rules for a repo's agent instructions, and what to do when something fails. The architecture rules now let `web/` import `mcp_server/`, which serves `/mcp`, and give `mcp_server/` the web layer's limits, plus no imports from `web/`, `serve` or the CLI. The API's description is unchanged, so the UI wasn't rebuilt. Adds `mcp` with the packages listed under F4 (section 11). On Windows: offline `pytest` 1427 passed with the same 14 skips, `-m qdrant` 40, `-m models` 23, `-m network` 4 (with `mcp` and `rpds-py` in the Mac check, and no `pywin32` there), Playwright's 6 runs in Edge, and ruff is clean. The MCP tests use the SDK's own client, in-process, over HTTP in both protocol eras, and over stdio from `python -m irisk_context_rag mcp`. They cover the exact tool list, the same evidence as `search --json` and the API, nothing opened for a path prefix or chunk ID, every error, and HTTP's refusals. With the real Qdrant: the tools' connection gets 403 for three writes, they need only the read-only key, and they start nothing. `serve`, run as a real command, gives the same evidence over `/mcp` and over a separate `irisk-rag mcp` with the real models. Also run by hand: the installed `irisk-rag.exe mcp` over stdio with a throwaway home. A mutation check broke 17 rules, and tests caught 16. One, a GET allowed on `/mcp`, at first hung its test, as the SDK answers a GET with a stream that never ends; the test now checks the route takes only POST, and fails at once. The miss, a larger body limit in the SDK, is still covered by FastAPI's own 64 KB limit, which refuses the body first. |
| F4 follow-up: Markdown, text and Word links | Done, Mac check passed 2026-12-07 | 2026-12-07 | Gino found that a search result's link to an `.md` file downloads it, while SharePoint's own list opens it in a viewer, with the text beside its preview. He asked for those links to open the viewer, then for `.txt` and `.docx` files too. A synced `.md`, `.txt` or `.docx` file's link now ends in `?web=1`, SharePoint's switch to open a file in the browser: Word files open in Word for the web. PDFs keep the plain link, as they already open in the browser. The link is made in `sharepoint_link` in `connectors/local.py`, so the API, the search page, MCP and the CLI all show it. The next sync or ingest updates links already indexed, as details only, without reading or embedding the files again. Microsoft's docs describe `?web=1` for Office files, and its use for Markdown and text comes from SharePoint's own links, so the Mac check confirms it on Gino's tenant. Tests: the link for `.md`, `.txt` and `.docx` in any case, none for other types or a folder named like one, and a sync updating old links without embedding. On Windows: offline `pytest` 1445 passed with the same 14 skips, `-m qdrant` 40, Playwright 6, and ruff is clean. |
| F4 follow-up: MCP check without Copilot | Done, Mac check passed 2026-12-07 | 2026-12-07 | The F4 Mac check, run by Copilot on `1cdc693`, stopped at step 5: VS Code 1.149.0, Copilot from Gino's organisation, whose **MCP servers in Copilot** policy is off and greyed out. Before that, the offline, `-m models` and `-m qdrant` tests passed (1459, 23 and 40), `irisk-rag mcp --help` worked, `COPILOT_HOME` was set, the config entry `irisk-rag` was added, and `serve` started on 8080 and finished its first sync in 5.7 seconds. Steps 6 to 11 and the links weren't run, and Gino stopped nothing. Gino's note that `mcp --help` showed no description came from the guide: the help starts with a blank line, so `head -n 3` cut it off. Gino chose a script over waiting for his admins or checking the links on the search page alone. Built: `scripts/mcp_check.py`, which stands in for an agent's client with the MCP SDK's own `Client`: it starts `.venv`'s `irisk-rag mcp` over stdio as the config entry does, lists the tools and calls `list_projects`, `service_status`, `search_evidence` with Gino's question and `get_chunk` for a cut passage, finds an `.md`, `.txt` or `.docx` link, searching again with `file_types` if needed, checks that `?web=1` ends exactly those links, prints one to open and one other, and compares the search over HTTP at serve's `/mcp`, reached without proxy settings. With Qdrant stopped, it prints the tool's message and checks Qdrant is still stopped. It prints no document text, ends with `Result: as expected.` or the problems, and exits with 1 on a problem. `docs/agent-usage.md` points to it when Copilot says MCP is turned off. The new guide drops the Copilot MCP steps, which wait in a pending row of their own. Tests: the script with the server in-process and over the web app's `/mcp`, with no document text in the output; a cut passage coming back whole; the link endings; HTTP not answering; and the real `irisk-rag mcp` command with Qdrant stopped. With the real Qdrant, `serve`'s end-to-end test now runs the script too. On Windows: offline `pytest` 1456 passed with the same 14 skips, `-m qdrant` 40, and ruff is clean. Nothing installed. Mac check, run by Copilot on `fb1f9b6`: the offline, `-m models` and `-m qdrant` tests passed (1470, 23 and 40), and `serve`'s first sync took 1.4 seconds. With `serve` running, the script listed the five tools, one project as the default, and the service healthy with 26 documents and 363 chunks. The search gave 8 results, none cut, so `get_chunk` wasn't needed, with 4 links to `.md`, `.txt` or `.docx` files and 4 to others, `?web=1` exactly on the first 4, and the same results over HTTP. Gino opened a Markdown link, which opened in the browser, and another file's link, which opened in SharePoint. After Gino stopped `serve` and Qdrant, the search refused, saying Qdrant wasn't running and not to start it, Qdrant stayed stopped, and HTTP didn't answer. Both runs ended `Result: as expected.` Copilot's summary retyped a few words wrongly (`stdin`, `list_resources`, protocol `2026-07-08` and "0 results"): the script prints none of these, as a wrong tool list or no results ends with a problem instead, and 4 + 4 links means 8 results. |
| F4 follow-up: Copilot searching without MCP | Set up on the Mac 2026-12-07; the first try in a work repo not reported yet | 2026-12-07 | Gino will use Copilot in his real work repos, where the agent decides when to look for evidence, and asked to ask questions directly while his organisation keeps MCP off. Copilot reads personal instructions from `copilot-instructions.md` in `~/.copilot` (or `$COPILOT_HOME`) in every workspace (VS Code's docs, through context7). `docs/guides/copilot-search-setup.txt`, in git history up to `20b3383`, was a prompt Gino pasted into Copilot's agent mode, in the tool's folder: it adds a section with the rules for agents, running `irisk-rag search --json` and `show --json` by the tool's full path, as `uv run` works only in the tool's folder, and tells him how to try it in a work repo. The rules stay on his Mac rather than in a work repo his team shares. Once Copilot had it, Gino asked to remove the file and the pointer to it in `docs/agent-usage.md`. Gino's demo comes first: work that needs IT or techops, from F5, waits until he says. Nothing installed. Still to do on the Mac: check that Copilot wrote the section with the tool's full path, start `serve`, and ask a question in a new Agent chat in a work repo; Copilot should run the search and answer with citations and SharePoint links. If it doesn't search, adjust the section's wording. |
| F3 follow-up: SharePoint folder list | Done on Windows; Mac check not run | 2026-12-07 | Gino found that the Project dropdown does nothing with one project, and thought of a folder dropdown that indexes the folder picked. We dropped indexing on each pick: the hourly sync already indexes every approved folder, a pick could take minutes while OneDrive downloads, and an index holding only the picked folder would hide the rest from Copilot. Every chunk already stores its path in its approved folder (`path_parts`), and search filters on it with `path_prefixes` in the CLI, the API and MCP, so picking a folder is just a filter. Gino kept the Project dropdown for Graph's projects, and chose a line showing where the folder is in SharePoint, with a link to it. Built: `GET /api/folders?project=`, read-only, from the manifest alone, so it answers while Qdrant is stopped. It lists each approved folder that holds documents, by its SharePoint address or as not from SharePoint, then every folder above a document, with the documents a search of it covers, its approved folder and its SharePoint address. Addresses come from the stored file links. The sync builds a link from its synced folder's address and one encoded segment per part of the file's path, so the approved folder's address is the link without those segments and its query. A link whose last segments aren't the file's path isn't used. No local path is returned. A path in two approved folders matches in both, so it's listed as in more than one, without an address. The approved folder itself can't be picked, as paths are stored relative to it: "All folders" covers it. `retrieval/access.py` builds the list, like the other reads, and `sources` now shares its manifest read. The page: a **SharePoint folder** dropdown under **Project**, which can be searched by typing. "All folders" comes first, then the folders grouped under their place in SharePoint (site › library › folders), "Not from SharePoint" or "In more than one approved folder". The line under it shows where the folder picked is in SharePoint and its number of documents. For "All folders", it shows each SharePoint folder's place and how many documents aren't from SharePoint. **Open folder in SharePoint** appears only for an `https` address. The choice is sent as `path_prefixes`, kept in the page's address as `folder=`, and reset when the project changes. MCP, the CLI, the index and the evidence format are unchanged. FD2 holds: the page lists folders, not documents. `scripts/folder_check.py`, for the Mac check, checks the list and searches each folder through `serve`'s API, printing counts and no names. No new dependencies, and nothing installed. Tests: 8 API tests with a synced folder and a local root indexed through the real ingest path, among them each folder's search covering exactly its documents, and no local path in the answer; 7 for the script; 17 new component tests (64 in all); and 1 new Playwright test in Edge (7 in all), in which a folder narrows a search from 2 results to 1 and its link opens in a new tab. Offline `pytest` 1482 passed with the same 14 skips, `-m qdrant` 40, and ruff is clean. `-m models` wasn't run, as nothing it covers changed. A mutation check broke 16 rules, and tests caught 14 at first. The 2 misses, the order of two SharePoint folders and the "All folders" link when there are two, now have tests, and all 16 are caught. Afterwards, on 2026-12-07, Gino kept the Project dropdown and renamed the Mac's project from `m9-eval` to `irisk-docs` in `mac-setup.txt`, with the description "iRisk documents from SharePoint. Search them all, or pick a SharePoint folder below." The first sync indexes the synced folder under the new ID. The 12 documents without a SharePoint link stay indexed under `m9-eval`, outside every search, and setting the ID back to `m9-eval` brings them back. So the Mac check should find no documents not from SharePoint. |
| F5 to F9 | Not started | | |
