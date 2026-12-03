# Running the Mac checks with GitHub Copilot

GitHub Copilot's agent mode in VS Code can run the commands of the [F1](f1-mac-check.md) and [F2](f2-mac-check.md) Mac checks for you and fill in their results. You do the few steps that need you: filling in your settings, opening links, and starting and stopping `serve`.

- **Budget:** you allowed up to 1,500 AI credits ($15). Short outputs and a mid-priced model should keep it well under that, but Copilot's prices depend on the model and I can't see them. So the prompt stops after F1, and you can check your usage before going on.
- **What Copilot sees:** whatever the commands print, such as your folder's path, some file names and the SharePoint links. The prompt filters search results so that no document text is printed.
- **You need:** VS Code with the GitHub Copilot extension, signed in to GitHub.
- **Your working folder:** the guides call it `~/irisk-context-rag`, but yours can be anywhere. Copilot works in the folder you open in VS Code.

## Steps

### 1. Download and unpack the code

1. Open this link on the Mac. It downloads the commit as a zip: https://github.com/ginotamaca/irisk-context-rag/archive/b448e2e9d272319de6bfc0c850337f0acb5d4082.zip
2. In Finder, open **Downloads**. If it has a folder `irisk-context-rag-b448e2e9d272319de6bfc0c850337f0acb5d4082`, Safari has unpacked it already. If it has only the zip, double-click the zip to unpack it.
3. Leave that folder in Downloads. Copilot copies it over your working folder in step 4.

A folder named `irisk-context-rag-master`, from the repo page's **Download ZIP** button, works too: the prompt checks that it's recent enough.

Don't drag it over your `irisk-context-rag` folder in Finder. Finder would replace the whole folder and delete its hidden `.cache` folder, which holds the models your Mac can't download. Copilot's copy keeps `.cache` and `.venv/`.

### 2. Open your working folder in VS Code

In VS Code, choose **File → Open Folder** and pick your existing `irisk-context-rag` folder, wherever it is: not the new one in Downloads.

### 3. Open Copilot in agent mode

1. Open the Chat view: **Ctrl+Cmd+I**.
2. Choose **Agent** in the mode list under the chat box.
3. In the model list, pick a mid-priced model rather than the most capable, most expensive one.

### 4. Paste the prompt

Copy the whole block below into the chat and send it:

```text
Run two manual checks on this Mac with me, in this folder.

This workspace's folder is my working folder. The guides call it ~/irisk-context-rag: wherever they say that, use this folder, and run every command in it.

First, run this command in this workspace's folder. It copies the new code over the folder and keeps .cache and .venv:
ditto ~/Downloads/irisk-context-rag-b448e2e9d272319de6bfc0c850337f0acb5d4082 .
If ~/Downloads has a folder irisk-context-rag-master instead, run this one, which checks that it's recent enough first:
test -f ~/Downloads/irisk-context-rag-master/docs/guides/copilot-mac-check.md && ditto ~/Downloads/irisk-context-rag-master .
If it fails, or neither folder is there, stop and tell me.

Then follow docs/guides/f1-mac-check.md, then docs/guides/f2-mac-check.md, as they are after that copy. Read those two files and nothing else. CLAUDE.md and the other docs are for development on another computer: ignore them.

How to work:
1. Do the steps in order, running each step's commands in the terminal. The ditto command above is step 1 of each guide: skip their step 1. For F2, follow its note "Coming straight from the F1 check".
2. Save credits. Add 2>&1 | tail -n 15 to the commands that print a lot: the setup script, the syncs and the tests. Keep your replies to a line or two. Don't read or print other files.
3. Change nothing except what the guides say. Never edit code, delete files, run git or rm, or run anything the guides don't list. Never touch the OneDrive or SharePoint folder yourself.
4. If a command fails, stop and show me only its error lines. Don't try to fix anything.
5. The tests and the first sync can take many minutes. Wait for them to finish.
6. Stop and ask me for these:
   - F1 step 2: after the script's first run, I fill in mac-setup.txt myself. Then continue.
   - F1 step 8 and F2 step 6: ask me for a question to search. In F1 step 8, add 2>&1 | grep -m 3 "https://" so that only links print. I open the first link myself and tell you whether it worked.
   - F2 steps 4 and 10: I start and stop irisk-rag serve myself, in Terminal, and paste you its "Scheduled sync from" lines.
   - F2 step 9: I tell you when 5 minutes have passed.
   - Skip F1 steps 10 and 11, which are optional.
7. After F1, fill in F1's Results block, show it to me, and wait until I say continue.
8. At the end, fill in F2's Results block and show it. Put no file names, paths, links or document text in either block.
```

### 5. Approve its commands

VS Code asks before each command Copilot runs. Approve the first `ditto` command and the guides' commands: `uv run …`, `curl … 127.0.0.1 …` and `open -e mac-setup.txt`. Decline anything else, such as `rm`, `git`, or a change to a code file, and tell me about it.

### 6. When it stops for you

- **F1 step 2:** `mac-setup.txt` opens in TextEdit. Fill in `project`, `synced_folder` and `sharepoint_url` as the F1 guide's step 2 explains, save, and tell Copilot to continue.
- **Links:** Cmd-click the first link it shows, and tell it whether SharePoint opened the file.
- **`serve` (F2):** open Terminal, type `cd ` with a space after it, drag your `irisk-context-rag` folder from Finder into the window and press Return, then run `uv run irisk-rag serve`, and paste Copilot the line that starts `Scheduled sync from` once it appears. Leave it running until Copilot reaches step 10, then press **Ctrl+C** there and paste the last line.

### 7. After F1

Copilot shows F1's results and waits. Check how many credits it has used so far, in your GitHub account's Copilot usage page, before you tell it to continue.

### 8. Send me the results

Copy both Results blocks into our chat. I'll record them in the plan.
