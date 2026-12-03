# F2 Mac check

The steps for the F2 row under "Pending Mac checks" in [the future plan](../future-implementation-plan.md). Run them on the Mac, in Terminal, then send the filled-in [results](#results) back.

- **Code under test:** commit `b448e2e`, which is F2 plus the Mac setup script, downloaded from GitHub by the link in step 1. Don't use the latest `master` from the repo page: once F3 is pushed, it holds F3's code too.
- **Before this:** the [F1 Mac check](f1-mac-check.md), which uses the same download.
- **Coming straight from the F1 check:** skip step 1. In step 2, only open `mac-setup.txt`, change `sync_interval_minutes` to `5` and save. In step 3, run `uv run scripts/mac_setup.py` without `--tests`, and for result 1 write "as in F1". Then go on from step 4.
- **Placeholders:** `<project>` is your project's ID.
- **Private details:** your folder path, SharePoint address, file names and document text stay out of the results. Counts, yes or no, and the lines asked for are enough.
- **Two Terminal windows:** `serve` keeps the first one busy until you stop it. Open a second one with **Cmd+N** for the other commands, and first `cd` to your working folder in it: `~/irisk-context-rag`, or wherever yours is.

## Steps

### 1. Download the code

1. Open this link on the Mac. It downloads the commit as a zip: https://github.com/ginotamaca/irisk-context-rag/archive/b448e2e9d272319de6bfc0c850337f0acb5d4082.zip
2. If Downloads now has a folder `irisk-context-rag-b448e2e9d272319de6bfc0c850337f0acb5d4082`, Safari has unpacked it already. If it has only the zip, double-click the zip to unpack it. If Downloads already had that folder from an earlier try, delete the old one first, so the new one keeps the name.
3. Copy it over your working folder:

```sh
ditto ~/Downloads/irisk-context-rag-b448e2e9d272319de6bfc0c850337f0acb5d4082 ~/irisk-context-rag
cd ~/irisk-context-rag
```

### 2. Your settings file

```sh
uv run scripts/mac_setup.py
```

`uv run` first updates `.venv/` in this folder. F2 adds FastAPI and Uvicorn, which serve the API, so it downloads them and a few small packages from PyPI. The first time, the script writes `mac-setup.txt` in this folder, filled in from the config already on the Mac, and stops. Open it:

```sh
open -e mac-setup.txt
```

- **Check:** `project`, `synced_folder` and `sharepoint_url`. If they're blank, fill them in: step 5 of the [F1 guide](f1-mac-check.md) says where each value comes from.
- **For this check only:** change `sync_interval_minutes` to `5`, so you don't wait an hour for a scheduled sync.
- **Save it.** It stays when the next download is copied over the folder, and git ignores it, so it never reaches GitHub.

If the script printed a line saying it couldn't hold some settings from the old config, send me that line: it names settings, not values.

### 3. Set up and run the tests

```sh
uv run scripts/mac_setup.py --tests
```

It takes a few minutes, and it:

1. writes `config.toml` in the tool's home folder from `mac-setup.txt`, and keeps the old one as `config-before-<date>.toml` if it changes,
2. sets up what's missing: the models, copied from `.cache/test-models` without the internet, and Qdrant, downloaded from GitHub (about 30 MB) into the home folder,
3. runs `irisk-rag doctor`,
4. runs `pytest`, `-m models` and `-m qdrant`, which reuse `.cache/`.

It ends with `Ready.` and, above it, the lines under `For the check's results`: note those. If it prints a `Warning` about `IRISK_RAG_HOME`, do what it says. That variable makes the tool use another home folder, and it's why things looked lost in a new window before.

### 4. Start serve (first window)

```sh
uv run irisk-rag serve
```

It starts Qdrant if it isn't running already, then prints a `Scheduled sync: now, then 5 min after each run ends, ...` line and `The API is at http://127.0.0.1:8080/api/status`. The first sync starts at once. When it ends, `serve` prints a line starting `Scheduled sync from`. If F1's sync already indexed the folder in this home folder, it's quick. If not, it indexes every file, which takes a while. Either way it should say `done`. Leave this window running.

If it says the port is in use, something else uses 8080. Press Ctrl+C, set `api_port = 8090` in `mac-setup.txt`, run `uv run scripts/mac_setup.py`, start `serve` again, and use 8090 in the commands below.

### 5. Status (second window)

```sh
curl -s http://127.0.0.1:8080/api/status | uv run python -m json.tool
```

Note `healthy`, your project's `documents` and `chunks`, and `last_sync`'s `outcome` and `counts`.

### 6. Search

Replace the question with one your documents answer:

```sh
curl -s http://127.0.0.1:8080/api/search -H "Content-Type: application/json" -d '{"query": "<a question one of the documents answers>"}' | uv run python -m json.tool | grep -E '"(citation|chunk_id|url)"'
```

It uses `default_project`, since the request names none. Note how many results (`E1`, `E2`, ...) it lists, and open the first `url` in Safari: it should open that file in SharePoint.

### 7. One chunk

Copy the first `chunk_id` from step 6:

```sh
curl -s "http://127.0.0.1:8080/api/chunks/<chunk-id>" | uv run python -m json.tool | grep -c '"text"'
```

It should print `1`: the chunk came back.

### 8. Another host name is refused

```sh
curl -s -o /dev/null -w "%{http_code}\n" -H "Host: evil.example" http://127.0.0.1:8080/api/status
```

It should print `400`. A web page can't reach the API through a name of its own.

### 9. A sync on schedule

Wait 5 minutes after the first sync ended. The first window prints a second line starting `Scheduled sync from`. If you can upload to the folder, upload a small test file in SharePoint before then, and the second sync indexes it. Delete it in SharePoint afterwards, and the sync after that removes it.

### 10. Stop serve

In the first window, press **Ctrl+C**. Its last line should be `Stopped the API and the scheduled sync. Qdrant keeps running until: irisk-rag stop`. Then, in either window:

```sh
uv run irisk-rag status
uv run irisk-rag search "<a question one of the documents answers>"
```

`status` should still show Qdrant running, and `search` should work without `--project`.

### 11. Put the interval back

In `mac-setup.txt`, set `sync_interval_minutes` back to `60`, then run `uv run scripts/mac_setup.py`, so the sync runs hourly again. `uv run irisk-rag stop` stops Qdrant, if you want.

## Results

Copy this, fill it in, and send it:

```text
F2 Mac check results:
1. The script's lines under "For the check's results" (step 3):
2. serve's "Scheduled sync from" line after the first sync:
3. status: healthy, documents and chunks of your project, last_sync outcome and counts:
4. search: how many results, and did the first url open the file in SharePoint?
5. chunk: did it print 1?
6. Host check: the code it printed:
7. The second "Scheduled sync from" line (step 9), and what it did with a test file, if you uploaded one:
8. After Ctrl+C: the last line, did status show Qdrant running, and did search work without --project?
```
