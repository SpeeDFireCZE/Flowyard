# Changelog

Notable changes, newest first.

Versions: a new feature raises the minor version, an improvement of an existing one the patch version, also when it is big.

## Unreleased

## 1.3.4

Run to a step right from its open window and see there what came out. Pinned data now work with test calls, forms, loops and packages.

**Changed:** When you run beside pinned data, a step before them now runs if a later step reads it. Pin it too if it should not run.
A run through the API with the editor's content and a *Form* start needs its data (`pinned` or `reuse_run`), else it answers 422. It
used to run with an empty form.

### 🐛 Fixes

- Run with the data pinned to a *Webhook* or *Form* start, without waiting for a call
- Take the pinned data of steps when a test call starts the run
- Keep pinned data unchanged after each run
- Run the steps after newly pinned data again in *Run to this step*
- Run a loop that has a pinned step in its batch
- Show with *Run the steps before* what comes into a pinned step
- Wait for the form when *Run to this step* begins with *Form*
- Take no data of the last run that came by a removed connection
- Start one run when *Run to this step* is pressed twice while listening

### 🔧 Changes

- Run to a step or the whole workflow from the step's open window
- Say in a step's window which other step failed, and open it from there
- Pin an earlier run's output also of a step that ran in the last one

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/compare/1.3.3...1.3.4

## 1.3.3

Admins see what runs now and can stop it, and a step that hangs no longer holds up the other runs. *Insert* writes a value into
commands, queries and number fields the way each of them needs it.

**Changed:** Steps compare texts without the blanks and line ends around them, and *Remove duplicates* and *Summarize* take `5` and `"5"`
for the same. A regular expression and `==` still compare to the letter. In expressions `~`, `trim`, `upper`, `replace`, `join` and `%s`
write nothing for an empty value, `true` for yes, `10` for `10.0` and JSON for a list. They used to write `None`, `True`, `10.0` and `['a']`.

### 🐛 Fixes

- Security: Hide a secret where an error or a console line is cut
- Security: Quote values with `shell_quote` for fish and zsh too
- Security: Make no link on Discord of a workflow's name
- Security: Show the link to a calling run only to those who may see it
- End a run whose step ignores a stop or the time limit
- Stop *Remove duplicates*, *Aggregate*, *Summarize*, *Compare* and *Merge* while they count
- Compare texts without the blanks around them in all steps
- Trim the output of *SSH command* and texts from servers and mails
- Trim page attributes, HTML made of Markdown and PostgreSQL's `char(n)`
- Find a field whose name ends with a blank or has a comma
- Insert a field's name, not its value, where a setting asks for one
- Fix commands that have `${#x}` and an expression
- Name the owner of a personal project in notices to the admins

### 🔧 Changes

- Show admins what runs now in *Settings → Runs*, and let them stop it
- Notify admins when a step gets stuck
- Stop a run from the editor, where *Run* becomes *Stop*
- Insert values into number fields, such as *Wait*, *Limit* and time limits
- Insert values into commands, queries, JSON and addresses as each needs them
- Refuse to insert a value where a command could run it
- Offer to wait for what an SSH command runs in the background (`&`)
- Say that *SSH command* waits until the command ends
- Take a number written `0,5` or `10 000`, and 0 seconds in *Wait*
- Say in the window when a step does not take the number
- Keep the expressions of numbers in workflows from n8n
- Add the filter `inside_quotes` for a value between quotes
- Add `| trim` when an inserted value has blanks around it
- Trim names and cells of a CSV in *Extract from file*
- Show where a single item goes in *Switch*
- Show the cases of *Switch* in full on a phone
- Show a line end at the end of a value as `↵`
- Say more plainly what a group allows about API keys

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/compare/1.3.2...1.3.3

## 1.3.2

Values and conditions can be put together by clicking, and a step's window shows what they give with the data of the last run.
The rest are the first fixes after 1.3.1.

**Stricter now:** A regular expression may have 30 000 parts, with what has to come `{n}` times written out, and a match with a group
that repeats may take a quarter of a second: write such a group as `(?:…)`.

### 🐛 Fixes

- Security: Refuse a regular expression that would take all the memory
- Security: Show no part of a secret in what an error says of a value
- Security: Read no more of a large run for a preview than there is memory for
- Start a new case of *Switch* with a comparison, not a blank one
- Read each item's own when you click a field into a step in a loop
- Show `index`, `items` and other steps' data in a loop as a run has them
- Say when a run's kept data do not tell which item one came from
- Say in your language what an expression did not find
- Say that the installed `pg_dump` is older than the database, and which to install
- Show how a task ended in *Tasks and backups* without a reload
- Show a new message over the earlier one, not under it

### 🔧 Changes

