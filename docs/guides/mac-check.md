# Mac check: F4's MCP server through a script, and Markdown, text and Word links

The current Mac check, for the "F4" and "Markdown, text and Word links" rows under "Pending Mac checks" in [the future plan](../future-implementation-plan.md). Each new check replaces this file. GitHub Copilot's agent mode runs it, as [`copilot-mac-check.md`](copilot-mac-check.md) explains.

The last check stopped because your organisation turns MCP servers off in Copilot. So this one doesn't use Copilot's MCP. A script, `scripts/mcp_check.py`, stands in for an AI agent's client: it starts the MCP server as Copilot would, searches your documents through it over stdio and HTTP, and prints counts, citations and links, never document text. Copilot runs it in the terminal, which the policy doesn't affect. You start and stop `serve`, give a question, and open two links. Copilot fills in the [results](#results).

- **What changes:** only the code. Nothing outside the folder, and no MCP setting.
- **Code:** the latest `master`, from the repo page's **Download ZIP** button.
- **Still pending afterwards:** Copilot itself searching through MCP, until your organisation's admins turn on **MCP servers in Copilot**.

## Before you start

1. **Stop serve.** The last check left `irisk-rag serve` running in a VS Code terminal. Press **Ctrl+C** there, so the new code is the one that runs.
2. **What to approve.** Only the guide's commands: `ditto`, `uv run …`. Decline anything else, such as a change to a file, `rm` or `git`.

The `irisk-rag` entry the last check added to Copilot's `mcp-config.json` can stay: it does nothing while the policy is off, and it's ready if your admins turn it on.

Then go on from step 2 of [`copilot-mac-check.md`](copilot-mac-check.md), which downloads the code.

## Steps for Copilot

Run each command in the workspace's folder, exactly as written. Never run `irisk-rag serve`, `start` or `stop` yourself: I do that in steps 2 and 4. Don't use MCP tools or change any config: this check uses only the terminal. If VS Code reports that a server named `mantine` or `irisk-rag` failed to start, ignore it.

### 1. Set up and run the tests

```sh
uv run scripts/mac_setup.py --tests 2>&1 | tail -n 8
```

It takes a few minutes, and should end with `Ready.`. Note the lines starting with `pytest:`, `-m models:` and `-m qdrant:`. If a line reports failures, show me only that line and stop.

### 2. My turn: start serve

Stop, and tell me: "Your turn. In VS Code, choose Terminal → New Terminal and run the command below. Leave it running. Paste me its line starting `MCP for AI agents is at` and, when it appears, the line starting `Scheduled sync from`." Give me this command:

```sh
uv run irisk-rag serve
```

Wait until I paste both lines.

### 3. Search through MCP, with serve running

Stop, and ask me: "Give me a question that one of your documents answers." Wait for it.

Run this, with my question in place of `QUESTION`, inside the single quotes. If my question contains a `'`, leave it out.

```sh
uv run scripts/mcp_check.py 'QUESTION'
```

It takes up to a minute, as the MCP server loads the models. It should end with `Result: as expected.` Show me its output, except the two lines starting `Open this`.

Then stop, and tell me: "Open the link on the first line starting `Open this` in the terminal: it's to an `.md`, `.txt` or `.docx` file. Does it open in the browser rather than downloading: a Markdown or text file in SharePoint's viewer, a Word file in Word for the web? Then open the link on the second line starting `Open this`, if there is one. Does it open the file in SharePoint?" Note my answers.

### 4. My turn: stop serve and Qdrant

Stop, and tell me: "Press Ctrl+C in the terminal where serve runs, then run `uv run irisk-rag stop` in it. Tell me whether the last line after Ctrl+C starts with `Stopped the search page`, and the last line of stop with `Stopped.`" Wait until I answer. Don't ask me to paste stop's line: it names a folder.

### 5. Search through MCP, with everything stopped

Run the same command as in step 3, with the same question:

```sh
uv run scripts/mcp_check.py 'QUESTION'
```

It should show `Qdrant stopped`, a search message saying the Qdrant service isn't running and not to start it, `Qdrant after the search: stopped`, HTTP with no answer, and end with `Result: as expected.` Show me its output. Don't start anything yourself.

### 6. Results

Fill in the block below and show it to me.

## Results

```text
F4 script check results:
1. Tests (step 1): the pytest, -m models and -m qdrant lines:
2. serve (step 2): the port in the MCP line; the "Scheduled sync from" line:
3. With serve running (step 3): the stdio protocol; the five tools listed, yes or no; the Projects line; the Service line; the number of results; the get_chunk line; the Links line; the HTTP line's protocol and "the same results as stdio"; the Result line:
4. Links (step 3): the first link's file type; it opened in the browser, yes, no (downloaded) or no such link; the second link opened the file in SharePoint, yes, no or no such link:
5. Stopped (step 4): Ctrl+C's and stop's lines as expected, yes or no:
6. With everything stopped (step 5): the Service line; the search's message, in a few words; Qdrant after the search; the HTTP line; the Result line:
7. Anything else that looked wrong, in a few words, without document text:
```

## Afterwards

- **The hourly sync:** start `serve` again when you want it, in Terminal: `uv run irisk-rag serve`.
- **Copilot through MCP:** if your organisation's admins turn on **MCP servers in Copilot**, the `irisk-rag` entry already in Copilot's config lets any workspace's Copilot chat search your documents while `serve` runs. Tell me, and I'll write a short check of that.
