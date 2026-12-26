# Distribution scope

This candidate contains general Sentinel-5P tools, synthetic exercises, tests and documentation. The only launch-site assets are [English](../assets/launch-sites-demo.en.png) and [Chinese](../assets/launch-sites-demo.png) screenshots showing the same 90 months of simulated observations at three fictional sites. The release check verifies both paths and SHA-256 digests and rejects all other PNG files. The authoritative file lists are the two `only-include` arrays in [pyproject.toml](../pyproject.toml). The wheel installs the library and CLI. The source distribution and review ZIP also include examples, notebooks and development files.

Keep the viewer, real data, study reports, all other screenshots and site records off GitHub, including private repositories, issues and release assets. Maintain the public repository independently. Never import history from a research checkout.

| Included | Excluded |
| --- | --- |
| Grid generator, product definitions, inventory and download code | Prebuilt grids, raw or derived observations, plans, catalogs and ledgers |
| Zarr, validation, query, plotting and export code | Local environments, logs, private configuration and credentials |
| Blank-output notebooks and synthetic test inputs generated in code | Research implementations, named sites, event records, reports and viewer snapshots |
| License, citation, source documentation and CI definitions | Existing repository history, remote settings and contributor email history |

## Before pushing

Review the staged changes in the public checkout and run `python tools/release_check.py --require-git` before pushing. The check compares every path in the Git index with the `sdist` list, including files added with `git add -f`. An extra or missing path or an unreadable index blocks ZIP creation. Review any new path before updating the list.

The content checks read the working files. Review outgoing commits separately, including files deleted in later commits. CI repeats the check after upload.

## Rebuild locally

Run from the source directory in a fresh environment with Git available for the tests. Use a new destination for each review. In a checkout the script checks the Git index automatically. An extracted source ZIP has no index and reports `git_checked: false`.

```sh
python -m pip install build ".[test,export]"
python -c "import pathlib; pathlib.Path('.test-tmp').mkdir(exist_ok=True)"
python -m pytest -p no:cacheprovider --basetemp .test-tmp/release-check
python tools/release_check.py --report dist/public-files.json --zip dist/S5P-GRiTS-source.zip
python -m build
```

The JSON lists source paths, byte counts and SHA-256 digests. The ZIP has one top-level directory and no Git metadata. The source tarball adds generated package metadata. The wheel adds distribution metadata and license text. Check archive contents and reinstall the wheel outside the checkout. Verify the source ZIP on its own, including relative links. The pattern checks in [release_check.py](../tools/release_check.py) cannot guarantee that every sensitive value was detected. Review files before any public release.

No command above creates a remote, pushes history or publishes a package.