- Build a value by clicking, with the result after each change
- Join several fields into one value by clicking
- Build conditions of *IF* and *Filter* by clicking, each met or not
- Join conditions in groups, such as (a and b) or c
- Say how many items meet the conditions, or go to each case of *Switch*
- Show what each row of values gives in a step's window
- Add filters to expressions, such as `split`, `cut`, `amount`, `date` and `pluck`
- Take JavaScript's names in expressions, such as `split('/').pop()` and `length`
- Rewrite `pop`, `shift`, `at`, `concat` and `reverse` in expressions from n8n
- Say in the list of backups which were made by hand

### 📚 Documentation

- Say how to get PostgreSQL's client tools for a newer server

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/compare/1.3.1...1.3.2

## 1.3.1

Fixes and improvements from the first days with 1.3.0. A workflow from n8n comes over as it was there, or says what is left
to finish, and the files of runs can go while their runs stay.

**Before you upgrade:** The database converts itself at the start. Import workflows from n8n again: what 1.3.0 made of them
reads the first item of another step for every item, and passes everything on at a node without a step here. In a text a
number is written `10` now, not `10.0`.

### 🐛 Fixes

- Security: Keep imported webhooks, forms and Telegram starts closed as in n8n
- Security: Find passwords typed anywhere into n8n's nodes
- Security: Take no sign-in cookie that somebody else put into the browser
- Check only the *Code* step as JavaScript, no command, query or HTML
- Let each imported item read its own of another step
- Stop the run at a node of n8n without a step here
- Stop the run at an imported call without its query or body
- Import the form that starts a workflow of n8n, and its last page
- Import every version of n8n's *Set*, *Merge*, *IF* and *HTTP Request*
- Work out n8n's expressions and conditions as n8n does
- Send an imported JSON body as JSON, not as one text
- Read a command's output and a mail's sender by their names here
- Leave out connections a turned-off node of n8n never used
- Take the first batch of an imported loop nothing leads back to
- Import a file of n8n even when one node of it does not fit
- Keep both items in *Merge* and *Compare* when the same one comes twice
- Take the last run's data though a file of them is deleted
- Keep a file pinned in the editor
- Insert a field into the *Code* step as JavaScript
- Mark `{{ }}` in colour in commands, queries and HTML too
- Fit the dark ground of a field with `{{ }}` to its frame
- Replace a broken sign-in cookie in place of an error

### 🔧 Changes

