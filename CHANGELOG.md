# Changelog

## Not released yet

Security fixes. Everyone should update.

- A folder or note with nearly the same name as an open one is not open too: a sign that only looks like a slash or a letter, or other
  capitals on a computer that keeps both. The same is true for folders in `approval.no_question_in`.
- A short note with many YAML references (`&` and `*`) can no longer fill the memory. Such a note is refused (`unclear_yaml`).
- Images from the web are refused in more forms in Bases, diagrams and link cards: escapes, references, and addresses with one slash.
- Private notes no longer change the order of a search or which other notes it finds.

## 0.1.2

Security fixes. Everyone should update.

- If `actions.read_note` is `ask` or `block`, an edit no longer tells the agent what is in a note that it did not read: no headings
  after `capture` or `daily_log`, and no old values from `set_properties`.
- The agent cannot change the note in `daily.template`. A harmless text there could become a script or an image from the web in the new
  daily note. If the agent could write there before, look through your template once.
- A private template is not used for a new daily note.
- If a private folder is gone, the agent no longer gets its name.
- `write.locked_sections` also works with one note, and not only with a folder.
- The question for a search shows the folder. The questions for lists and searches say if notes from the web are in them.
- While a note is saved, other users of the computer cannot read it, if they could not read it before.
- A tag below a web tag, such as `clippings/recipes`, also means that a note is from the web.

## 0.1.1

Security fixes. Everyone should update.

- Images that load from the web are refused in more forms: brackets inside code or a link, references, quoted lines, `srcset`,
  long or odd HTML tags, formulas, and properties with an alias or a long key.
- Dataview code is refused if an unseen character, or HTML, stands in front of it or inside it.
- A password on the line after the word `Password:` is also found in a note with Windows line ends.
- A private mark (`no_ai`, `ai_access`, `classification`) also counts in properties that are not plain YAML.
- The agent cannot write new properties that are not plain YAML. It gets a message that says what to change.
- If you rename a private folder, a note with the old name, or an open folder inside it, no longer opens the new name.

After the update, `check` can say that a protected folder is gone or holds no notes, although you renamed nothing. That happens if
the folder holds only notes that the agent may read. Then run `guarded-vault-mcp check --confirm-folders`.

## 0.1.0

First public version, a beta.

- Tools to read notes, daily notes and task notes, to list recent notes, and to search by words.
- Tools to capture a line, add to the daily note, create and edit notes, and change properties.
- Access for each folder and note: none, read or write. For each tool: allow, ask or block.
- The owner approves a change, and sees what goes and what comes: in the app or, if the app cannot ask, in a window on the screen.
- Notes that seem to hold a secret are not given out. Text that would run or load something is refused.
- Caution with text from the web.
- `setup` makes the settings with a few questions, and adds the server to Claude Code or Claude Desktop.
