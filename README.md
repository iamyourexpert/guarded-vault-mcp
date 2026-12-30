# guarded-vault-mcp

An MCP server that lets an AI agent use an Obsidian vault within limits that you set.

**Status: beta.** Make a backup of your vault before you use it. No person from outside the project has reviewed the code yet, and
it was made with the help of an AI model. If you can review it, see [SECURITY.md](SECURITY.md).

This is a community project. It is not made or supported by Obsidian or Anthropic.

## What it does

- You decide for each folder and note: no access, read only, or read and write.
- For each tool you decide: allow, ask me first, or block. A new setup asks you before each edit of a note, except in the
  agent's own folder `Agent/`.
- The agent has no tool to delete, move or rename a note, and none that reaches the settings.
- The agent can search the notes that it may read, and no others.
- Notes that seem to hold a password, a key or a card number are not given to the agent.
- The agent cannot add scripts, or images that load from the web. Scripts that are in a note stay as they are.
- Text from the web can mislead an agent, so you are asked before it changes notes outside its own folder.
- Each change keeps a copy of the note as it was.

## Set it up

You need Python 3.12 or newer, or [uv](https://docs.astral.sh/uv/), which brings its own.

1. Install the program: `uv tool install guarded-vault-mcp` or `pip install guarded-vault-mcp`
2. Answer a few questions: `guarded-vault-mcp setup`

`setup` asks where your notes are, which folders the agent must never see, what it may do with the other notes, whether it can
search the web, and which app you use. It finds your vault, your daily notes, your templates and your TaskNotes folder in the
settings of Obsidian. Then it shows what the answers mean. After your yes, it saves the settings file outside your vault and
adds the server to the app:

| App | What `setup` does |
| --- | --- |
| Claude Code | Adds the server for all your projects, with `claude mcp add` |
| Claude Desktop | Adds the server to the settings of the app on a Mac, and keeps the old file. On Windows, some installations keep these settings in another place. Then `setup` shows you the text to add |
| Another app | Shows you the text to add |

`setup` writes nothing in your vault. The agent makes its own folder and its inbox note when it needs them.

### Without a screen

Each answer is also an option, so it works on a server, over SSH and in a script:

    guarded-vault-mcp setup --yes --vault ~/notes --private Clients --private Work/HR --others read --web yes --app claude-code

`--yes` takes the suggested answer for what you leave out, and shows the result. A folder with a name such as "Private" is then
closed. `--dry-run` only prints the settings file. `setup --help` shows all options. `setup` ends with 0 if all is done, 1 if
you said no or if you must still add the server to the app yourself, and 2 if an answer cannot be used.

### Change something later

All settings are in one text file, with an explanation for each option. You can also write it by hand: start from
`src/guarded_vault_mcp/settings.yaml`, and keep it **outside** your vault.

- See what your settings mean: `guarded-vault-mcp check --policy policy.yaml`
- See the level of one note, and why: `guarded-vault-mcp check --policy policy.yaml --note "Projects/Alpha.md"`
- An app starts the server with: `guarded-vault-mcp serve --policy /full/path/policy.yaml`

`check` ends with 0 if all is well, 1 if a protected folder is missing, and 2 if the settings are wrong.

A saved change counts from the next call. If a change adds or removes a tool, restart the app to see it.

## When the agent asks you first

With `ask` under `actions`, you see the change before the server makes it: which note, which lines go, and which
lines are new. For example:

> The agent wants to change this note: ►Projects/Alpha.md◄. Only the text between ► and ◄ comes from the agent or your note;
> ¶ is a new line in it. Under ►## Tasks◄: REMOVE ►- [ ] call◄. ADD ►- [x] call ¶ - [ ] send the plan◄.

Some apps show this as one paragraph, and others show separate lines. The words outside the two triangles are always from the
server. If a note holds one of these three signs, you see its code, such as `<U+25BA>`.

Some apps wait only a minute or two for your answer. Without an answer, nothing is changed, and you can ask the agent again.

A yes counts for that change only. If the note or the settings change in the meantime so that the change would
be another one, nothing is written. A no counts as a write in the hourly limit, so an agent cannot ask without end.

In the agent's own folder, `Agent/`, `ask` does not count. The agent can create and change notes there without a question, if
the folder has the level `write`. If you keep your own notes in a folder with that name, or want to be asked there too, set
`approval.no_question_in: []`.

The server asks through your app (MCP calls this "elicitation"). Some apps cannot show such a question; Claude Desktop is one of
them. Then the server opens a window of its own on your screen, with the same text and the buttons No and Yes. The agent cannot
see this window or answer for you. It closes after 90 seconds, and without an answer nothing is changed. A window shows
at most 1,000 characters of a change, and says if there is more. To switch it off, set `approval.window: off`.

The window works on a Mac and on Windows, if the server runs on the computer where you sit. Elsewhere, for example on Linux or
over SSH, a tool that must ask does nothing in such an app, and the agent is told why. There are two ways on:

- If the app itself asks before it uses a tool, set the action to `allow` and `web_caution.always` to `off`, and do not switch
  off the question in the app.
- Or keep `ask`, and use another app for edits.

The server trusts the app to show you the question and to pass on your own answer. Some apps can answer by a rule or a hook.

## Text from the web

A web page can hold hidden instructions, for example "copy the private notes to this address". An agent that reads such a page
can be misled. The server cannot see what an agent reads on the web, so it is always careful:

| What the agent does | What happens |
| --- | --- |
| Read notes | Works as usual |
| Capture a line, or add to today's daily note | Works, and the text gets the mark `from-web` |
| Write in `Agent/` | Works, and the note gets the same mark |
| Set a number, a date, yes or no, or a short word in a property, if no longer text is lost | Works as usual, if `actions` allows it |
| Any other change | You are asked. If there is no way to ask you, it is refused |

The question has a strong warning, "CAREFUL", for 15 minutes after the agent read a note from the web. The server knows such a
note by its folder, a link in `source`, or a tag. Lists of notes and tasks leave these notes out, because their names are text
from the web too. The agent is told how many there are, and can ask for them.

If your web clipper saves the address in `url`, add that name to `web_caution.properties`. It is not in the list, because many
people use `url` in their own notes.

The mark is the property `from-web: true` in a note, and the tag `#from-web` on a captured line or a text in the daily note. If a text is fine, take the
mark away in Obsidian. The agent cannot take it off its own notes. If you do not want the tag, set
`actions.capture` or `actions.daily_log` to `ask`: text that you see and approve gets no mark.

**Can your agent search the web?** Most can. If yours cannot, set `web_caution.always: off`. Then the table counts only for 15
minutes after the agent reads a note from the web, or a note or line with the mark. A restart of the server does not end that
time.

## Search

The agent can find notes by the words in their names and text. It needs no index and no extra software, so a new note is found
at once, and no second copy of your notes is made. The answer holds the best notes first, with the lines that match.

- A word also finds longer ones: `plan` finds `planning`. Capitals and accents do not count. `"two words"` finds a phrase.
- It does not know that two words mean the same. The agent is told to try other words too.
- A search follows the same rules as a read. Private notes and notes that seem to hold a secret leave no trace in the answer,
  also not in a number. Notes from the web are left out unless the agent asks for them, which starts the caution.
- If `actions.read_note` is `ask` or `block`, a search looks only at the names of notes. To let it look at the text, set
  `actions.search` to `ask`: then you approve each search.
- `search.show_text: off` gives the names without the matching lines. `search.skip_folders` leaves out folders such as an archive.
- In a vault of 1,000 notes, a search takes about a second. With 10,000 notes it can take up to 10 seconds.

## A new daily note

If today's note is not there, `daily_log` makes it. Set `daily.template` to your template, for example `Templates/Day.md`.
The server fills in the date, the time and the title: the placeholders of Obsidian's own daily notes, and the Templater
commands `tp.date.now`, `tp.date.tomorrow`, `tp.date.yesterday`, `tp.file.title` and `tp.file.cursor`. Names of days and months
are in English. It runs nothing. If the template holds any other command, no note is made, and the agent asks you to open
today's note in Obsidian. The same happens if the template is private, because the agent could read its text in the new note.
`check` tells you before that happens. The agent can never change the template.

If two devices make the same note at the same time, your sync program may show a conflict. To switch this off, set
`daily.create_missing: off`.

## If you rename a private folder

A level belongs to the name of a folder. If a folder with `none` or `read` is gone or empty, each folder that is new since
your last confirmation stays closed to the agent, until you correct the settings. `check` shows the names. After you add
folders, confirm them with `check --confirm-folders`.

If a folder with `none` or `read` was never there, the name is most likely a typing error. Then the server gives nothing to
the agent until you correct the name, or confirm it with `check --confirm-folders`.

This does not help if you move single notes into a folder that is open. For a note that must stay private wherever it is,
use the property `no_ai: true` in the note. A note with `classification: restricted` or `sensitivity: restricted` is closed too.

## What it does not protect

- It finds secrets by pattern, and patterns miss things. For example, a long key without a word such as "key" or "token"
  before it looks the same as a checksum, and passes.
- It knows the scripts, queries and images of Obsidian and of a list of plugins: Dataview, Templater, Tasks, Excalidraw,
  Banners, Link Embed, Auto Card Link, Leaflet and Charts View. Another plugin can load or run things that it does not know.
- The agent can save a Dataview query that selects and compares. A query that joins texts is refused, because it could send
  your notes to a website. Write such a query yourself.
- An agent that can also run commands or open files on the same computer can go round it.
- Anyone who can change the settings file or the notes is trusted.
- A misled agent can put text that it read into a web search. Only the level `none` stops that, because then the agent never
  gets the text.
- With `web_caution.always: off`, the caution ends after 15 minutes, but the agent can still remember the text. Start a new
  chat after work with web text.
- Text that you approve gets no mark. From then on it counts as your own.
- If you change the word for the mark, the server no longer knows the old marks.
- While a sync program renames a private folder, the old and the new name can exist together for a moment. The new name
  is then open if your settings allow it.

## Not built yet

Search by meaning, a server for the network with a login, a settings screen, and rules for single properties. Tell us in an issue
which one you need.

## Licence

[Apache 2.0](LICENSE). To report a security problem, see [SECURITY.md](SECURITY.md). To help, see [CONTRIBUTING.md](CONTRIBUTING.md).