- Delete the files of a workflow's runs at their end or later
- Add *Settings → Files*: the largest and longest unused, and deleting them
- Say when a run's file was last worked with
- Write each download of a run's file into the audit log
- Show a file by the name a step takes it by, with *Insert*
- Read each item's own of an earlier step: `origin["Customers"].email`
- Let *Insert* read each item's own of an earlier step
- Import n8n's nodes of data, dates, databases, FTP, Jira, Discord and GraphQL
- Add *is at least*, *is at most*, *does not start with* and *does not end with* to conditions
- Let *Merge* give every match and keep items without a partner
- Let *HTTP Request* pass on only the body of the answer
- Name the file's part of a form in *HTTP Request*
- Add `number`, `text`, `decimals(2)`, `stringify`, `fromjson` and `is alike` to expressions
- Read the dates of mails and feeds in *Date and time*
- Read XML by the names written, and a file's JSON whole
- Send Telegram's older Markdown
- Draw the scroll bars in Flowyard's own look
- Say of a Telegram bot's token where its chat goes
- Say at once that Node.js is too old for the editor
- Update FastAPI, Starlette, psycopg, python-multipart, regex and smbprotocol (#13 by @dependabot)

### 📚 Documentation

- Say where Node.js 24 comes from on Ubuntu and Debian

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/compare/1.3.0...1.3.1

## 1.3.0

An audit log, and all three logs rotate and can be sent on. And a review of the whole code: no single request, mail or file
can stop the server any more, secrets and other people's data stay where they belong, a run does what the canvas shows, and
nothing typed is lost without a word.

**Before you upgrade:** Of several servers on one database stop all before the first new one starts. After *Update and
restart* of 1.2.2 run `npm --prefix frontend run build` as the user Flowyard runs as (a new image needs nothing). Then look
at the credentials whose user is somebody's sign-in to Flowyard: a browser that had it saved could put it there. Enter the
right values again and change that password. Files downloaded over FTP so far may be damaged unless they are text: download
them again.

**Stricter now:** A credential that took another one's own secret from a vault stops working: choose a secret of the vault,
or write the value. *Merge* and *Compare* pair only the same texts (`007` is not `7`), *Summarize* fails on what it cannot
read as a number (`10 EUR`, `1,250`), and a custom step that signs in names the kind of its credential. A list or an
object in a text is JSON (`{"a": 1}`, was `{'a': 1}`), and a column of a CSV without a name, or with another's, gets its
own (`column1`, `name_1`).
A version never has a credential its author may not use: the editor asks, and saves without it.
The API log is put aside into a file after half of the days it was kept (after 15 at first), with one older log to download.
The application log rotates at so many MB or after so many days: where the task *Rotate the log* was on, after its days now.
`FLOWYARD_AUTO_MIGRATE`, `FLOWYARD_COOKIE_SECURE` and `FLOWYARD_DOCKER` take only a yes or a no, and `/api/v1/insights` has no
`other_runs` any more (it was always 0).

### ✨ Features

- Add the audit log to Settings → Log: who did what, when and from where
- Add sending each of the three logs on: a webhook, e-mail, Telegram, Discord and ntfy beside OpenSearch and Elasticsearch
- Add the rotation of each of the three logs: at so many MB or days or at once, the older ones to download
- Add the list of where you are signed in to My account, with signing out a single one
- Ask before a save takes credentials you may not use off the steps (a save kept them, and the run failed)
- Change the encryption key without losing a secret (`manage.py change-encryption-key`)

### 🐛 Fixes

- Security: Stop one form, mail, file or expression from halting the server
- Security: Bound the memory and time of bodies, archives, pages and answers
- Security: Keep a browser's saved sign-in out of credentials
- Security: Keep a credential's secret in a vault from other credentials
- Security: Let no address written as a name pass a list of hosts
- Security: Follow no redirect with a secret, and send none unencrypted
- Security: Mask secrets in errors and logs however they are written
- Security: Keep the password of an address out of the audit log
- Security: End sign-ins under way when an account or password changes
- Security: Tell a namesake in LDAP from the account at the same place
- Security: Take groups back when a provider leaves the claim out
- Security: Hide a project's credentials and chats from who left it
- Security: Keep an API key limited when its projects are gone
- Security: Show the emails of others to admins only
- Security: Refuse `..` in the names put into an address
- Security: Write out hidden signs that turn a text round
- Security: Sign everybody out after a restore
- Run what the canvas shows: loops, pins, packages and the output Error
- Let the editor add steps on a page over plain `http://`
- Keep unsaved work when a session ends, and in two windows
- Rename a step also in the expressions that name it
- Keep a custom step's settings when it is updated
- Keep the ticks and lists of a refused form
- Stay with a form's result when *Back* is pressed before it is ready
- Ask before a variable, a draft or a custom step is deleted
- Fix *Connect* of OAuth2 credentials in Chrome and Edge
- Keep credentials' values when a move between vaults fails
- Read back a workflow file whose webhook or form has *Auth* set
- Turn a second click into an answer, not into an error
- Renew Vault tokens, and tell admins when one ended
- Keep pages, runs and sign-ins through a slow vault or database
- Let a local admin in when the LDAP address is wrong
- Run schedules of a workflow that is saved often
- Keep attachments of Apple Mail, signed mails and scanners
- Download files over FTP byte for byte, and keep whole SSH outputs
- Take back the part of a file whose upload was canceled
- Send a delivered mail once when the server's goodbye fails
- End a step when its run is canceled, also with a silent server
- Read fields whose names have dots, and compare long numbers exactly
- Sum, compare and sort numbers as people write them (`12,50`, `1 250,50`, `1.250,50`, `1,250.50`)
- Keep a run going when a service cuts an emoji in two
- Keep every file of two joined items and of a zip
- Let the log's lines wait while OpenSearch is away (they were left out after three tries)
- Import workflows with quoted names, spaces and long expressions
- Restore at the restart asked for, never at a later one
- Restore with `manage.py` into a new server's empty database
- Turn off a whole package without its input and output
- Name steps and connections of the canvas for a screen reader
- Keep the older application logs that are to stay when Flowyard starts (all but five could go)

### 🔧 Changes

- Add a *Timeout* to PostgreSQL and MySQL (a minute, as before)
- Give runs an area of their own in API keys (`executions:read`), which present keys get
- Try a notification channel with what is typed (*Test and save*)
- Sign in through providers with the system's certificate authorities too
- Say in the audit whose password was guessed at
- Show days by the calendar and the instance's time zone
- List thousands of credentials at once
- Remove code nothing used
- Update FastAPI, uvicorn, python-multipart, markdown-it-py, soupsieve and regex (#12 by @dependabot)

### 📚 Documentation

- Describe how to install and update on a server without Docker, and behind Caddy or nginx
- Describe project variables, and correct what the README promised

### 🌍 Translations

- Call one thing by one name in Czech

**Full Changelog**: https://github.com/SpeeDFireCZE/Flowyard/compare/1.2.2...1.3.0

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
