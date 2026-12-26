# Contributing

Start with a short description of the data product, expected behavior and a reproducible synthetic example. Do not attach private plans, credentials or observation archives. Read [SECURITY.md](SECURITY.md) for sensitive issues.

Use Python 3.11 or later in a fresh virtual environment. Run `python -m pip install ".[test,export]"` and `python -m pytest -p no:cacheprovider --basetemp .test-tmp/local-check`. Choose a new disposable directory for each test run. The offline tests require no Google account.

Include a regression test for changes to the grid, masking, units, time semantics, restart handling or export. Cite the Earth Engine catalog when adding bands. Keep notebook outputs cleared. Update the English and Chinese quick starts together.

Add approved public files explicitly to [the build lists](pyproject.toml). Review the staged changes and run `python tools/release_check.py --require-git` before pushing. See the [release checks](docs/release.md) for what to review.
