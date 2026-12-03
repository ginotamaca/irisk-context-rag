# Mac check: F3, the search page

The current Mac check, the "F3" row under "Pending Mac checks" in [the future plan](../future-implementation-plan.md). Each new check replaces this file. GitHub Copilot's agent mode runs it, as [`copilot-mac-check.md`](copilot-mac-check.md) explains.

It checks the search page that `irisk-rag serve` now shows, on the Mac, which has no Node.js. Copilot runs the tests and two short checks. You start `serve`, try the page in Safari, and stop `serve`. Copilot fills in the [results](#results).

- **What changes:** nothing on the Mac but the code. F3 adds no Python package. The page's built files come in the download, under `src/irisk_context_rag/web/static/`.
- **Code:** the latest `master`, from the repo page's **Download ZIP** button. It holds F3's code.
- **Your documents:** the page shows passages from them in Safari. Copilot never asks for a search, so it sees none of their text, and the results hold none.

## Before you start

**Stop serve.** If `irisk-rag serve` is running in a Terminal window, press **Ctrl+C** there, so the new code is the one that runs.

Then go on from step 2 of [`copilot-mac-check.md`](copilot-mac-check.md), which downloads the code.

## Steps for Copilot

Run each command in the workspace's folder, exactly as written. Never run `irisk-rag serve`, `start` or `stop` yourself: I start and stop `serve` in steps 2 and 5.

### 1. Set up and run the tests

```sh
uv run scripts/mac_setup.py --tests 2>&1 | tail -n 8
```

It takes a few minutes, and should end with `Ready.`. Note the lines starting with `pytest:`, `-m models:` and `-m qdrant:`. The `pytest` run includes a check that the page's built files match its sources in this download. If a line reports failures, show me only that line and stop.

### 2. My turn: start serve

Stop, and tell me: "Your turn. In VS Code, choose Terminal → New Terminal and run the command below. Leave it running. Paste me its line starting `The search page is at`, whether a browser opened the page by itself, and, when it appears, the line starting `Scheduled sync from`." Give me this command:

```sh
uv run irisk-rag serve
```

Wait until I paste the lines. The `Scheduled sync from` line should say `done`. Note the port in the address I pasted: 8080, unless `mac-setup.txt` sets another `api_port`.

### 3. The page's files

With the port from step 2 in place of 8080:

```sh
for p in / /assets/index.js /assets/index.css; do curl -s -o /dev/null -w "%{http_code} %{content_type} $p\n" "http://127.0.0.1:8080$p"; done
```

Each line should start with `200`, and name `text/html`, `text/javascript` and `text/css` in that order.

### 4. My turn: the page in Safari

Stop, and show me this list. Wait until I answer each item with yes or no, and a few words if something looked wrong.

> Open the page's address in **Safari**: `http://127.0.0.1:8080/`, with your port. If `serve` opened it in another browser, copy the address into Safari.
>
> a. The page shows **Document search**, and **Project** shows your project.
> b. The footer at the bottom says `Last sync:`, a time, and `completed`.
> c. Type a question one of your documents answers, and press Enter. Passages appear, each with a file name, its place in the file, a modified date and **Open in SharePoint**.
> d. Click **Open in SharePoint** on the first passage. SharePoint opens that file, in a new tab.
> e. Tick one file type your folder holds, such as **PDF** or **Word**, and press **Search**. Only that type's files are listed.
> f. Press Safari's **Back** button. The search from c comes back, with its passages.
> g. If a passage has **Show the full passage** under it, click it: more of the passage appears. If none has it, answer "not offered".

### 5. My turn: stop serve

Stop, and tell me: "Press Ctrl+C in the terminal where serve runs, and paste me its last line." It should start with `Stopped the search page, the API and the scheduled sync.`

### 6. Results

Fill in the block below and show it to me.

## Results

```text
F3 Mac check results:
1. Tests (step 1): the pytest, -m models and -m qdrant lines:
2. serve (step 2): did a browser open the page by itself, and which? The "Scheduled sync from" line:
3. Page files (step 3): the three lines:
4. Safari (step 4): a, b, c, d, e, f, g: yes or no each, and a few words where no:
5. Anything else that looked wrong, in a few words, without document text:
6. Ctrl+C (step 5): the last line:
```

## Afterwards

- **The hourly sync:** start `serve` again when you want it, in Terminal: `uv run irisk-rag serve`. It opens the search page each time, and `--no-browser` stops that.
- **Bookmarks:** the page's address holds the search, so a bookmark of a results page runs that search again while `serve` runs.
