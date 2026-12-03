# Switching the synced SharePoint folder on the Mac

How to point the Mac's index at another SharePoint folder, with GitHub Copilot's agent mode running the commands. You change two settings and confirm the removal yourself. Copilot does the rest and fills in the [results](#results).

- **What changes:** `mac-setup.txt` names the new folder, so syncs read it instead of the old one. A sync leaves the documents of a folder taken out of the config, so the new command `irisk-rag sources prune` removes the old folder's 113 documents first. The 12 other documents in your project, indexed before F1 without a SharePoint link, stay.
- **Code:** commit `6c9424e`: F2's code plus `sources prune` (from `508e1a7`) and this guide, downloaded by the link in step 3. The tests run first, so this is also the command's Mac check.
- **Budget:** about what the F1 check used. The outputs are kept short, and a mid-priced model is enough.
- **What Copilot sees:** what the commands print, such as counts, your folder's path and the SharePoint links. The search prints only links, with no document text.
- **To undo:** put the old two settings back and go through this again. The sync then indexes the old folder again, in about 4 minutes.

## Before you start

### 1. Sync the new folder to the Mac

In SharePoint, open the new folder and click **Sync**, or **Add shortcut to My files**, as you did for the old one in F1. Wait until it appears in Finder. Its files can stay cloud-only: the first sync makes OneDrive download them.

### 2. Stop serve

If `irisk-rag serve` is running in a Terminal window, press **Ctrl+C** there. It would keep syncing the old folder until it starts again.

### 3. Download the code

1. Open this link on the Mac. It downloads the commit as a zip: https://github.com/ginotamaca/irisk-context-rag/archive/6c9424e35e49fdaf34c4b13036eaff4858d5fb8f.zip
2. In Finder, open **Downloads**. If it has a folder `irisk-context-rag-6c9424e35e49fdaf34c4b13036eaff4858d5fb8f`, Safari has unpacked it already. If it has only the zip, double-click the zip. Leave the folder there: Copilot copies it over your working folder.

Don't use the repo page's **Download ZIP** button, which gets the latest `master` and may hold a later milestone's code. And don't drag the folder over yours in Finder: that deletes the hidden `.cache` folder, which holds the models.

### 4. Open Copilot

1. In VS Code, choose **File → Open Folder** and pick your existing `irisk-context-rag` folder, wherever it is: not the new one in Downloads.
2. Open the Chat view with **Ctrl+Cmd+I**, choose **Agent** in the mode list, and pick a mid-priced model.

### 5. Paste the prompt

Copy the whole block into the chat and send it:

```text
Switch the synced SharePoint folder on this Mac with me, in this folder.

This workspace's folder is my working folder. Run every command in it.

First, run this command. It copies the new code over the folder and keeps .cache, .venv and mac-setup.txt:
ditto ~/Downloads/irisk-context-rag-6c9424e35e49fdaf34c4b13036eaff4858d5fb8f .
If it fails, or that folder isn't there, stop and tell me.

Then follow "Steps for Copilot" in docs/guides/switch-synced-folder.md, as it is after that copy. Read that file and nothing else. CLAUDE.md and the other docs are for development on another computer: ignore them.

How to work:
1. Do the steps in order. Run each command exactly as the guide gives it, with its grep or tail, so outputs stay short. Keep your replies to a line or two.
2. Change nothing except what the guide says. Never edit code or settings yourself, delete files, run git or rm, or run anything the guide doesn't list. Never touch the OneDrive or SharePoint folders.
3. Never run irisk-rag sources prune without --dry-run: I run that one myself, in step 6.
4. If a command fails, stop and show me only its error lines. Don't try to fix anything.
5. Where the guide says to stop for me, stop, and go on only when I say so.
6. At the end, fill in the Results block from the guide and show it. Put no file names, paths, links or document text in it.
```

VS Code asks before each command Copilot runs. Approve the `ditto` command, `open -e mac-setup.txt` and the `uv run …` commands. Decline anything else, such as `rm`, `git` or a change to a file, and tell me about it.

## Your two new settings

When Copilot opens `mac-setup.txt`, replace the values of these two lines with the new folder's, and save. Leave the other lines as they are.

- **`synced_folder`:** the new folder's path on the Mac. In Finder, right-click it, hold **Option**, and choose **Copy "…" as Pathname**. It starts with `/Users/…/Library/CloudStorage/`. Paste it after `synced_folder = `, with no quotes.
- **`sharepoint_url`:** the new folder's address in SharePoint, with no `?` part. When you open the folder in the browser, the address bar shows `…/AllItems.aspx?id=%2Fsites%2F…`. The `id=` value is the path you need: write it after `https://<tenant>.sharepoint.com`, with `%2F` as `/`, and stop before any `&`. Spaces can stay as spaces or as `%20`. For example: `https://<tenant>.sharepoint.com/sites/<site>/Shared Documents/<folder>`.

If `mac-setup.txt` has more than one `synced_folder` pair, change only the old folder's pair.

## Steps for Copilot

Run each command in the workspace's folder, exactly as written.

### 1. Settings

Tell me: "Change synced_folder and sharepoint_url in mac-setup.txt to the new folder's, as 'Your two new settings' in the guide explains. Save it, and tell me when you're done." Then run:

```sh
open -e mac-setup.txt
```

Stop, and wait until I say I'm done.

### 2. Write the config

```sh
uv run scripts/mac_setup.py 2>&1 | grep -E "^Config:|^  The old one|needs fixing|^  - |^\[(warn|fail)|^Synced folders:|^Ready|^Some of it"
```

It should print a line starting `Config: updated`, and `Ready.`. If it says the config `already has these settings`, `mac-setup.txt` wasn't changed: stop and tell me. If it lists lines to fix, show them to me and stop.

### 3. Tests

```sh
uv run scripts/mac_setup.py --tests 2>&1 | tail -n 8
```

It takes a few minutes, and should end with `Ready.`. Note the lines starting with `pytest:`, `-m models:` and `-m qdrant:`.

### 4. Qdrant

```sh
uv run irisk-rag status 2>&1 | grep -E "^Qdrant service:"
```

If it says `stopped`, ask me first, then run `uv run irisk-rag start`. It starts Qdrant in the background, reachable only from this Mac, and `uv run irisk-rag stop` stops it and keeps the index.

### 5. What will be removed

```sh
uv run irisk-rag sources prune --dry-run 2>&1 | tail -n 3
```

It reads the index and removes nothing. Show me its `To remove:` line. It should say 1 folder and about 113 documents, and that the project's other documents stay. If it says `Nothing to remove`, stop and tell me.

### 6. My turn: the removal

Stop, and tell me: "Your turn. In VS Code, choose Terminal → New Terminal and run the command below. Check that the folder it lists is the old one, answer y, and paste me its last line." Give me this command:

```sh
uv run irisk-rag sources prune
```

Wait until I paste a line starting `Removed`.

### 7. What the sync will read

```sh
uv run irisk-rag sync --dry-run 2>&1 | grep -E "Accepted:|^Refused \(|Not found|no file to index|^Note:"
```

Note the `Accepted:` line and the `Refused` count. If it says `Not found`, stop and tell me: the path in `mac-setup.txt` is wrong, or OneDrive isn't syncing the folder.

### 8. First sync

```sh
uv run irisk-rag sync 2>&1 | grep -E "^(Done:|Indexing took|Note:)|^  failed |Not found|no file to index"
```

OneDrive downloads each cloud-only file as the sync reads it, so this can take many minutes: wait for it. Note the `Done:` and `Indexing took` lines, and how many lines start with `failed`.

### 9. Open a result in SharePoint

Ask me for a question that one of the new folder's documents answers. Then run this, with my question in the quotes:

```sh
uv run irisk-rag search "<my question>" 2>&1 | grep -m 3 "https://"
```

Stop, and ask me to Cmd-click the first link and tell you whether SharePoint opened the file, in the new folder.

### 10. Status

```sh
uv run irisk-rag status 2>&1 | grep -E "documents:|last sync:"
```

### 11. Results

Fill in the block below and show it to me.

## Results

```text
Folder switch results:
1. Config (step 2): updated? Any [warn] or [fail] line, without paths:
2. Tests (step 3): the pytest, -m models and -m qdrant lines:
3. Qdrant (step 4): running, or started in step 4:
4. Prune dry run (step 5): the "To remove" line:
5. Prune (step 6): the "Removed" line:
6. Sync dry run (step 7): the Accepted line, and the Refused count:
7. First sync (step 8): the Done and "Indexing took" lines, and how many failed:
8. Search (step 9): did the first link open the file in the new folder in SharePoint?
9. Status (step 10): the documents and last sync lines:
```

## Afterwards

- **The hourly sync:** start `serve` again in Terminal when you want it, as in the F2 check: `uv run irisk-rag serve`. It syncs the new folder.
- **The old folder:** the tool no longer reads it. Whether the Mac keeps syncing it is your call, in the OneDrive app. Never delete its files in Finder: the sync is two-way, so that deletes them in SharePoint too.
- **Send me the results** in our chat, and I'll record them in the plan.
