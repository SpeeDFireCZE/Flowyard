# Changelog

Notable changes, newest first.

Versions: a new feature raises the minor version, an improvement of an existing one the patch version, also when it is big.

## Unreleased

## 1.2.2

Security fixes from an audit of 1.2.1, and workflows that go on running after the account that saved them is turned
off or deleted.

**Before you upgrade:** Everybody signed in over HTTPS signs in once more: the cookies have new names. A run reads its
project's variables only for somebody of the project now, so a version saved by somebody given just that workflow no
longer reads them. Turning an account off no longer stops the workflows it saved: turn the workflows off too.

### 🐛 Fixes

- Security: Stop expressions from reading credentials through `vars`
- Security: Take a run's data only from runs of the same author
- Security: Read every `X-Forwarded-For` line behind a proxy
- Security: Refuse a `Host` header that names another host
- Security: Ask for a stored secret again when its address changes
- Security: Give project variables only to runs of the project's people
- Security: Name the session cookies `__Host-` over HTTPS
- Security: End a credential maker's rights kept through a group
- Security: Forget a deleted account in approvals and forms
- Fix an endless or unreadable listing of a backup place breaking Settings

### 🔧 Changes

- Keep versions running after their author is turned off or deleted
- Mark a workflow whose author is gone with `Save it again`
- Sign out everywhere else from My account
- Forget the stored ntfy token with a checkbox
- Refuse a backups folder that everybody can write into
- Update FastAPI, uvicorn, psycopg and regex (#9 by @dependabot)
- Pin the GitHub Actions to commits

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/compare/1.2.1...1.2.2

## 1.2.1

Fixes for packages from using 1.2.0, and for GitHub's code scanning of it, with updated dependencies.

### 🐛 Fixes

- Fix Run to this step on a package's steps
- Fix package steps not reading earlier steps' data
- Fix a package's input showing no items
- Fix steps of a package in a package missing from runs
- Security: Keep a restored backup's files in their folder
- Security: Fix slow cleaning of long texts in exports

### 🔧 Changes

- Update SQLAlchemy to 2.1.10 and OpenTelemetry API to 1.46.1 (#8 by @dependabot)

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/compare/1.2.0...1.2.1

## 1.2.0

Backups in the cloud, workflows and steps imported from n8n or a file, a Secret credential in a call, and the Code step
checked as it is written; with conditions in more places and fixes from using 1.1.2.

**Before you upgrade:** Switch keeps a condition for each case from now; its steps are converted on the way in, and
going back to 1.1.2 afterwards is not supported.

### ✨ Features

- Back up to S3, Azure Blob or WebDAV, optionally encrypted
- Import workflows and steps exported from n8n
- Import steps from a file into the open workflow
- Export the chosen steps as a file
- Put a Secret credential into a call with `{{ secret }}`
- Convert files to base64 text and back
- Check the Code step as it is written, with line numbers

### 🐛 Fixes

- Fix backups of PostgreSQL 18 in the Docker image
- Fix deleted users' empty personal projects staying listed
- Fix a pinned output not shown, or shown beside the old one

### 🔧 Changes

- Drop pinned data when the workflow is saved
- Add conditions to Switch's cases
- Add does not contain, starts with, ends with, is not empty
- Add Only when to the mail, Telegram and Discord starts
- Show form fields by a condition
- Send a form without a file in HTTP Request
- Skip the server's certificate check in HTTP Request
- Pass on the address a webhook was called at

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/compare/1.1.2...1.2.0

## 1.1.2

Fixes and improvements from using 1.1.1: steps as tall as their outputs, Switch outputs named by their cases, data of
earlier steps before a step runs, and runs at once and SQLite's file set on the settings pages.

**Before you upgrade:** `FLOWYARD_WORKERS` in your `.env` or compose file (the example files of 1.1.1 set it to 4)
keeps *Runs at once* fixed; remove it to set the number in *Settings → Runs*. Going back to 1.1.1 after choosing your
own SQLite file is not supported.

### 🐛 Fixes

- Fix steps with many outputs drawing them on top of each other
- Fix the database page showing PostgreSQL's fields with SQLite chosen
- Fix a stale pin blocking every run in the editor
- Fix SQLite running out of connections with many runs

### 🔧 Changes

- Name each Switch output by its case's text
- Let Switch turn its `Other` output off
- Offer earlier steps' data before a step runs
- Log webhook calls that run nothing, with the reason
- Pin a step's output of the last run
- Set runs at once in Settings, up to 256
- Choose SQLite's file on the database pages

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/compare/1.1.1...1.1.2

## 1.1.1

The step's fields that belonged to 1.1.0: values to pick instead of typing, the input's field names, rows instead of
fixed boxes, and lists loaded from the service.

**Before you upgrade:** Sort, Summarize, Switch and the SQL steps are kept in a new shape, converted on the way in;
going back to 1.1.0 afterwards is not supported, as 1.1.0 cannot run them.

### ✨ Features

- Add values to pick in the step's fields
- Add the input's field names to pick in the step's fields
- Add rows to Sort, Summarize, Switch and the SQL steps
- Add loading a field's choices from the service

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/compare/1.1.0...1.1.1

## 1.1.0

Jira steps for Cloud and Data Center, a cron mode for Schedule built by clicking, a connection test for SSO
providers, and a store of steps folded into sections by service.

### ✨ Features

- Add a cron mode to Schedule, built by clicking
- Add a connection test to SSO providers that saves one that works
- Add finding an SSO issuer from an internal address
- Add Jira steps for Cloud and Data Center, actions and events
- Add a searchable picker for long lists of choices

### 🐛 Fixes

- Security: Harden redirects, form cookies, backup names and run addresses
- Fix a stuck sticky note jumping instead of moving with its step

### 🔧 Changes

- Turn local sign-in on when no other way of signing in is left
- Fold the store of steps into sections, one for each service
- Gather Flowyard's own steps in one section of the store
- Prefill Akamai's API address and offer its common paths

### 📚 Documentation

- Add screenshots and a Docker quick start to the README

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/compare/1.0.1...1.1.0

## 1.0.1

Sticky notes come to the editor: stick one to a step or put it anywhere on the canvas. The workflow page scrolls on a
phone, and a release waits for the whole test suite on both databases.

### ✨ Features

- Add sticky notes to steps or anywhere on the canvas

### 🐛 Fixes

- Fix scrolling the workflow page over its preview on a phone
- Fix a test that expected a database host named `postgres`

### 🔧 Changes

- Move the canvas with the mouse wheel, open the menu with the right button
- Wait for the tests on both databases before a release
- Update FastAPI, Uvicorn, httpx, cryptography and other dependencies
- Keep `opentelemetry-api` at 1.45.2, as 1.46.0 breaks FastAPI

### 📚 Documentation

- Drop the pre-release note from the README
- Report security problems privately through GitHub

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/compare/1.0.0...1.0.1

## 1.0.0

The first release of Flowyard: workflow automation you host yourself, with everything included and nothing behind a
paid plan. Build workflows on a canvas, run them on a schedule, a webhook, a form or an email, and keep UAT apart from
production.

### ✨ Features

- Build workflows in a visual editor with packages, copy and paste and Undo
- Leave a workflow unsaved and find your changes as you left them
- Name each saved version and note what changed, offered from the changes
- Export a workflow as a file and import it under a name of your choice
- Run them by hand, on a schedule, a webhook, a web form or an email
- Keep UAT and production apart, each with its own version and switch
- Watch runs step by step, retry an item, pin data, run to one step
- Use 58 steps: HTTP, data, files, databases, FTP, SSH, SMB, email and AI
- Send notifications by email, Telegram, Discord and ntfy
- Make your own steps in a guided maker, or have an AI write them
- Keep credentials encrypted, or in Infisical, HashiCorp Vault, AWS or Azure
- Share projects and workflows with roles for people and groups
- Sign in locally, through LDAP or OpenID Connect single sign-on
- Use the API with read-only keys limited to chosen projects
- See insights: runs, failures and the time each workflow saves
- Choose SQLite or PostgreSQL, and move between them with the data
- Back up the database on a schedule and restore it in Settings
- Update and restart Flowyard from Settings → Updates
- Pick a dark or light Aurora look on any screen size
- Turn animations on or off and calm the background in My account
- Run it from the image on Docker Hub, for amd64 and arm64

### 📚 Documentation

- Describe installing, every setting and failed starts in the `README`
- Describe contributing and releases in `CONTRIBUTING.md`

### 🌍 Translations

- Add the interface in English and Czech

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/commits/1.0.0
