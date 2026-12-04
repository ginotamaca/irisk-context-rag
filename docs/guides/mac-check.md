# Mac check: light and dark, and Back to top

The current Mac check, the "Light and dark" row under "Pending Mac checks" in [the future plan](../future-implementation-plan.md). Each new check replaces this file. GitHub Copilot's agent mode runs it, as [`copilot-mac-check.md`](copilot-mac-check.md) explains.

It checks two additions to the search page: a button that switches between light and dark, and a **Back to top** button. Copilot runs the tests and one short check. You start `serve`, try the page in Chrome, and stop `serve`. Copilot fills in the [results](#results).

- **What changes:** nothing on the Mac but the code. No new Python package. The page's built files come in the download, under `src/irisk_context_rag/web/static/`.
- **Code:** the latest `master`, from the repo page's **Download ZIP** button.
- **Your documents:** the page shows passages from them in Chrome. Copilot never asks for a search, so it sees none of their text, and the results hold none.

## Before you start

**Stop serve.** If `irisk-rag serve` is running in a Terminal window, press **Ctrl+C** there, so the new code is the one that runs.

Then go on from step 2 of [`copilot-mac-check.md`](copilot-mac-check.md), which downloads the code.

## Steps for Copilot

Run each command in the workspace's folder, exactly as written. Never run `irisk-rag serve`, `start` or `stop` yourself: I start and stop `serve` in steps 2 and 5.

### 1. Set up and run the tests

```sh
uv run scripts/mac_setup.py --tests 2>&1 | tail -n 8
```

It takes a few minutes, and should end with `Ready.`. Note the lines starting with `pytest:`, `-m models:` and `-m qdrant:`. If a line reports failures, show me only that line and stop.

### 2. My turn: start serve

Stop, and tell me: "Your turn. In VS Code, choose Terminal → New Terminal and run the command below. Leave it running. Paste me its line starting `The search page is at` and, when it appears, the line starting `Scheduled sync from`." Give me this command:

```sh
uv run irisk-rag serve
```

Wait until I paste the lines. Note the port in the address I pasted: 8080, unless `mac-setup.txt` sets another `api_port`.

### 3. The page's files

With the port from step 2 in place of 8080:

```sh
for p in / /assets/color-scheme.js /assets/index.js /assets/index.css; do curl -s -o /dev/null -w "%{http_code} %{content_type} $p\n" "http://127.0.0.1:8080$p"; done
```

Each line should start with `200`, and name `text/html`, `text/javascript`, `text/javascript` and `text/css` in that order.

### 4. My turn: the page in Chrome

Stop, and show me this list. Wait until I answer each item with yes or no, and a few words if something looked wrong.

> Open the page's address in **Chrome**: `http://127.0.0.1:8080/`, with your port.
>
> a. The page is light or dark as your Mac is: Apple menu → **System Settings** → **Appearance**. (If you have used the page's button before, it keeps your choice instead.)
> b. Click the round sun or moon button at the top right, beside **Document search**. The page switches: dark is a near-black blue background with light text, like GitHub's dark mode. Click it again: back to light.
> c. Switch to dark. Search a question one of your documents answers. The question box, the file type ticks, the passages and the **Open in SharePoint** links are all easy to read.
> d. Still in dark, press **Cmd+R** to reload. The page stays dark, and doesn't flash white first.
> e. Make the window short, or search something with many passages, so the page scrolls. Scroll down: a **Back to top** button appears at the bottom right. Click it: the page glides back to the top, and the button goes away.
> f. Leave the page light or dark as you prefer. Close the tab and open the address again: it comes back the way you left it.

### 5. My turn: stop serve

Stop, and tell me: "Press Ctrl+C in the terminal where serve runs, and paste me its last line." It should start with `Stopped the search page, the API and the scheduled sync.`

### 6. Results

Fill in the block below and show it to me.

## Results

```text
Light and dark Mac check results:
1. Tests (step 1): the pytest, -m models and -m qdrant lines:
2. serve (step 2): the "Scheduled sync from" line:
3. Page files (step 3): the four lines:
4. Chrome (step 4): a, b, c, d, e, f: yes or no each, and a few words where no:
5. Anything else that looked wrong, in a few words, without document text:
6. Ctrl+C (step 5): the last line:
```

## Afterwards

- **Your choice of light or dark** is kept by Chrome for the page's address. Another browser, or another port, starts from the Mac's setting again.
- **The hourly sync:** start `serve` again when you want it, in Terminal: `uv run irisk-rag serve`.
