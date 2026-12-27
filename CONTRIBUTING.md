# Contributing

Bug reports, ideas and reviews are welcome. For a security problem, see [SECURITY.md](SECURITY.md).

**Never put real notes, names or keys in an issue, a pull request or a test.** Make an example that shows the same.

## Run the tests

You need Python 3.12 or newer.

    python -m pip install -e . "pytest>=8"
    python -m pytest -q

They also run on Linux, Windows and macOS for each pull request.

## Before you open a pull request

- For a larger change, open an issue first, so that no work is lost.
- A new protection needs a test that fails without it. A new option needs a line in `settings.yaml`, a default that is safe for
  someone who never reads about it, and a test in `test_policy.py`.
- A tool may never go round `core.py`: there, each call gets the same checks.
- Texts for people use short sentences and plain words.

## Make a release (maintainers)

1. Change `__version__` in `src/guarded_vault_mcp/__init__.py`, and add the changes to `CHANGELOG.md`.
2. Publish a GitHub release with the tag `v` and the version, for example `v0.1.0`. The workflow tests it, builds it, and sends it to PyPI.
