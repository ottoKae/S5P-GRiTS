# Contributing

Start with a short description of the data product, expected behavior and a reproducible synthetic example. Do not attach private plans, credentials or observation archives. Read [SECURITY.md](SECURITY.md) for sensitive issues.

Use Python 3.11 or later in a fresh virtual environment. The offline tests require no Google account. Create the parent directory first and choose a fresh subdirectory for each run because pytest clears its base directory.

```sh
python -m pip install ".[test,export]"
python -c "import pathlib; pathlib.Path('.test-tmp').mkdir(exist_ok=True)"
python -m pytest -p no:cacheprovider --basetemp .test-tmp/local-check
```

Include a regression test for changes to the grid, masking, units, time semantics, restart handling or export. Cite the Earth Engine catalog when adding bands. Keep notebook outputs cleared. Update the English and Chinese quick starts together.

Add approved public files explicitly to [the build lists](pyproject.toml). Review the staged changes and run `python tools/release_check.py --require-git` before pushing. See the [release checks](docs/release.md) for what to review.
