# F1 Mac check

The steps for the F1 row under "Pending Mac checks" in [the future plan](../future-implementation-plan.md). Run them on the Mac, in Terminal, then send the filled-in [results](#results) back.

- **Code under test:** F1's commit, `45bdb5c`, downloaded from GitHub by the link in step 1. Don't use the latest `master` from the repo page: once F2 is pushed, it holds F2's code too.
- **Placeholders:** `<project>` is your project's ID in `config.toml`, and `<home>` is the home folder that `doctor` shows.
- **Private details:** your real folder path and SharePoint address go only in `config.toml`, never in this repo or in the results.
- **Optional steps:** 12 and 13. Everything else is needed for the check.

## Steps

### 1. Download the code

1. Open this link on the Mac. It downloads F1's commit as a zip: https://github.com/ginotamaca/irisk-context-rag/archive/45bdb5c28bd2f81583ec37198a8ec2e122b1bf13.zip
2. If Downloads now has a folder `irisk-context-rag-45bdb5c28bd2f81583ec37198a8ec2e122b1bf13`, Safari has unpacked it already. If it has only the zip, double-click the zip to unpack it. If Downloads already had that folder from an earlier try, delete the old one first, so the new one keeps the name.
3. Copy it over your working folder:

```sh
ditto ~/Downloads/irisk-context-rag-45bdb5c28bd2f81583ec37198a8ec2e122b1bf13 ~/irisk-context-rag
cd ~/irisk-context-rag
```

`ditto` overwrites the code and keeps what the download doesn't have: `.cache/` (the test models and Qdrant) and `.venv/`.

### 2. Update the environment

```sh
uv sync
```

Writes only `.venv/` in this folder. F1 added no dependencies, so little or nothing changes.

### 3. Run the tests

```sh
uv run pytest
uv run pytest -m models
uv run pytest -m qdrant
```

Note the last line of each. The second and third reuse `.cache/`. If it's gone, they download about 67 MB and 30 MB into it.

### 4. Check the machine

```sh
uv run irisk-rag doctor
```

Read-only. Note the home folder it shows. If it says the models or Qdrant aren't set up:

```sh
uv run irisk-rag setup models    # about 67 MB from Hugging Face into <home>/models
uv run irisk-rag setup qdrant    # 29 MB from GitHub into <home>/bin, and two API keys in <home>/state
```

To undo either one, delete the folders it wrote.

### 5. Add the synced folder to the config

If it isn't there yet, add this to `<home>/config.toml`, under your project:

```toml
[[projects.<project>.synced_folders]]
local = "<the folder's path>"
sharepoint_url = "https://<tenant>.sharepoint.com/sites/<site>/Shared Documents/<folder>"
```

- **`local`:** in Finder, right-click the synced folder, hold **Option**, and choose **Copy "…" as Pathname**. It starts with `/Users/…/Library/CloudStorage/`.
- **`sharepoint_url`:** the same folder's address in SharePoint, with no `?` part. When you open the folder in the browser, the address bar shows `…/AllItems.aspx?id=%2Fsites%2F…`. The `id=` value is the path you need: write it after `https://<tenant>.sharepoint.com`, with `%2F` as `/`, and stop before any `&`. Spaces can stay as spaces or as `%20`.

Then check it:

```sh
uv run irisk-rag config validate
```

### 6. Dry run

```sh
uv run irisk-rag sync --dry-run
```

Reads no file content and writes nothing. It lists each new file, so share only the counts: the **Accepted** line and the **Refused** count.

### 7. Start the service

```sh
uv run irisk-rag start
```

Runs Qdrant in the background, reachable only from this Mac. `uv run irisk-rag stop` stops it and keeps the index.

### 8. First sync

```sh
uv run irisk-rag sync
```

OneDrive downloads each cloud-only file as the sync reads it, so this can take a while and uses disk space for the 373 files. Note everything from `Done:` onwards, and any line with `failed`.

### 9. Second sync

```sh
uv run irisk-rag sync
```

Should change nothing. Note the `Done:` line.

### 10. Open a result in SharePoint

```sh
uv run irisk-rag search "<a question one of the documents answers>" --project <project>
```

Cmd-click a result's link. It should open that file in SharePoint.

### 11. Status

```sh
uv run irisk-rag status
```

Note the `last sync` line.

### 12. Evaluate (optional)

```sh
mkdir -p <home>/eval
cp eval.example.toml <home>/eval/<project>.toml
```

Replace the examples with 15 to 30 questions about these documents, each with the paths of the documents that answer it, as `search` shows them. Then:

```sh
uv run irisk-rag evaluate --project <project>
```

Share only the summary at the end: it holds numbers only.

### 13. Changes in SharePoint (optional, if you can upload to the folder)

Do each change in SharePoint in the browser, wait until Finder shows it, then run `uv run irisk-rag sync --project <project>` and note its `Done:` line:

1. Upload a small test file (`.md`, `.txt`, `.pdf` or `.docx`): one document indexed.
2. Change its content: one updated.
3. Rename it: one removed and one indexed.
4. Delete it: one removed.

### When you're done

`uv run irisk-rag stop` if you don't want Qdrant left running. To undo the check:

- **The index:** `uv run irisk-rag sources remove <document-id> --project <project>` for each document, or, for everything indexed in every project, `stop` and then delete `<home>/qdrant/` and `<home>/state/manifest.db`.
- **Local copies of the files:** in Finder, right-click the folder and choose **Free up space** to make them cloud-only again.
- **The synced folder:** **Stop sync** in the OneDrive app's settings. Never delete the folder: that deletes the files in SharePoint.

## Results

Copy this, fill it in, and send it:

```text
F1 Mac check results:
1. pytest, -m models, -m qdrant (last line of each):
2. Dry run, Accepted and Refused counts:
3. First sync, from "Done:" onwards, and any "failed" lines:
4. Second sync, "Done:" line:
5. Did the SharePoint link open the file?
6. status, "last sync" line:
7. Steps 12 and 13, if done:
```
