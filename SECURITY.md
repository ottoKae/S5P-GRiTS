# Security and privacy

## Credentials and network access

Use the [official local authentication flow](DATA_ACCESS.md). An online request sends the selected project, collection, dates, asset identifiers and spatial queries to Google as needed. Use a project authorized for your work. Offline examples and local reads need no login.

Keep Earth Engine credentials, environment files, private keys and browser exports outside the source tree. Never post tokens or credential files in issues. A pilot plan records whether a project was configured. A receipt does not establish the identity of the account that ran it.

## Protect local evidence

The only launch-site assets in the source release are the [English](assets/launch-sites-demo.en.png) and [Chinese](assets/launch-sites-demo.png) screenshots of the same simulated time series. Offline HTML files may embed complete time series. Keep viewer code, HTML, builds, other screenshots, real site coordinates, snapshots, research records and observation archives off GitHub, even in a private repository. Ignore rules do not remove tracked files or earlier commits.

Plans, catalogs, SQLite ledgers, error text, quicklooks and notebook outputs can reveal coordinates, absolute paths, product IDs and project details. Review and redact them before sharing. Ignore rules reduce accidental staging but cannot protect previously tracked files. Use synthetic data for bug reports.

Open only trusted plans, catalogs, local stores and notebooks. A checksum detects a changed manifest relative to its plan. It does not authenticate the person who supplied either file. Set `--data-root` explicitly for portable catalogs to confine store paths. Use one writer per output root. Keep a backup of existing data when changing versions.

## Report a problem

For a suspected vulnerability use the repository's private vulnerability reporting option if available, or contact the maintainer privately. Include the affected version, impact and a minimal synthetic reproduction. Avoid public disclosure of sensitive details. Revoke any exposed credential with its issuer and review access logs before uploading a sanitized report.
