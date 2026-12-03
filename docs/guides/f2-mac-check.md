# F2 Mac check

The steps for the F2 row under "Pending Mac checks" in [the future plan](../future-implementation-plan.md). Run them on the Mac, in Terminal, then send the filled-in [results](#results) back.

- **Code under test:** F2's commit, `bfd21ed`, downloaded from GitHub by the link in step 1. Don't use the latest `master` from the repo page: once F3 is pushed, it holds F3's code too.
- **Before this:** the [F1 Mac check](f1-mac-check.md), or at least its step 5, so the config has your synced folder. F2 includes F1, so if F1's check hasn't run yet, this one covers its tests too.
- **Placeholders:** `<project>` is your project's ID in `config.toml`, and `<home>` is the home folder that `irisk-rag doctor` shows.
- **Private details:** your folder path, SharePoint address, file names and document text stay out of the results. Counts, yes or no, and the lines asked for are enough.
- **Two Terminal windows:** `serve` keeps the first one busy until you stop it. Open a second one with **Cmd+N** for the other commands, and run `cd ~/irisk-context-rag` in it first.

## Steps

### 1. Download the code

1. Open this link on the Mac. It downloads F2's commit as a zip: https://github.com/ginotamaca/irisk-context-rag/archive/bfd21ed47b05b7a851099d26c2bd3ad2dd0d7ca8.zip
2. If Downloads now has a folder `irisk-context-rag-bfd21ed47b05b7a851099d26c2bd3ad2dd0d7ca8`, Safari has unpacked it already. If it has only the zip, double-click the zip to unpack it. If Downloads already had that folder from an earlier try, delete the old one first, so the new one keeps the name.
3. Copy it over your working folder:

```sh
ditto ~/Downloads/irisk-context-rag-bfd21ed47b05b7a851099d26c2bd3ad2dd0d7ca8 ~/irisk-context-rag
cd ~/irisk-context-rag
```

### 2. Update the environment

```sh
uv sync
```

F2 adds FastAPI and Uvicorn, which serve the API. `uv sync` downloads them and a few small packages they need from PyPI, and writes only `.venv/` in this folder.

### 3. Run the tests

```sh
uv run pytest
uv run pytest -m models
uv run pytest -m qdrant
```

Note the last line of each. `-m qdrant` now includes a test that runs `irisk-rag serve` against a throwaway Qdrant, which takes a few seconds more.

### 4. Update the config

Open `<home>/config.toml` and add this line at the very top, above every `[section]`, as TOML requires:

```toml
default_project = "<project>"
```

For this check only, add a short sync interval at the end of the file, so you don't wait an hour for a scheduled sync:

```toml
[sync]
interval_minutes = 5
```

Then check it:

```sh
uv run irisk-rag config validate
```

### 5. Start serve (first window)

```sh
uv run irisk-rag serve
```

It starts Qdrant if it isn't running already, then prints a `Scheduled sync: now, then 5 min after each run ends, ...` line and `The API is at http://127.0.0.1:8080/api/status`. The first sync starts at once. When it ends, `serve` prints a line starting `Scheduled sync from`. Since F1's sync already indexed the folder, it should be quick and say `done`. Leave this window running.

If it says the port is in use, something else uses 8080. Add `[server]` with `port = 8090` to the config, and use 8090 in the commands below.

### 6. Status (second window)

```sh
curl -s http://127.0.0.1:8080/api/status | uv run python -m json.tool
```

Note `healthy`, your project's `documents` and `chunks`, and `last_sync`'s `outcome` and `counts`.

### 7. Search

Replace the question with one your documents answer:

```sh
curl -s http://127.0.0.1:8080/api/search -H "Content-Type: application/json" -d '{"query": "<a question one of the documents answers>"}' | uv run python -m json.tool | grep -E '"(citation|chunk_id|url)"'
```

It uses `default_project`, since the request names none. Note how many results (`E1`, `E2`, ...) it lists, and open the first `url` in Safari: it should open that file in SharePoint.

### 8. One chunk

Copy the first `chunk_id` from step 7:

```sh
curl -s "http://127.0.0.1:8080/api/chunks/<chunk-id>" | uv run python -m json.tool | grep -c '"text"'
```

It should print `1`: the chunk came back.

### 9. Another host name is refused

```sh
curl -s -o /dev/null -w "%{http_code}\n" -H "Host: evil.example" http://127.0.0.1:8080/api/status
```

It should print `400`. A web page can't reach the API through a name of its own.

### 10. A sync on schedule

Wait 5 minutes after the first sync ended. The first window prints a second line starting `Scheduled sync from`. If you can upload to the folder, upload a small test file in SharePoint before then, and the second sync indexes it. Delete it in SharePoint afterwards, and the sync after that removes it.

### 11. Stop serve

In the first window, press **Ctrl+C**. Its last line should be `Stopped the API and the scheduled sync. Qdrant keeps running until: irisk-rag stop`. Then, in either window:

```sh
uv run irisk-rag status
uv run irisk-rag search "<a question one of the documents answers>"
```

`status` should still show Qdrant running, and `search` should work without `--project`.

### 12. Put the interval back

In `<home>/config.toml`, delete the `[sync]` section you added in step 4, so the sync runs hourly again. Keep `default_project`. `uv run irisk-rag stop` stops Qdrant, if you want.

## Results

Copy this, fill it in, and send it:

```text
F2 Mac check results:
1. pytest, -m models, -m qdrant (last line of each):
2. serve's "Scheduled sync from" line after the first sync:
3. status: healthy, documents and chunks of your project, last_sync outcome and counts:
4. search: how many results, and did the first url open the file in SharePoint?
5. chunk: did it print 1?
6. Host check: the code it printed:
7. The second "Scheduled sync from" line (step 10), and what it did with a test file, if you uploaded one:
8. After Ctrl+C: the last line, did status show Qdrant running, and did search work without --project?
```
