# Security

## Report a problem

Please do not open a public issue for a security problem. On GitHub, open the **Security** tab of this repository and choose
**Report a vulnerability**. Only the maintainers see it.

Tell us the version, your settings file without private names, and the steps. Use an invented note: never send a real private
note, a password or a key.

This is a small project without a team. You should get a first answer within 7 days. Only the newest version gets fixes.

## What counts

The server makes a promise about what an agent can do **through its tools**. A way to break one of these is a security problem:

- The agent gets text, a name or a hint from a note that the settings keep from it.
- The agent changes, makes or removes something where it may only read, or changes the settings.
- A change is made that the owner did not see, or the question shows something else than what is done.
- Text that the agent saves runs a script, or loads something from the web, when the note is opened.
- Text from the web leads to a change without the question or the mark that the settings ask for.

These are known limits, and not a security problem by themselves. The README explains them under "What it does not protect":

- A secret that no pattern finds. A better pattern is welcome as a normal issue.
- An agent that can also run commands or open files on the same computer.
- An app that answers the question itself.
- Anyone who can change the settings file or the notes.

## How it was tested

There are tests for each rule. For the first release, the protections were also removed one at a time, to see that a test
fails, and tens of thousands of random calls were made. **No person from outside the project has reviewed the code yet.** The code
and its reviews were made with the help of an AI model. If you can review it, please do: `access.py`, `core.py` and
`active_content.py` matter most.
