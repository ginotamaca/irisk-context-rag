# Mac check: the search page's SharePoint folder list

The current Mac check, for the "SharePoint folder" row under "Pending Mac checks" in [the future plan](../future-implementation-plan.md). Each new check replaces this file. GitHub Copilot's agent mode runs it, as [`copilot-mac-check.md`](copilot-mac-check.md) explains.

The search page now has a **SharePoint folder** list under **Project**. It searches one folder and its subfolders, shows under the list where that folder is in SharePoint, and has an **Open folder in SharePoint** link. Copilot runs the tests and a script, `scripts/folder_check.py`, which checks the list and searches every folder through `serve`'s API, printing counts but no names. You try the page in Chrome. Copilot fills in the [results](#results).

- **What changes:** only the code. Nothing outside the folder, and no setting.
- **Code:** the latest `master`, from the repo page's **Download ZIP** button.
- **Still pending afterwards:** Copilot itself searching through MCP, until your organisation's admins turn on **MCP servers in Copilot**.

## Before you start

1. **Stop serve.** If `irisk-rag serve` is running in a terminal, press **Ctrl+C** there, so the new code is the one that runs.
2. **What to approve.** Only the guide's commands: `ditto`, `uv run …`. Decline anything else, such as a change to a file, `rm` or `git`.

Then go on from step 2 of [`copilot-mac-check.md`](copilot-mac-check.md), which downloads the code.

## Steps for Copilot

Run each command in the workspace's folder, exactly as written. Never run `irisk-rag serve`, `start` or `stop` yourself: I start `serve` in step 2. Don't use MCP tools or change any config: this check uses only the terminal. If VS Code reports that a server named `mantine` or `irisk-rag` failed to start, ignore it.

### 1. Set up and run the tests

```sh
uv run scripts/mac_setup.py --tests 2>&1 | tail -n 8
```

It takes a few minutes, and should end with `Ready.`. Note the lines starting with `pytest:`, `-m models:` and `-m qdrant:`. If a line reports failures, show me only that line and stop.

### 2. My turn: start serve

Stop, and tell me: "Your turn. In VS Code, choose Terminal → New Terminal and run the command below. Leave it running: it opens the search page in your browser. Paste me the line starting `Scheduled sync from` when it appears." Give me this command:

```sh
uv run irisk-rag serve
```

Wait until I paste the line.

### 3. Check the folder list and its searches

```sh
uv run scripts/folder_check.py
```

It takes up to a minute, as the first search loads the models. It should end with `Result: as expected.` Show me its output.

### 4. My turn: the page in Chrome

Stop, and tell me the following, word for word. Then wait for my answers, and note them.

"Your turn, in Chrome, on the search page that serve opened. If it isn't open, go to http://127.0.0.1:8080/ in Chrome.

a. Under **Project** is **SharePoint folder**, showing **All folders**. Does the line under it show where your synced folder is in SharePoint: the site, the library and the folder? If you also have documents indexed without a SharePoint link, it adds how many are not from SharePoint.
b. Click **Open folder in SharePoint** under it. Does your synced folder open in SharePoint?
c. Open the **SharePoint folder** list. Are your synced folder's subfolders listed, under its place in SharePoint? If the script's `Folders:` line said 0, your folder has no subfolders: answer 'no subfolders' and skip d to f.
d. Pick a subfolder. Does the line under the list now end with that subfolder and its number of documents? Does **Open folder in SharePoint** open that subfolder?
e. With the subfolder still picked, ask a question and press **Search**. Are the results from that subfolder, as far as you can tell? Open a result's **Open in SharePoint** link if you're unsure.
f. Reload the page. Is the subfolder still picked, with the same results?"

### 5. Results

Fill in the block below and show it to me.

## Results

```text
SharePoint folder check results:
1. Tests (step 1): the pytest, -m models and -m qdrant lines:
2. serve (step 2): the "Scheduled sync from" line, up to "Its output":
3. Script (step 3): the "Approved folders" line; the "Folders" line; the "Searched" line; the Result line:
4. All folders (step 4 a, b): the place shown, right or wrong; the synced folder opened in SharePoint, yes or no:
5. A subfolder (step 4 c, d): subfolders listed, yes, no or no subfolders; the place ended with the subfolder, yes or no; the subfolder opened in SharePoint, yes or no:
6. Search and reload (step 4 e, f): results from the subfolder, yes or no; still picked after a reload, yes or no:
7. Anything else that looked wrong, in a few words, without names or document text:
```

## Afterwards

- **serve:** leave it running for the hourly sync and the search page, or stop it with Ctrl+C.
- **Copilot through MCP:** if your organisation's admins turn on **MCP servers in Copilot**, tell me, and I'll write a short check of that.
