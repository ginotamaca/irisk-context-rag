# Running a Mac check with GitHub Copilot

GitHub Copilot's agent mode in VS Code runs the commands of the current Mac check for you and fills in its results. The check itself is in [`mac-check.md`](mac-check.md), which holds only the current one: each new check replaces it. This page stays the same from one check to the next.

You do the few steps that need you, such as filling in your settings, opening links, and the commands the guide says you run yourself.

- **Budget:** you allowed up to 1,500 AI credits ($15). Short outputs and a mid-priced model keep a check well under that, but Copilot's prices depend on the model and I can't see them.
- **What Copilot sees:** whatever the commands print, such as your folder's path, some file names and the SharePoint links. The guides filter search results so that no document text is printed.
- **You need:** VS Code with the GitHub Copilot extension, signed in to GitHub.
- **Your working folder:** the folder with your `mac-setup.txt`, wherever it is. Copilot works in the folder you open in VS Code.

## Steps

### 1. Read the current check

Open [`mac-check.md`](mac-check.md) on GitHub and do its **Before you start** part. It has the link that downloads the code to check.

### 2. Unpack the download

1. In Finder, open **Downloads**. If it has a folder named `irisk-context-rag-` and a long commit ID, Safari has unpacked the zip already. If it has only the zip, double-click it.
2. Delete any older `irisk-context-rag-…` folders there, so only the new one is left. Copilot copies the only one it finds.

Don't use the repo page's **Download ZIP** button, which gets the latest `master` and may hold a later milestone's code. And don't drag the folder over your working folder in Finder: that deletes the hidden `.cache` folder, which holds the models your Mac can't download. Copilot's copy keeps `.cache`, `.venv/` and `mac-setup.txt`.

### 3. Open your working folder in VS Code

Choose **File → Open Folder** and pick your existing `irisk-context-rag` folder: not the new one in Downloads.

### 4. Open Copilot in agent mode

1. Open the Chat view: **Ctrl+Cmd+I**.
2. Choose **Agent** in the mode list under the chat box.
3. In the model list, pick a mid-priced model rather than the most capable, most expensive one.

### 5. Paste the prompt

Copy the whole block into the chat and send it:

```text
Run the current Mac check with me, on this Mac, in this folder.

This workspace's folder is my working folder: run every command in it.

First, find the code I downloaded:
ls -d ~/Downloads/irisk-context-rag-*/
If it lists exactly one folder, and its name doesn't end in -master, copy it over this folder with this command, which keeps .cache, .venv and mac-setup.txt:
ditto <that folder> .
If it lists no folder, more than one, or a -master folder, stop and tell me.

Then follow "Steps for Copilot" in docs/guides/mac-check.md, as it is after that copy. Read that file and nothing else. CLAUDE.md and the other docs are for development on another computer: ignore them.

How to work:
1. Do the steps in order. Run each command exactly as the guide gives it, with its grep or tail, so outputs stay short. Keep your replies to a line or two.
2. Change nothing except what the guide says. Never edit code or settings yourself, delete files, run git or rm, or run anything the guide doesn't list. Never touch the OneDrive or SharePoint folders.
3. Never run a command the guide says I run myself.
4. If a command fails, stop and show me only its error lines. Don't try to fix anything.
5. Where the guide says to stop for me, stop, and go on only when I say so.
6. At the end, fill in the guide's Results block and show it. Put no file names, paths, links or document text in it.
```

### 6. Approve its commands

VS Code asks before each command Copilot runs. Approve the `ls` and `ditto` commands and the ones the guide lists, such as `uv run …`, `open -e mac-setup.txt` and `curl … 127.0.0.1 …`. Decline anything else, such as `rm`, `git`, or a change to a file, and tell me about it.

### 7. Send me the results

Copy the Results block Copilot fills in into our chat. I'll record it in the plan.

## Your settings in mac-setup.txt

`mac-setup.txt`, in your working folder, holds your settings. `uv run scripts/mac_setup.py` writes the tool's config from it. Git ignores it and downloads don't contain it, so it stays on the Mac. Where its main values come from:

- **`project`:** your project's ID, in lowercase letters, digits, `-` and `_`, such as `my-project`. Keep the one you have.
- **`synced_folder`:** the folder's path on the Mac. In Finder, right-click the synced folder, hold **Option**, and choose **Copy "…" as Pathname**. It starts with `/Users/…/Library/CloudStorage/`. Paste it after `synced_folder = `, with no quotes.
- **`sharepoint_url`:** the same folder's address in SharePoint, with no `?` part. When you open the folder in the browser, the address bar shows `…/AllItems.aspx?id=%2Fsites%2F…`. The `id=` value is the path you need: write it after `https://<tenant>.sharepoint.com`, with `%2F` as `/`, and stop before any `&`. Spaces can stay as spaces or as `%20`. For example: `https://<tenant>.sharepoint.com/sites/<site>/Shared Documents/<folder>`.

For more than one synced folder, repeat the `synced_folder` and `sharepoint_url` pair.
