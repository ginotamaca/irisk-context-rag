# F1 Mac check

The steps for the F1 row under "Pending Mac checks" in [the future plan](../future-implementation-plan.md). Run them on the Mac, in Terminal, then send the filled-in [results](#results) back. After this, the [F2 Mac check](f2-mac-check.md) continues with the same download.

- **Code under test:** commit `b448e2e`, downloaded from GitHub by the link in step 1. It holds F1's code, F2's on top, and the Mac setup script, so one download and one setup cover the F1 and F2 checks. Don't use the latest `master` from the repo page: once F3 is pushed, it holds F3's code too.
- **Placeholders:** `<project>` is your project's ID, as in `mac-setup.txt`.
- **Private details:** your real folder path and SharePoint address go only in `mac-setup.txt`, which stays on the Mac, never in this repo or in the results.
- **Optional steps:** 10 and 11. Everything else is needed for the check.
- **A new Terminal window:** first `cd` to your working folder in it: `~/irisk-context-rag`, or wherever yours is. Nothing else needs setting again.

## Steps

### 1. Download the code

1. Open this link on the Mac. It downloads the commit as a zip: https://github.com/ginotamaca/irisk-context-rag/archive/b448e2e9d272319de6bfc0c850337f0acb5d4082.zip
2. If Downloads now has a folder `irisk-context-rag-b448e2e9d272319de6bfc0c850337f0acb5d4082`, Safari has unpacked it already. If it has only the zip, double-click the zip to unpack it. If Downloads already had that folder from an earlier try, delete the old one first, so the new one keeps the name.
3. Copy it over your working folder:

```sh
ditto ~/Downloads/irisk-context-rag-b448e2e9d272319de6bfc0c850337f0acb5d4082 ~/irisk-context-rag
cd ~/irisk-context-rag
```

`ditto` overwrites the code and keeps what the download doesn't have: `.cache/` (the test models and Qdrant), `.venv/`, and `mac-setup.txt` once it exists.

### 2. Your settings file

```sh
uv run scripts/mac_setup.py
```

`uv run` first updates `.venv/` in this folder. This code adds FastAPI and Uvicorn, for F2's API, so it downloads them and a few small packages from PyPI. The first time, the script writes `mac-setup.txt` in this folder, filled in from any config already on the Mac, and stops. Open it:

```sh
open -e mac-setup.txt
```

Check or fill in these three lines, then save:

- **`project`:** your project's ID, in lowercase letters, digits, `-` and `_`, such as `my-project`. If it's filled in already, keep it.
- **`synced_folder`:** the folder's path on the Mac. In Finder, right-click the synced folder, hold **Option**, and choose **Copy "…" as Pathname**. It starts with `/Users/…/Library/CloudStorage/`. Paste it after `synced_folder = `, with no quotes.
- **`sharepoint_url`:** the same folder's address in SharePoint, with no `?` part. When you open the folder in the browser, the address bar shows `…/AllItems.aspx?id=%2Fsites%2F…`. The `id=` value is the path you need: write it after `https://<tenant>.sharepoint.com`, with `%2F` as `/`, and stop before any `&`. Spaces can stay as spaces or as `%20`. For example: `https://<tenant>.sharepoint.com/sites/<site>/Shared Documents/<folder>`.

Leave the other settings as they are. If the script printed a line saying it couldn't hold some settings from the old config, send me that line: it names settings, not values.

### 3. Set up and run the tests

```sh
uv run scripts/mac_setup.py --tests
```

It takes a few minutes, and it:

1. writes `config.toml` in the tool's home folder from `mac-setup.txt`, and keeps the old one as `config-before-<date>.toml` if it changes,
2. sets up what's missing: the models, copied from `.cache/test-models` without the internet, and Qdrant, downloaded from GitHub (about 30 MB) into the home folder,
3. runs `irisk-rag doctor`,
4. runs `pytest`, `-m models` and `-m qdrant`, which reuse `.cache/`.

It ends with `Ready.` and, above it, the lines under `For the check's results`: note those. If it lists problems in `mac-setup.txt` instead, fix those lines and run it again.

If it prints a `Warning` about `IRISK_RAG_HOME`, do what it says. That variable makes the tool use another home folder, and it's why things looked lost in a new window before.

### 4. Dry run

```sh
uv run irisk-rag sync --dry-run
```

Reads no file content and writes nothing. It lists each new file, so share only the counts: the **Accepted** line and the **Refused** count.

### 5. Start the service

```sh
uv run irisk-rag start
```

Runs Qdrant in the background, reachable only from this Mac. `uv run irisk-rag stop` stops it and keeps the index.

### 6. First sync

```sh
uv run irisk-rag sync
```

OneDrive downloads each cloud-only file as the sync reads it, so this can take a while and uses disk space for the 373 files. Note everything from `Done:` onwards, and any line with `failed`.

### 7. Second sync

```sh
uv run irisk-rag sync
```

Should change nothing. Note the `Done:` line.

### 8. Open a result in SharePoint

```sh
uv run irisk-rag search "<a question one of the documents answers>"
```

It searches your project, the default one. Cmd-click a result's link: it should open that file in SharePoint.

### 9. Status

```sh
uv run irisk-rag status
```

Note the `last sync` line.

### 10. Evaluate (optional)

```sh
mkdir -p "$HOME/Library/Application Support/irisk-context-rag/eval"
cp eval.example.toml "$HOME/Library/Application Support/irisk-context-rag/eval/<project>.toml"
open -e "$HOME/Library/Application Support/irisk-context-rag/eval/<project>.toml"
```

Replace the examples with 15 to 30 questions about these documents, each with the paths of the documents that answer it, as `search` shows them. Then:

```sh
uv run irisk-rag evaluate
```

Share only the summary at the end: it holds numbers only.

### 11. Changes in SharePoint (optional, if you can upload to the folder)

Do each change in SharePoint in the browser, wait until Finder shows it, then run `uv run irisk-rag sync` and note its `Done:` line:

1. Upload a small test file (`.md`, `.txt`, `.pdf` or `.docx`): one document indexed.
2. Change its content: one updated.
3. Rename it: one removed and one indexed.
4. Delete it: one removed.

### When you're done

Send the results below, then go on to the [F2 Mac check](f2-mac-check.md), which starts from what this one set up. Qdrant can stay running for it.

To undo this check instead:

- **The service:** `uv run irisk-rag stop`.
- **The index:** `uv run irisk-rag sources remove <document-id>` for each document, or, for everything indexed in every project, `stop` and then delete the `qdrant` folder and `state/manifest.db` in the home folder that step 3 printed.
- **Local copies of the files:** in Finder, right-click the folder and choose **Free up space** to make them cloud-only again.
- **The synced folder:** **Stop sync** in the OneDrive app's settings. Never delete the folder: that deletes the files in SharePoint.

## Results

Copy this, fill it in, and send it:

```text
F1 Mac check results:
1. The script's lines under "For the check's results" (step 3):
2. Dry run, Accepted and Refused counts:
3. First sync, from "Done:" onwards, and any "failed" lines:
4. Second sync, "Done:" line:
5. Did the SharePoint link open the file?
6. status, "last sync" line:
7. Steps 10 and 11, if done:
```
