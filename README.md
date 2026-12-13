# Flowyard

Flowyard is a self-hosted workflow automation tool: build workflows from nodes on a
canvas and run them by hand, by webhook or on a schedule.

Everything other tools sell as "enterprise" is part of the one open-source edition:
permissions on individual workflows, complete user administration, LDAP and SSO,
insights and an audit log. There is no paid edition and no license key.

To try it, the image from Docker Hub is the shortest way (more under [Docker](#docker)):

```sh
mkdir flowyard && cd flowyard
curl -fsSL -o docker-compose.yml https://raw.githubusercontent.com/SpeeDFireCZE/Flowyard/main/docker-compose.hub.yml
docker compose up -d                          # http://127.0.0.1:8460, the first visit sets up the owner
```

## Screenshots

![The workflow editor: steps on a canvas, with sticky notes](screenshots/editor.webp)

| | |
|---|---|
| ![The overview of every workflow you may see](screenshots/overview.webp) | ![A run: what every step received and gave on](screenshots/run.webp) |
| **Overview**: every workflow from every project you may see. | **Runs**: each step shows how many items it gave on; a click shows them. |
| ![A step's window with its input, parameters and output](screenshots/step-window.webp) | ![Insights: runs and failures by day](screenshots/insights.webp) |
| **A step's window**: its input, its parameters and its output side by side. | **Insights**: runs, failures and average time by day. |
| ![The custom step maker, five steps from a name to an installed step](screenshots/custom-step-maker.webp) | ![The editor in the light theme](screenshots/editor-light.webp) |
| **Custom steps**: your own step for a service's API, made in a guide of five parts. | **Light theme**: one click in the side panel switches it. |

The pictures come from a throwaway instance with made-up data.

## Quick start (development)

Flowyard needs Python 3.12 or newer. SQLite works out of the box; PostgreSQL is supported too.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
bash frontend/install.sh                       # the workflow editor: Node.js 24 LTS, packages from frontend/vendor/
npm --prefix frontend run build                # into flowyard/static/editor/ (not in git)
.venv/bin/python run.py                       # http://127.0.0.1:8460
```

The workflow editor is a Vue app in `frontend/`; Node.js is needed only to build it. Its
dependencies are pinned to exact versions, and `frontend/vendor/` holds the very tarball of every
package the lock installs on Linux x64, so `frontend/install.sh` needs no npm registry (on another
platform, `npm --prefix frontend ci --ignore-scripts` fetches the native parts of the build tools).
After a change of the dependencies `frontend/vendor.sh` refreshes the copies; the tests check them
against the lock, and the licences. `@xyflow/vue`, the canvas library, is used only in
`frontend/src/canvas/`. Without a build Flowyard runs, and the editor's page says how to build it.

**The database is chosen at the first visit** (plan 27): with no `FLOWYARD_DATABASE_URL` and no
database from before, every address shows *Choose the database*: SQLite (a file, `flowyard.db` in the data folder
unless another name or a whole path is typed; in Docker keep it in the data folder)
or a PostgreSQL of your own (host, port, database, user, password; *Test* connects and makes a table
there). The choice is kept in `database.json` in the data folder, for Flowyard's user only, and is
never asked again; `FLOWYARD_DATABASE_URL`, when set, wins and nothing is asked. *Settings → Database*
moves the data to another database later (a database chosen on the page only: a variable would choose the old one
again at the next start), its waiting page showing the copy live. On PostgreSQL it also sets the connection pool:
on or off (off for PgBouncer or pgpool in front) and the most connections at once (by default the workers + 8),
applied at once; a page that finds no free connection within 10 seconds says Flowyard is busy
(`manage.py reset-pool` puts the pool's defaults back).

The next page asks for the first account, which becomes the instance's first admin; it says which
database Flowyard uses, and while no account exists *Choose another database* goes back to the
choice (a database chosen on the page only). Without a browser, set `FLOWYARD_DATABASE_URL` and
create the account on the command line instead:

```sh
.venv/bin/python manage.py create-admin --email you@example.com --name "Your Name"
.venv/bin/python manage.py reset-password --email you@example.com    # a forgotten password
.venv/bin/python manage.py migrate                                     # upgrade the database
```

Accounts can be managed there too: `users` lists them, `disable --email …` and `enable --email …`
lock an account out and let it back, `set-role --email … --role admin|member` changes its
role and `revoke-sessions --email …` signs it out everywhere. The instance always keeps an active
local admin with a password, so the last one can be neither demoted nor disabled; the team
projects a disabled account was the last owner of stay without an owner until an admin adds one.
`create-owner`, the older name of `create-admin`, still works.

Configuration is read from environment variables. The table lists all of them; the top of
[`flowyard/config.py`](flowyard/config.py) describes them in more detail.

| Variable | Meaning |
|---|---|
| `FLOWYARD_DATA_DIR` | where keys and the SQLite database live (default `~/.flowyard`) |
| `FLOWYARD_DATABASE_URL` | e.g. `postgresql://flowyard@db:5432/flowyard`; unset: chosen at the first visit (`database.json`) |
| `FLOWYARD_SECRET_KEY` | signs sessions and form tokens (default: generated once into `secret_key` in the data directory) |
| `FLOWYARD_ENCRYPTION_KEY` | encrypts the secrets stored in the database (default: generated once into `encryption_key` in the data directory) |
| `FLOWYARD_HOST`, `FLOWYARD_PORT` | where the server listens (default `127.0.0.1:8460`) |
| `FLOWYARD_PUBLIC_URL` | the address people use, e.g. `https://flowyard.example.com` |
| `FLOWYARD_TRUSTED_PROXIES` | reverse proxies whose `X-Forwarded-*` headers are believed |
| `FLOWYARD_ALLOWED_HOSTS` | extra host names the first-admin setup may be opened on |
| `FLOWYARD_COOKIE_SECURE` | `1` marks the cookies Secure always, `0` never (default: always when `FLOWYARD_PUBLIC_URL` starts with `https://`, otherwise when the request came over https) |
| `FLOWYARD_SESSION_MAX_AGE_HOURS` | how long a sign-in lasts, in hours (default `168`, 7 days) |
| `FLOWYARD_EXTERNAL_SESSION_HOURS` | how long a sign-in through LDAP or OpenID Connect lasts at most, in hours (default `12`, at most `168`), so that somebody removed from the directory does not keep their rights for days |
| `FLOWYARD_LDAP_DEMO_FILE` | a JSON file of made-up people and their groups that stands in for an LDAP server (`tests/fixtures/ldap_demo.json` is one), for trying sign-in through LDAP out; never for real use, Flowyard warns at start while it is set |
| `FLOWYARD_WORKERS` | how many runs each server runs at once (from 1 to 256); unset, *Settings → Runs* says (default `4`) and changes it while running |
| `FLOWYARD_DOCKER` | `1` in a Docker image built for Flowyard: Settings → Updates then names the commands of an update (`git pull && docker compose up -d --build`) instead of offering the button |
| `FLOWYARD_AUTO_MIGRATE` | `0` keeps the server from upgrading the database on start: it then refuses a database at another revision, and you run `manage.py migrate` yourself |

`manage.py` reads the same variables, so that it reaches the database and the encryption key of
the server, and two of its own for scripts:

| Variable | Meaning |
|---|---|
| `FLOWYARD_ADMIN_PASSWORD` | the password `create-admin` gives the first admin, instead of asking for it (`FLOWYARD_OWNER_PASSWORD`, the older name, still works) |
| `FLOWYARD_NEW_PASSWORD` | the password `reset-password` sets, instead of asking for it |

Back up the data directory's `secret_key` and `encryption_key` files together with the
database, or keep the two variables with it; in Docker the data directory needs a volume of its
own, also when the database is PostgreSQL. A lost `secret_key` only signs everybody out. Without
the old `encryption_key` the secrets stored in the database cannot be decrypted: if the database
holds none, Flowyard takes the new key over on the next start and logs a warning; otherwise it
refuses to start. Then restore the old key (the file, or `FLOWYARD_ENCRYPTION_KEY`). Only if it
is lost for good, `python manage.py forget-encryption-key --discard-secrets` deletes the secrets
it encrypted (enter them again afterwards) and lets Flowyard start with the new key.

Behind an HTTPS reverse proxy, set `FLOWYARD_PUBLIC_URL` to the address people use and
`FLOWYARD_TRUSTED_PROXIES` to the proxy's address; otherwise sign-in may be refused as a
cross-origin request. Flowyard believes what the nearest trusted proxy says: of `X-Forwarded-Proto`
and `X-Forwarded-Host` the last value, of `X-Forwarded-For` the last address that is not a trusted
proxy's. With several proxies in a row, the inner ones pass the outer one's scheme and host on
unchanged.

Until the first admin exists, the setup page answers only on IP addresses, `localhost` and the
host names above, so a web page cannot claim a fresh instance through DNS rebinding.

The interface is in English, with a Czech translation. English is the default: the first-admin
setup can pick another default language for the instance, admins change it under
*Settings*, and each user can pick their own under *My account*; the browser's language decides
nothing. See [TRANSLATING.md](TRANSLATING.md).

The look is dark by default. Each user can switch to the light theme, and back, under
*My account* or with the switch at the foot of the side panel; the choice belongs to the account
and follows it to every browser. Pages before sign-in are always dark. A script signed in as the
user sets it with `PUT /api/v1/me/theme` and the JSON body `{"theme": "light"}` (`"dark"`, or
`null` for the default), sending the header `X-Flowyard: 1` as every API write must.

## Users, groups and roles

Every account has a role in the instance:

- an **admin** manages everything: the settings, users, groups, API keys, updates and every
  project, the other admins too;
- a **member** works in the projects and workflows they are a member of, and sees no settings.

"Owner" is a role in a project or a workflow, never in the instance. The instance always keeps an
active local admin with a password (an admin from LDAP or OpenID Connect does not count): the last
one can be neither demoted, disabled nor deleted. A new role, a disabled or deleted account and a
password an admin sets end the account's sessions.

A **group** gathers people. A group can be a member of a project, so its people get the group's
role there at once, and it can allow its people API keys of their own.

In a team project every member, a person or a group, has a role:

| Role | What it may do |
|---|---|
| viewer | see the project's workflows and members |
| runner | also run the workflows, once runs exist |
| editor | also create, change and copy workflows (not their settings) |
| owner | also move and delete workflows, manage the members and change or delete the project |

A workflow can also be given to a person or a group of its own, with one of these roles. That only
adds: somebody given one workflow sees that workflow and nothing else of its project, and a
project's member keeps at least their role in the project on every workflow of it. A run acts for
whoever saved the version that runs (or started their own unsaved content): it uses a credential
that person may use (an editor of the credential's project, or somebody it was shared with), reads
the project's variables when they have a role in the project, and writes one when they are an
editor there. When that account is turned off, its versions go on running with its rights; when
it is deleted, they run for the workflow's project in the role the account had there (nothing
shared with the account from elsewhere), until the workflow moves to another project. Such a
workflow says *Save it again*: whoever saves it becomes its author. An action on failure that
runs another workflow starts for whoever chose it, also when turned off since; when that account
is deleted it starts nothing until the workflow is saved again, and the workflow says so. To stop
what somebody's workflows do, turn the workflows off, not only the account.

Someone in a group gets the group's role; the highest of their roles counts. The admins of the
instance may do everything an owner of the project may, in every project, without being its
members: they are owners only of the projects they own themselves, and the dialog Permissions tells
them that they manage the others as an admin. In Members the
last active owner of a team project keeps the role and stays (a group or a disabled account does
not count). Disabling or deleting the last owner of team projects leaves those projects without
an owner, which the dialog says first and the project's page shows afterwards: an admin of the
instance then adds an owner in the project's Permissions.

### Settings

*Settings* (admins) has the tabs *Interface*, *Users*, *Groups*, *Sign-in*, *Email*, *Notifications*, *API*,
*Secret stores*, *Runs*, *Tasks and backups*, *Log*, *Updates* and *Trash*:

- **Users** lists every account with its role, source, state and last sign-in. *Add user* makes a
  local account with a first password, which the user changes under *My account*. The menu of a
  row changes the role, the exception for API keys of their own and the password, and disables,
  enables or deletes the account. It offers only what you may do: nobody disables or deletes
  themselves, and one who changes their own role is signed out with it. Each item opens its
  dialog on the account's own address (`/settings?section=users&user=<id>`), so the page stays
  light with hundreds of accounts.
- **Groups** are cards with their members; a group can allow its members API keys of their own.
- **Sign-in** turns local passwords, one LDAP directory and any number of OpenID Connect providers
  (Keycloak, Authentik, Entra ID ...) on and off; turning one off says first how many sessions end.
  *LDAP* takes the server (LDAPS or StartTLS, the certificate checked), a service account, the user
  and group filters and mappings, one a line: `<group DN> → <group of Flowyard>` or `→ admin`.
  *Test connection* shows what the saved directory says about a name, without signing anybody in.
  A *provider* takes its issuer, client ID and secret, the allowed e-mail domains and required
  groups (who gets an account at the first sign-in) and mappings of its groups claim; its dialog
  shows the callback address to give the provider, which needs `FLOWYARD_PUBLIC_URL`. *Test the
  connection* checks the form's values (the discovery, the issuer, the signing keys, the client ID and
  secret, and for a saved provider whether it accepts the callback address); when they work it saves
  the provider (a new one turned off) and shows its callback address. With *Reach the provider
  through an internal address* (a provider in the same network, http allowed), the issuer may be left
  empty and the internal address given with its path (`http://keycloak:8080/realms/acme`): the issuer
  is the one the provider names there, which must be its public address. At every
  sign-in the mapped groups and an admin role follow the source; an account from a source has no
  password here and its sign-in lasts at most `FLOWYARD_EXTERNAL_SESSION_HOURS`. *Users* can add an
  SSO account beforehand (e-mail and provider), which the person's first sign-in there links.
  A sign-in at a provider waits for the person's return in the memory of Flowyard's one process (ten
  minutes): a restart in between makes them start again, and Flowyard must run as one process.
  The sign-in page is one form, and Flowyard finds the account's way itself: a local account with
  a password signs in here only (its password never goes to the directory), anything else through
  LDAP. With a provider on, the name comes first: an account of a provider, or an address of a domain
  a provider allows, goes straight to that provider (with the address as a hint); everybody else
  gets the password. Local sign-in alone cannot be turned off, and turning off or deleting the last
  other way that is on turns local sign-in back on. With local sign-in off, an admin still signs in with a password at
  `/login?local=1`, and `manage.py enable-local-login` turns it back on (when the provider is down).
- **API** lists every key with its kind and rights, makes service keys (everything, or only the
  chosen read areas), sets the limit of keys of their own, and shows how to call the API. A key's
  menu item *Usage* opens its requests in the API log.
- **Log** has two logs, chosen at its top. The *application log* shows the end of a log file
  (100 to 2000 lines, all or one level, whole lines in a box that scrolls both ways), downloads
  the whole file and the older ones, and sets the rotation. The *API log* lists every request made
  with a key that exists, refused ones too, the newest first, 25 a page, filtered by the user
  (or the service keys), the key and the start of the address; it downloads as text and is kept
  1 to 3650 days (30 by default). Flowyard writes its log to
  `<FLOWYARD_DATA_DIR>/logs/flowyard.log` (only its own user may read it) and starts a new file
  at 10 MB by default, keeping 5 older ones (1 to 100 MB, 0 to 50 files). The page and the
  download replace every password, key and token Flowyard knows, and whatever looks like one,
  with `***`. What Flowyard prints on the console stays where the service manager puts it
  (`journalctl`, `docker compose logs`).
- **Notifications** (plan 31) tell of what goes wrong, for the whole instance: through *E-mail* (addresses, by the
  instance's mail server of *Email*), *Telegram* (a bot's token and a chat ID), *Discord* (a webhook) and *ntfy* (a
  server, https://ntfy.sh by default, a topic, an optional token, a priority), each on or off with *Send a test*;
  its secrets are kept encrypted and never shown again. It tells only of the instance's own troubles, which a
  step *Notify* in a workflow cannot see (a workflow tells of its own failures through *Notify* in its *On error*):
  a **secret store failing**, **sign-in through LDAP or SSO** not working (the directory or provider does not
  answer), the **instance's mail server failing**, **Email received** not reading its mailbox in production and a
  **maintenance task failing**; and only on a change: the first failure, then "works again". Each event's title and
  text are yours, with its variables (`{store}`, `{provider}`, `{task}`, `{error}` …; *What the variables mean*
  lists them), and *Default texts* puts them back. `{link}` is a full address with
  `FLOWYARD_PUBLIC_URL`.
- **Tasks and backups** (plans 30, 31) runs the instance's maintenance tasks, one at a time even across processes,
  each with its schedule (on or off; every few hours, every day, every few days, once a week; a time), *Run now*, its
  last run and what it did: **Upkeep of runs**, **Empty the trash** and **Old API requests** (every hour), **Rotate
  the log** (a new log file at a time of day, off by default) and **Backup**: when (a time in the instance's time zone), how often (every day, every few days, once a
  week), how many to keep (7 by default) and where (`backups/` in the data folder, or a full path; or, plan 77, one
  place of *Where the backups go*: Amazon S3 or a compatible one such as MinIO, Azure Blob by its account key or a SAS
  token, or WebDAV such as ownCloud, OpenCloud and Nextcloud, with *Test and save*; the backups go there only, kept
  there, optionally encrypted with the backups' password (AES-256) before they leave; one that cannot be sent stays in
  the data folder, said; the backups before an update or a migration always stay in the data folder), on by default
  at 03:00. *Back up now* runs it at once; the card says how the last run ended and when the next one is. A backup
  is the database only (SQLite through its own backup API, PostgreSQL through `pg_dump` of at least the server's
  version: the Docker image brings those of PostgreSQL 17 and 18, a newer server needs its major in the Dockerfile's
  `PG_CLIENTS`; without Docker install `postgresql-client-<major>`), written whole or not at all, readable by Flowyard's user only, with the
  encryption key's id and the schema's revision in a `.json` beside it. Keep the key apart: a backup is restored
  only with the key it was made with, and only by the same or a newer Flowyard. Restore only backups Flowyard
  made itself: a PostgreSQL backup is SQL that `psql` runs, so a file from somebody else can run commands on the server. *Download* gives the backup with its `.json` in one `.tar`, which `manage.py restore` takes;
  *Restore…* (confirmed) restarts Flowyard, which writes the backup into the live database before anything opens
  it, then migrates it. Every restore first backs up what is there; so do a migration of a database with data (once per starting
  revision) and an update from *Updates*, which a backup that fails stops. Without the web:
  `manage.py backup`, `manage.py backups` and, with Flowyard stopped, `manage.py restore FILE --yes`.
- **Trash** holds what was deleted: a deleted workflow or team project goes there instead of
  away, and nobody sees it any more. A workflow in the trash is switched off; restored, it comes
  back out of production and has to be deployed again. A workflow comes back only into a live
  project (restore its project first), a project only while no other team project took its name.
  What stays longer than the days set here (30 by default, 1 to 3650) is deleted for good, at most
  once an hour; *Delete for good* does it at once.
- **Updates** shows the running version and asks GitHub for new releases of a repository
  (`SpeeDFireCZE/flowyard` by default, changeable): only when you press *Check for updates*, or
  once a day when you switch the daily check on. A newer release puts a button at the foot of the
  side panel; its window shows the notes of every release you skipped. An admin updates there with
  *Update and restart*: Flowyard checks that the new version runs here (the Python of
  `python-minimum`, a trial of its packages) before downloading anything, downloads exactly the
  release the window showed (the commit of its tag on the followed branch, `git merge --ff-only`; never
  whatever else the branch holds, and only over https or ssh), installs the packages, puts the old code back if
  they fail, and restarts itself; the database is migrated by the new version when it starts.
  This works where Flowyard was installed with `git clone` on a branch that follows the
  repository and may write its own folder; elsewhere the window says why not (in a Docker image
  set `FLOWYARD_DOCKER=1`: an update is a rebuild there, `git pull && docker compose up -d --build`, as the window says). *Restart Flowyard* restarts it
  without an update. Admins read and change the tab. The update runs while the
  page waits for its answer, which can take minutes when packages change: behind a reverse proxy
  allow it that long (nginx: `proxy_read_timeout 600s;`). If the proxy gives up first, the update
  still finishes and Flowyard restarts; open the page again after a while.

A new key, of your own (*My account* → *API keys*) or a service key, is shown once, right after it
is made, with *Copy*: the page after the form takes it from the server's memory, where it waits for
ten minutes for the account that made it, and a reload or the way back no longer shows it.

## Workflows and projects

The start page, *Overview*, lists every workflow of the projects you see. A search finds
workflows by their names and tags; neither case nor accents count, so `creme` finds "Crème". The
list can be filtered by one project and one tag and sorted by the last change, the name or the
newest first, and it comes in pages of 50. With JavaScript the list follows the filters in place
and the address bar follows the list; without it the button *Filter* sends them. A row opens its
workflow, and its menu duplicates, moves or deletes it. A workflow's page holds its name,
description (up to 2000 characters) and tags, and shows its flow; *Open editor*, or a click on the
flow, opens the editor over the whole page.

In the **editor** a click on the empty canvas opens *Steps* at the right: a click on a step adds it
where the canvas was clicked, and a step dragged from *Steps* lands where it is let go. *Steps* opens folded:
*Flowyard* holds Flowyard's own steps under Triggers, Actions, Logic and Data; under *Services* each service has
its section, its triggers inside (plans 69, 72); the search opens what matches. A field with common values
offers them in a list as you type, anything else may still be typed (plan 64): a CSV's separator, the time zone, a
date pattern (with now written in it), an HTTP code by its name; the Webhook's signature is filled in for GitHub,
Gitea or Shopify at once; Schedule's time is picked with a time picker. A field that names a field of the data
(Sort, Summarize, Split out, Merge, Compare…) offers the names the step's input has, and a field dragged from the
Input panel onto it writes its plain name (plan 65). Sort's fields, Summarize's calculations, Switch's cases and the
SQL steps' parameters are rows (plan 66: up to 10, 25 cases), added, removed and moved; each of Switch's cases keeps
its output, so its connections stay when other cases come and go. A workflow, an exported file or a run of an older
Flowyard is converted when it is read. With the step's credential chosen, **Load from the service** fills a field's
list from the service itself (plan 67): a mailbox's folders, an AI provider's models, Akamai's contracts, groups and
properties, a Discord bot's channels, Jira's projects, issue types, priorities and statuses — by an editor who may use
the credential, through the same guard of hosts as a run, nothing kept. Steps move by
dragging and connect from the dot of an output to the dot of an input; *Delete* removes what is
selected, and Ctrl+Z / Ctrl+Shift+Z undo and redo. The mouse wheel held down moves the canvas; the right
button opens the editor's menu (a long press on a touch screen), where *Add a sticky note* sticks a note to a step's
side or puts it anywhere on the canvas; notes are saved with the workflow. A click on a step opens its settings: *Input*,
*Settings* and *Output* (the data of the editor's last run). The first steps are Manual
trigger, Webhook, HTTP Request, IF and Set fields. *Save to UAT* keeps an unfinished workflow
(warnings at its steps); *Save to production* wants it complete: a trigger, every required value,
connections between existing steps and no circle. A webhook's path is unique in its environment.
*Versions* lists the saved versions, the newest first, with who saved each, when, and which is in UAT or
production: *Open* shows one read only (the canvas and its steps' windows), *Compare with the editor* shows what
differs, *Restore into the editor* puts it there as an unsaved change (Undo takes it back; *Save* makes it a new
version), and *Compare UAT with production* shows what differs between the two. *Settings → Runs* keeps the last
50 versions of a workflow (0: all); the one in UAT, the one in production and those a run still names stay.
*Changes* compares the editor with the version in production (or UAT); when somebody saved a newer
version meanwhile, a save shows the changes against it and *Merge* puts that version in the editor
with copies of your added and changed steps beside it, for you to connect. Leaving with unsaved
changes asks first. Viewers and runners see the editor read only.

*Import steps* puts the steps of a file into the open workflow, as pasted ones: a workflow's export or a file of
steps, under the workflow's steps from its left (never over them, room kept for their notes and the packages'
frames), with their connections and notes, in one *Undo*; the canvas then shows the whole. *Export* gives the chosen steps as such a
file, only their structure or with their settings. A credential never goes into a file nor comes from one: the steps
put in ask for theirs again.

**From n8n.** *Import* on the overview and *Import steps* in the editor also take a workflow exported from n8n (or
steps copied in its editor). Its nodes become Flowyard's steps where there is one: the manual, webhook and schedule
starts, Telegram, SSH, IF, Filter, Switch (rules on one value), Set, HTTP Request, Code, No operation, Wait, Merge,
Respond to Webhook, Send Email, Stop and Error, Split Out, Limit, Convert to File, Extract from File, Compression, Loop,
the error start and the start called by a workflow; with their connections, their retry, failure and off settings, their notes, and the sticky notes.
Expressions become Flowyard's (`$json.a` → `json.a`, `$('Fetch').item.json.id` → `steps["Fetch"][0].id`, …); as
HTTP Request here gives `{status, headers, body}`, what read n8n's answer reads its `body`, and the answer's file is
`file`. A JSON body written as text with `{{ }}` becomes JSON. A node
without a step here becomes *No operation* of the same name with a note saying what it was and its settings, and a
note on a step says what did not come along (a setting, an expression still in JavaScript, the code to check). No
credential comes in: a note names the one the node used in n8n, to choose here again; a password typed into a call
(under a name such as `password`, `pwd` or `token`) leaves the workflow for `{{ secret }}`, and its note asks for a
*Secret* credential. A webhook's address here differs from n8n's: change it
where it is called.

**Runs.** *Run* in the editor runs what the editor holds, even unsaved, in UAT; *Run* on a workflow's
page runs its UAT or its production version (a runner and up; plan 28): a menu when both have a start
that can run, else a button for the one that can. Production runs its saved version as a run in
production, with the production values of its credentials, only while *Production on* is ticked; a
production Webhook start runs when its address is called. With several triggers you choose the one to start
with. A run waits in the database until one of the server's worker threads takes it
(*Runs at once on each server* in *Settings → Runs*, 4 by default, or `FLOWYARD_WORKERS`); every step is written as it
finishes, so the canvas shows the
run as it goes: each step done (a tick), failed (!), skipped or not reached (dimmed), and each
connection with the items it carried, in words. A step's window fills the screen: what came in on
the left, its *Parameters* and *Settings* in the middle, how it ended on the right; the items show
as their schema (fields, types, samples), a table or JSON, the first 100 of them. Each step handles
a failed item as its *Settings* say: *Stop the run* (the default) or go on with the item as it came,
with up to 5 retries 1 to 60 seconds apart. The editor's tab *Runs* lists the workflow's runs, the
newest first, with filters of state and environment; a run's own flow is drawn as it ran, and a
click on a step opens its window with that run's data. *Runs* and *Insights* in the head of the
workflow's page open the tab *Runs* and the workflow's insights (without JavaScript the page lists its
runs), and a run's address opens the tab *Runs* with it (without JavaScript it lists every step with
its data).
*Tidy up* in the editor lays the flow out left to right, branches under each other (one *Undo*). A run keeps what came in
and went out of each step up to 1 MB, with the exact counts; a run may take 10 minutes; a step may
give at most 100 000 items. Files (binary data) are kept apart, under `files/` in the data folder:
at most 100 MB each and 1 GB for one run; they go with their run, so back that folder up together
with the database. HTTP Request calls only public addresses (its SSRF guard is always on); an
answer that is neither JSON nor text becomes a file. Restarting the server ends a run in progress
as an interrupted error, never as one that runs for good.

**Insights.** *Insights* in the menu sums the runs of the workflows you see in *Production*, *UAT* or *All*
(a choice at the top, production by default), by hand too: runs, failures, the failure rate and average time of the
finished ones, and the time saved (successful runs × the minutes a run saves, set on each workflow's page). Sums
made before 3. 12. 2026 kept runs in UAT and by hand as one number, shown as *Other runs*. Choose the last 24 hours (by
hours), 7, 30 or 90 days, a year, or chosen days (at most 731), in the instance's time zone, and a
project; the chart is drawn on the server and its numbers are a table too. The sums are kept apart
from the runs, so deleting old runs changes no number; hours older than 90 days become days, and
sums older than two years go.

**Triggers.** Besides *Manual trigger*, a workflow starts by:

- **Form start** (plan 29): a web page with the fields set in the step (text, long text, number, e-mail,
  date, a choice, a checkbox, a file; required or not, with hints; a field may be shown only when an earlier one
  equals, does not equal, contains, does not contain, starts with or ends with a value, or is empty or not: plan 76)
  at `https://<your Flowyard>/form/<path>`
  (the production version while *Production on* is ticked), `/form-uat/<path>` and `/form-test/<path>` (once,
  while somebody *Listens for a test send*). It may be open to anybody, ask a name and password set in the
  step's window (kept hashed, outside the workflow; a sign-in page of the form, 12 hours, 10 wrong tries a
  minute), or let in only Flowyard's users who may run the workflow (the run is theirs, its item says who
  sent it). A send is checked field by field and runs the workflow once with the values by name and its
  files; the browser goes at once to a page that waits for the run (a reload sends nothing again) and shows
  what **Form ending** set: a page (a title and a text with the run's data, as text, and *Start again*) or
  a redirect to an http or https address; without one, *Sent.*; a failed run, *Something went wrong*, never
  its error. A send's page opens only in the browser that sent it, for 24 hours. A form's path may be a
  webhook's too (other addresses).
- **Webhook**: `https://<your Flowyard>/webhook/<path>` runs the version in production while
  *Production on* is ticked, `/webhook-uat/<path>` the version in UAT while *UAT on* is; otherwise
  the address answers 404, and another method than the step's 405. The call becomes the first item
  (`body` as JSON, the fields of a form or text, `query`, `headers` without `Authorization`,
  `Proxy-Authorization` and `Cookie`, `method`, `path`, and `url`: the whole address it came to, as it came, a public
  one or a cluster's own; later steps read it as `{{ steps["Webhook"][0].url }}`); the files of a form go to the item's
  files.
  A body may be 2 MB (a form with files: the cap of a file and 2 MB for its fields). A call that comes
  in while the workflow goes to the trash or its environment is switched off runs nothing (404). The
  answer is `202` at once, or,
  with *Answer: after the last step*, the first item of the last step as JSON within 60 seconds
  (`500` when the run failed, `202` when it takes longer), or with *Answer: when Respond to webhook
  answers* the code, body and headers of the run's first *Respond to webhook* (`500 no_answer` when the
  run ends without one). 1 000 runs of a workflow waiting answer `429`. The step's window shows its
  three addresses with *Copy*: production, UAT, and `/webhook-test/<path>`, which answers once while
  somebody who may run the workflow *Listens for a test call* (two minutes): the call runs what is in
  the editor, saved or not, and the editor shows that run. With **Require a token** (plan 28) a call
  must send `Authorization: Bearer <token>`: Flowyard makes two tokens for the step, one for the
  production address and one for the UAT and test addresses, shown in its window to those who may
  edit the workflow (with *Copy* and *New token*, which stops the old one at once). They are kept
  encrypted, never in the workflow (its versions, an export or a copy). A call without the right one
  gets `401` and runs nothing; the switch takes effect with the version saved to that environment.
  A call that runs nothing is one line in the log (plan 75): the kind of address, the path, the method, the answer,
  why in words and the caller's address, never its body, query, headers or token; the same address and answer once a
  minute, paths nobody holds 10 lines a minute apart from the others' 30. A path is no secret, as it is in the log:
  protect an address with a token or a signature.
- **Schedule**: every N minutes (1-1440) or hours (1-168); at HH:MM every day, Monday to Friday,
  at the weekend or on chosen days; or by a cron (minute, hour, day of the month, month, day of the week, such as
  `* 7-18 * * 1-5`; built by clicking in the step's window, which says the rule in words and shows the next five
  runs). All in the instance's time zone (*Settings → Interface*, UTC by
  default; Python's zone data come from the system, so a slim container without `tzdata` knows UTC
  only). It runs in production while production is on, in UAT only with the step's *Run in UAT too*. A
  server that was down runs a missed slot once and counts the next one from then; two servers never
  run one slot twice.
- **On error**: runs when a production run fails whose start step chose it as its *Action on failure*
  (in the start step's window: none, a step On error of the same workflow, or another workflow with
  one), with the workflow, the run, its error and its step. Another workflow runs only while the one
  who chose it may still run it; a run of On error that fails runs no action.
- **Jira: event** (plan 70): starts when something happens in Jira Cloud or Data Center (issues,
  comments, links, worklogs, projects, versions, sprints, boards, users, Jira's settings), optionally
  only for issues of a JQL. Jira calls `/webhook/<path>?token=<the step's token>` (UAT: `/webhook-uat/…`);
  with a credential of a Jira administrator, Flowyard registers the webhook in Jira itself while the
  environment is on and removes it when it goes off (within half a minute); without one, the step's
  window shows the address and the events to tick in Jira. Jira Cloud signs its calls with a secret of
  the registration's own; once a signed call came, an unsigned one is refused. A webhook Flowyard can no
  longer remove (its credential gone) is said in the step's window: remove it in Jira, then *Forget*.

**Steps.** *Jira* (plan 70: issues, comments, attachments and users of Jira Cloud or Data Center,
the API chosen by the credential's kind; text written plainly, Cloud's rich text read back as
`<field>_text`); *Akamai* (purge the cache, an activation's state, or any call of Akamai's API, signed with
EdgeGrid: the path after the credential's address, common paths offered, Property Manager's IDs with their prefixes,
the answer's headers when asked; plan 71); *HTTP Request* (a JSON body, a file of the item as the body, or a form:
the JSON body's fields, urlencoded, with a file as multipart; *Authentication* by a credential, and a *Secret* credential
put where `{{ secret }}` stands in the address, a header, the query or the body as the call goes, only to the secret's
hosts, never in the run's records; *Do not check the server's certificate*, off, for a server of your own with a
self-signed one), *IF* (conditions: equals, does not equal, contains, does
not contain, starts with, ends with, greater, less, is empty, is not empty, matches or does not match a regular
expression; all or any of them) and *Set fields*; *Filter* (keeps the items that meet IF's conditions); *Switch* (an item
to the first of its cases, up to 25, whose condition on its value holds, else to *Other*, which can be turned off: such
an item then goes nowhere; is empty and is not empty need no value, any other with an empty value holds for nothing; on
the canvas each output is named by its case's text, with its condition when it is not equals, or its number when the
step says so, and the step is as tall as its outputs);
*Merge* (inputs A and B: A then B, by position, or by a field; optionally only when both give items);
*Compare two inputs* (A and B paired by key fields or by their order, out by *Same*, *Different* - both, and the
fields that differ -, *Only in A* and *Only in B*; the fields compared named, or all);
*Wait* (1-300 seconds; Cancel and the run's time limit cut it); *Stop and error* (ends the run with
your words); *No operation*; *Respond to webhook* (above). Data: *Sort*, *Limit*, *Remove duplicates*,
*Rename fields*, *Split out*, *Aggregate*, *Summarize* (groups with count, sum, average, minimum,
maximum, joined texts), *Date and time* (patterns YYYY MM DD HH mm ss, time zones), *Cryptography*
(hashes, HMAC, UUID, random text, Base64), *Code* (a few lines of JavaScript in QuickJS, apart from the server; its field
numbers its lines and checks it as it is written: the syntax by QuickJS itself, a name nothing declares and n8n's
names such as `$input` underlined, each finding listed with its line and column, a click puts the caret there; the line
the last run failed on is marked; a step that does not compile cannot go to production). Files and formats: *Convert to file* and *Extract from
file* (CSV, JSON, text; and base64: a file as base64 text in a field, or a field's base64 text as a file, one an item), *XML* (a DOCTYPE is refused), *HTML* (CSS selectors), *Markdown*,
*Compression* (zip, gzip; at most 100 MB and 1 000 files unpacked). Flow control: *Loop in
batches* (the steps after its Batch run once for each batch; a connection back into its Back, the
only one that may close a circle, gathers what Done gives after the last batch; the canvas says how
many batches each step ran), *Run a workflow* (sends the items to a workflow that starts with *When a
workflow calls*, in one run or one for each item; waiting, it gives what that run's last step gave)
and *When a workflow calls* (who may call: workflows of its project, or any). A called run is a run
of the called workflow, of its UAT or production version as the calling run's environment, at most
5 runs one after the other; with waiting it runs at once in the calling run's worker, under its time
limit and Cancel. A call acts for the person who started the run, else for whoever saved the version
that runs: they must see the called workflow and be at least a runner of it (*Any workflow* opens it
to other projects' workflows, never to people who may not run it). Done gives what came back in the
order of the batches (within a batch, of the ways back); after Done an expression that reads a step
of the loop's batch sees its last batch.

**Testing a flow.** *Run* with a Webhook start listens on the step's test address (never a made-up
call); Run on the workflow's page opens the editor listening. A mouse over a step (a tap on a touch screen) shows a
bar of icons over it: *Run to this step*, *Turn off* (or on), *Remove the step* and *Edit*. *Run to this step* runs only the way from the start to it and takes, from the editor's last run, the
data of the steps before it that did not change (nor the connections into them), the call of a Webhook
start too, so the same data go on to the next step without a new call; the canvas marks such steps (↺)
and the steps changed since the run (with what comes after them). With several starts leading to the
step, it asks which. *Edit* (or a double click) opens the step; Tab reaches a step and Enter shows its bar; a
runner who may not edit gets the bar too, with *Open the step*. A test call whose run stops before
*Respond to webhook* gets what the last step gave.

**A step turned off** (its bar, or its window's *Settings*) is hatched and marked *Off*: a run does not run it and
passes its items on to every output of its own (IF's true and false, each branch of Switch); a turned-off *Loop in
batches* gives them to *Done*. A start step is never turned off (turn the workflow off instead). A turned-off step
needs none of its values for production; Undo takes the switch back, and *Changes* says *Turned off* or *on*.

**Pinned data** (plan 30) are the editor's only: *Pin this output* in a step's window (after a run of the editor),
*Pin the last run's output* (a step not in it: the workflow's newest run that gave the step's whole output, any
environment, never another editor's run to a step) or data typed by hand mark the step on the canvas, and the editor's
runs then take them instead of running the step, and do not run the steps that lead only to pinned ones; an output the
step no longer has is left out. A pin is the step's output in its window, shown as one, and the next steps' input
before they run, overriding what the step gave in the last run. Such a run is a debug run. Pins are for trying the
flow out: kept with the workflow for its editors (plan 53) until *Unpin* or the next save, which drops them all so every
step works as saved; a pin taken from a run is a copy that outlives the run's keep days (the audit says which run it
came from).

**Debugging step by step** (plan 26). Every run to a step is a **debug run**: the canvas and the step windows
show its data, but the tab Runs, the workflow's runs, Insights and the retention's count do not see it, and
there is one per workflow and person (a new one replaces the person's older one once it ended). *Run* of the
whole workflow is recorded as before. The editor opens with the person's newest run of its content, so
debugging goes on after a reload. The window of a step that has not run shows in *Input* what the steps before
it gave (each input of a Merge apart), and when some of them have no data, *Run the steps before* runs up to
the step without it.

**Expressions.** `{{ }}` in a step's parameters reads the item (`json.a.b`, `binary`, `index`), all
the step's items (`items`), the outputs of the steps that ran before it by name
(`steps["Fetch"][0].id`), `workflow`, `execution` and `now`, in a sandbox. Regular expressions:
`regex_test(text, pattern)`, `regex_extract(text, pattern, group)`, `regex_extract_all`,
`regex_replace(text, pattern, replacement)` (`\1`, `\g<name>`) and `regex_split`; IF and Filter
have *matches* and *does not match* the regular expression. A match may take one second, a pattern
1000 characters and a text 1 MB. In a step's window a field of its input (or, by *Data of*, of an
earlier step, as `steps["Name"][0].field`; a step that has not run yet offers the steps leading to it) goes into a
parameter by dragging it or by *Insert*, and a parameter with `{{ }}` shows its result for the first item of the run
shown.

The switches *UAT on* and *Production on* are on the workflow's page (an editor and up); whether a
Schedule or Email received runs in UAT too is its step's switch *Run in UAT too* (plan 28b). *Settings → Runs* (admins) sets how much of a step's data a run keeps, how long a run
may take, the caps of files, how long and how many runs are kept (an hourly upkeep deletes the
older finished ones), and the internal hosts HTTP Request may call.

Every workflow belongs to one project:

- Every account has its **personal project**. A new workflow goes there unless you choose
  another project. Only you and the instance's admins see it; it takes no other
  members, and it cannot be renamed or deleted.
- A **team project** is made by an admin of the instance, who becomes its first
  owner; anybody else is refused with 403. Its members are people and groups, each with a role
  (see [Users, groups and roles](#users-groups-and-roles)). It can be deleted only once it has
  no workflows. Its colour is any colour from the browser's colour picker; *New project* offers
  one whose hue is far from those of the other team projects, so colours do not repeat unless
  you choose so. Each theme draws a colour lighter or darker where it needs to, so the square
  before a project's name always stands out (personal projects are grey).
- The number of members in the head of a project's page opens *Permissions*: everybody in the
  project reads it (a disabled account only the admins of the instance, marked
  *Disabled*; for anybody else it does not exist, not even by its id), and its owners change the
  roles, remove members (after a question) and add people or groups, chosen by name (a disabled
  account is not offered). The project's last owner
  is offered neither another role nor *Remove*. The pages offer only what your role allows; a
  change sent anyway is refused with "You don't have permission for this in the project. Ask the
  project's owner." (403).
- Whoever sees a project sees its workflows. The owner and the admins see every project; their
  overview and side panel list their own personal project and the team projects, and the
  personal projects of others are on *Projects*. A project or workflow you may not see answers
  404, on the pages and in the API alike.

Tags are shared by the whole instance, one tag per name regardless of case and accents (the first
spelling stays), and a tag no workflow has any more is deleted. The tag filter offers only the
tags of the workflows you see.

The same is available as JSON under `/api/v1` to a signed-in session, and partly to an API key
(see below). Every write sends the header `X-Flowyard: 1`, and those that give values a JSON body
(`DELETE` and duplicate take none); a refused change
answers 422 with the problems by field, and one you may not make 403 with a `message` that says
why. A request of the wrong shape answers 422 the same way, at most 20 problems (a body that is no
JSON: one problem without a field).

| Route | What it does |
|---|---|
| `GET /api/v1/projects` | the projects of your lists with their workflow counts; `?all=1` adds the personal projects of others (admins) |
| `POST /api/v1/projects` | a new team project: `name`, `color` (`#rrggbb` or `#rgb`, answered as `#rrggbb`; none: a colour of its own, as *New project* offers), `description` |
| `GET`, `PATCH`, `DELETE /api/v1/projects/{id}` | one project; a change sets only the keys it names |
| `GET /api/v1/workflows` | one page of workflows: `q`, `project`, `tag` (each at most 200 characters), `sort` (`updated`, `name`, `created`), `page` |
| `POST /api/v1/workflows` | a new workflow: `name`, `project_id` (none: your personal project) |
| `GET`, `PATCH`, `DELETE /api/v1/workflows/{id}` | one workflow; a change sets `name`, `description`, `tags` (the whole list) and `time_saved_minutes` (0-1440) |
| `POST /api/v1/workflows/{id}/duplicate` | a copy named "… (copy)" in the instance's language, in the same project |
| `POST /api/v1/workflows/{id}/move` | to another project you see: `project_id` |
| `GET /api/v1/tags` | the tags of the workflows you see, or of one project (`?project=`) |
| `GET`, `PUT`, `POST /api/v1/workflows/{id}/webhook-tokens/{node_id}` | the tokens of a Webhook step that requires one (an editor, in a session; plan 28): read them, make those missing (the same pair for everybody asking at once), or a new one for `environment` `production` or `uat` (the old one stops at once) |
| `GET`, `POST /api/v1/workflows/{id}/runs` | its runs, the newest first (`status`, `environment`, `trigger`, `page`); start a run by hand (a runner and up): `environment` (`uat` by default; `production`: the saved production version while production is on, without the fields below), `definition` (the editor's content, for an editor and up; none, or one who may not edit: the UAT version), `start_node_id` (the trigger, when there are several), `stop_at` and `reuse_run` (Run to this step: a debug run, listed nowhere), `stop_before` (up to `stop_at` without it); 202 with its `id` |
| `GET /api/v1/workflows/{id}/editor-run` | the person's newest run of the editor's content, debug or not, as `GET /api/v1/runs/{id}`; 204 when there is none |
| `GET /api/v1/insights` | the numbers of insights (`period` = `24h`, `7d`, `30d`, `90d`, `1y` or `custom` with `from` and `to`, `project`, `workflow`, `sort`, `order`); a key needs `insights:read` |
| `GET /api/v1/runs/{id}` | one run: its state, error, the definition it ran and its steps (without their data) |
| `GET /api/v1/runs/{id}/steps/{step}`, `GET /api/v1/runs/{id}/files/{file}` | what came into a step and went out of it (the items that fit 1 MB, with the counts); a file of the run, always as an attachment |
| `POST /api/v1/runs/{id}/cancel` | stop a queued run at once, a running one at its next step |
| `PATCH /api/v1/workflows/{id}/switches` | `uat`, `production` (each true or false; one left out stays; whether a Schedule or Email received runs in UAT too is the step's switch `uat_too`) |
| `GET`, `POST /api/v1/credentials` | the credentials you read, never a value (`set` names which values are set, for one who may use or manage it); a key needs `credentials:read`; a new one: `project`, `name`, `type` (`header`, `bearer`, `basic`, `query`, `secret`), `production` and `uat` (values by name), `production_hosts`, `uat_hosts`, `uat_uses_production` |
| `GET`, `PATCH`, `DELETE /api/v1/credentials/{id}` | one credential; a change sets what it names, a value left empty is kept; `clear_uat` takes the UAT values away |
| `GET`, `POST /api/v1/credentials/{id}/members`, `DELETE /api/v1/credentials/{id}/members/{member_id}` | whom it is shared with (one who manages it): `user_id` or `group_id`, `role` (`user` or `owner`) |
| `GET /api/v1/workflows/{id}/credentials` | the credentials you may use for its steps (`types`, separated by commas) |
| `GET /api/v1/workflows/{id}/failure-workflows` | for an *Action on failure* of its start steps (`settings.on_failure` of a start step in the definition: `{"run": "step", "node": id}` or `{"run": "workflow", "workflow": id}`): `choices`, the workflows you may choose, and `chosen`, what each start step of the newest version runs (its name and why it would not start, when you see it) |
| `GET`, `POST /api/v1/projects/{id}/members` | the people and groups of a project with their roles (a disabled account only for the admins, who read `disabled` for each person); a new member (an owner of the project): `user_id` or `group_id`, and `role` |
| `PATCH`, `DELETE /api/v1/projects/{id}/members/{member_id}` | another `role` for a member, or out of the project (its last owner stays) |
| `GET`, `POST /api/v1/workflows/{id}/members` | the people and groups given one workflow on top of their role in its project (whoever sees the workflow reads them); a new one (an owner of the workflow): `user_id` or `group_id`, and `role` |
| `PATCH`, `DELETE /api/v1/workflows/{id}/members/{member_id}` | another `role` for one of them, or taken away |
| `GET /api/v1/users` | every active account's id and name; the admins also see the disabled ones and everybody's e-mail, role, state and source (you, your own) |
| `POST /api/v1/users` | a new local account (admins): `name`, `email`, `role`, `password` |
| `PATCH`, `DELETE /api/v1/users/{id}` | an account's `role`, `disabled`, `password` or `api_keys_override` (`"allow"`, `"deny"`, `null` as its groups say), or delete it (admins); the answer of `PATCH` adds `sessions_ended` and the `projects_left_without_owner` by a disable |
| `GET`, `POST /api/v1/groups` | the groups (only their names for anybody but the admins); a new group: `name`, `description`, `may_have_api_keys` |
| `GET`, `PATCH`, `DELETE /api/v1/groups/{id}` | one group; a change sets only the keys it names |
| `GET`, `POST /api/v1/groups/{id}/members`, `DELETE /api/v1/groups/{id}/members/{user_id}` | the users of a group (admins): `user_id` |
| `GET`, `POST /api/v1/me/api-keys`, `DELETE /api/v1/me/api-keys/{id}` | your own API keys; a new one: `name` and `current_password`, your account's password (the answer holds the whole key as `token`, the only time it is shown) |
| `GET`, `POST /api/v1/api-keys`, `PATCH`, `DELETE /api/v1/api-keys/{id}` | every key (admins); a new service key: `name` and `scopes`; a change: `disabled`, and `scopes` of a service key |
| `GET /api/v1/openapi.json` | the description of the API (OpenAPI 3), for a session and for any valid key whatever its scopes; there is no `/docs` page |

### Custom steps

**Custom steps** in the side panel (an instance's admin) holds the steps people make from Flowyard's building
blocks and share as files (`<id>-<version>.flowyard-step.json`):

- **New step** opens the maker: General (name, id, version), Fields (with the step's window as a preview), Sign-in (a
  kind of credential), Operations (HTTP requests, scripts in the Code step's sandbox, the items that go out), Where
  it may connect (the hosts; nothing else is reached, not even by a redirect) and **Try**, which runs an operation
  once with a credential you may use and shows what each block sent and got. A draft is saved as you type and is
  seen by no workflow until **Install**.
- **Import a step** reads a file and shows where it may connect before it is installed; **Export** gives the file.
- A version once installed never changes: **Edit** makes a draft of the next one. Installing it switches no
  workflow: a workflow that uses an older version offers **Update** in its editor (then check the step and save).
  Each version lists the workflows that use it; **Delete unused older versions** keeps the newest and every one in
  use.

### Credentials

*Credentials* in the menu keeps tokens and passwords a workflow uses without showing them: a
*Header*, *Bearer token*, *Basic auth*, *Query parameter* or a *Secret* (for Cryptography's HMAC).
A credential belongs to a project; its values are kept encrypted with the instance's key, and no
page, API answer, run or log shows them again (a manager writes them anew; a field left empty keeps
its value). Each has production values and, apart, UAT values, each with the **hosts** they may go
to (`api.example.com` or `*.example.com`); a UAT run takes the UAT values, the production ones only
when *In UAT use the production values* is ticked (audited). Members of its project see its name;
its project's editors use it; its owners manage it, and share it with users or groups to use without
seeing it (as *User*) or to manage too (as *Owner*). An admin of the instance manages every
credential but uses one only with a grant. In a step's window (HTTP Request's *Authentication*,
Cryptography's *Secret credential*) the editor offers what the person may use. A run uses a
credential for the author of what runs (who saved the version that runs, else who started the
editor's content), so one who may not edit a workflow runs and listens with its UAT version only.
HTTP Request sends a credential only to its hosts, and drops it on a redirect to another host; every
value a run used shows as `••••` in what it keeps. API keys read the names with `credentials:read`.

**Services** (plan 22) take credentials of their own kinds, whose host is one of their values: *Email
(SMTP)*, *FTP*, *SSH and SFTP* (a password or a private key; the server's key checked against its
SHA256 fingerprint), *SMB share*, *PostgreSQL* and *MySQL or MariaDB*. Their steps: *Send email* (an
email for each item, files of the item attached), *FTP* (list, download, upload, rename, delete over
FTP, FTPS or SFTP), *SSH command* (its output, errors and exit code), *SMB share* (the same file
operations), *GraphQL* (a query and its variables, with HTTP Request's Authentication), *PostgreSQL*
and *MySQL* (a query with the item's values as parameters, `%s` in the query, never pasted into it;
rows as items or the count of rows changed). Each connects only to its credential's host, through
the same guard as HTTP Request (an internal address only when an admin allowed it), by the run's
clock, and signs in only with the credential's own values (never the server's password file,
client certificate or Kerberos ticket). Encryption is chosen from a list in each service's own
words (for the databases: when the server offers it, always unchecked, always checked, never); an
optional value is removed on Edit by a box of its own; FTP without a user signs in as anonymous.
Downloads go straight into the run's files (the admin's caps), every transfer stops at the run's
time and on Cancel, and rows of a query come in parts (100 000 rows or 10 MB at most).

**Notify** (plan 30) sends one message each time it runs (more messages take more steps) through the channels
ticked: *E-mail* (to addresses, through an *Email (SMTP)* credential of its own: never Settings → Email, which is the
instance's own, for invitations and passwords), *Telegram* (a bot and a chat
ID), *Discord* (a webhook) and *ntfy* (a server, https://ntfy.sh by default, a topic, an optional token, a priority).
The title and the text take `{{ }}` of the first item. A channel that fails does not stop the others; the step fails
naming it, unless *Go on when a channel fails* is on. The items go on with what was sent where.

**AI** (plan 32) asks a model one question for each item: *Claude*, *OpenAI* or *Gemini* (an API key each, which
goes only to the provider), or an *AI gateway* that speaks OpenAI's chat API (*LiteLLM*, *Bifrost*, a model of your
own: its address and an optional key; an internal address only when an admin allows it). It takes the model's name,
optional instructions, a prompt with `{{ }}` of the item, a temperature and the longest answer. It answers **text**,
or **data of a shape** you define in its window (fields: a name, a type - text, number, yes or no, list of texts -
and what it means): each provider is asked for exactly that shape, and an answer of another shape fails the item
(Retry and On error apply). The item goes on with `ai`: `{"text": …}` or `{"data": {…}}`, the model and the tokens
used.

**Email received** (plan 23) starts a workflow for each mail that arrives in a folder of an IMAP mailbox
(a credential of the kind *Mailbox (IMAP)*), looking every 1 to 1440 minutes as a schedule does: in
production while production is on, in UAT while UAT is on and the step's *Run in UAT too* is ticked. Only mail that arrives
after its first look at the mailbox runs (a look that fails, e.g. a wrong password, does not count); each
mail runs once (also with two servers), then it is marked read, left or moved to another folder. The item has the sender and recipients, subject, date, text, HTML and the
attachments as files of the run (within the admin's caps); 20 mails a look, a mail over 25 MB is passed
over. A failure (a wrong password, a refused host) runs nothing and is said in the log once. *Only when* (plan 76)
takes up to 10 conditions on the subject, sender, recipients or text, all or any of them: a mail that does not fit
starts no run and is left as it is; Telegram (text, sender, chat) and Discord (text, author) take the same.

**Credentials in Infisical or Vault** (plan 24). An admin connects Infisical (Universal Auth) or
HashiCorp Vault (a token or AppRole, KV version 2) in *Settings → Secret stores* and tests it. A
credential then chooses where its values are kept: in Flowyard (the default) or in a connected vault.
Values typed in the form are written there as the credential's own secrets; a secret field may instead
take an existing secret. A secret belongs to a project or a workflow by its **key** (`fy-pr-…` /
`fy-wf-…`, shown with Copy on the project's and the workflow's page) in its tag, comment or metadata:
a person sees and uses only secrets of the projects and workflows they may edit, and a run checks the
key again (a key removed in the vault stops the runs within a minute). Flowyard never writes over or
deletes a secret it did not make. In Infisical each credential's own secrets are a folder of their
own under the connection's folder, `<CREDENTIAL>_<MARK>/` with a secret a field (`HOST`, `PASSWORD`, …);
the folder goes with its last secret unless something else is in it, and a credential kept there
before moves into its folder at the next save of its values. Every credential has the checkbox **For the whole project**: not
ticked (the default for a new one), it belongs to one workflow, offered and used only there; a
credential made from a step's window is that workflow's.

**A new credential from the editor** (plan 25). In a step's window, *New credential* opens a window
over the editor with the whole form of the Credentials page (the kinds the step takes, the checkbox,
where the values are kept, production and UAT with their hosts, a secret of the vault); made, the step
chooses it and the editor is never left. The API's `POST /api/v1/credentials` takes `workflow` (none:
for the whole project, as before), `store` and `references`; `GET /api/v1/workflows/{id}/credential-form`
describes the form for a step's kinds.

### API keys

Tools such as a dashboard read the API with a key instead of a session, sent only in the header
`Authorization: Bearer fy_…` (never in the address):

```sh
curl -H "Authorization: Bearer fy_…" https://flowyard.example.com/api/v1/workflows
```

With that header the session cookie is not read at all: a signed-in page asked for with a key
answers 403. So a reverse proxy in front of Flowyard must not add an `Authorization: Bearer`
header to the browser's requests (oauth2-proxy's pass-authorization-header, for one), or nobody
can use the pages. Keys only read: anything but a `GET` with a key answers 403
`{"error": "session_required"}`, and so does a `GET` the key may not use. A missing, unknown or
disabled key, and a key of a disabled or deleted account, all get the same 401 with
`WWW-Authenticate: Bearer`.

- **A key of your own** (My account) reads exactly what you may see, checked at every request.
  The admins may always have one; anybody else when a group of theirs may, or by an
  exception on their account (allow or deny). An account from LDAP or OIDC may not have keys yet.
  When the permission goes, the keys stay listed and answer 403 `{"error": "key_not_allowed"}`
  until it comes back. An account may hold at most `api.own_key_limit` active keys (5; 0 means
  no limit); keys made before the limit was lowered keep working.
- **A service key** (Settings → API, made by an admin) belongs to the instance and
  keeps working when whoever made it leaves. It reads everything (`["*"]`, also what later
  versions add) or the scopes chosen, and only team projects: never a personal project.

What a key may read, and the scope it needs (a key without it gets 403
`{"error": "forbidden", "missing_scope": "…"}`):

| Scope | Routes |
|---|---|
| `projects:read` | `GET /api/v1/projects`, `GET /api/v1/projects/{id}` |
| `workflows:read` | `GET /api/v1/workflows`, `GET /api/v1/workflows/{id}`, `GET /api/v1/tags`, and the runs: `GET /api/v1/workflows/{id}/runs`, `GET /api/v1/runs/…` |
| `users:read` | `GET /api/v1/users`, `GET /api/v1/groups`, `GET /api/v1/groups/{id}`: ids and names only |
| `insights:read` | `GET /api/v1/insights`: the numbers of the workflows of the team projects (in its selection) |
| `executions:read` | nothing: the runs are read with `workflows:read` |
| any | `GET /api/v1/openapi.json`, the description of the API (OpenAPI 3): every route, its parameters and answers |

The database keeps only the SHA-256 of a key and its first characters, to tell keys apart. Its
last use is written at most once a minute.

Every request made with a key that exists is written to the log of API requests once it has been
answered, a refused one too, and also when the key is revoked in the meantime: the time, the key
(its name at the time, which stays when the key is revoked), its owner, the method, the path
without the query string (a key in the path is hidden), the status, the client's address and how
long the answer took. The admins read it under *Settings* → *Log* → *API log*, by user,
key and address, 25 requests a page, and download it as text. The log keeps `api.log_retention_days` days (30); the older rows are
deleted at most once an hour.

## Docker

The ready-made image from [Docker Hub](https://hub.docker.com/r/speedfirecze/flowyard), for `linux/amd64` and
`linux/arm64`, built at every release: nothing to build, no git.

```sh
mkdir flowyard && cd flowyard
curl -fsSL -o docker-compose.yml https://raw.githubusercontent.com/SpeeDFireCZE/Flowyard/main/docker-compose.hub.yml
docker compose up -d                          # starts Flowyard: http://127.0.0.1:8460
docker compose pull && docker compose up -d   # an update
```

Or built from the source here:

```sh
docker compose up -d --build        # builds the image and starts Flowyard: http://127.0.0.1:8460
docker compose logs -f              # what it is doing
git pull && docker compose up -d --build    # an update
```

The image (`Dockerfile`) builds the editor from `frontend/vendor/` and runs Flowyard on Python 3.13 as
its own user (UID 10001). It brings no database: the first visit asks for one (see *Quick start*);
a PostgreSQL of your own is reached by its address. Everything Flowyard keeps is in `./data` next to
`docker-compose.yml` (the database choice, the keys, SQLite, the files of runs, the log): back it up
as a folder. Settings go into `.env` (template `.env.example`): `BIND=0.0.0.0` opens Flowyard to the
network (the default `127.0.0.1` is for a reverse proxy on the same server), `FLOWYARD_PUBLIC_URL`
and `FLOWYARD_TRUSTED_PROXIES` for the proxy. A `./data` that is not empty and not Flowyard's is never
touched: the log says the `chown` to run. A command of `manage.py` runs as Flowyard's user, so that
what it writes into `/data` stays Flowyard's: `docker compose exec -u 10001 flowyard python manage.py …`.

## When it does not start

On start, the console shows a summary: the address, the database (its URL without the password),
the schema revision, the accounts, the public address, the trusted proxies, the cookies and the
data directory. A wrong setting shows there before anybody opens the page.

When Flowyard cannot start, it does not exit: a container with a restart policy would only start
it again and again. It prints the reason on the console (where it names the database, its URL
without the password) and serves a page on its own address instead. Every path, `/healthz`
included, answers 503 with what is wrong and what to do, in the browser's language with the
English original below. Anyone who reaches the server can read the page, so it says less than
the console: it never shows the database URL, nor the PostgreSQL server, port, user or database
name (the driver's reason appears with them left out). It does show what you act on: for SQLite
the database file or folder and the user id Flowyard runs as (for the `chown` it suggests), and
for a PostgreSQL user without the right to create tables the `GRANT` to run, which names that
user. If even the configuration cannot be read, the page runs on `--host` and `--port`, else on
`FLOWYARD_HOST` and `FLOWYARD_PORT`, else on `127.0.0.1:8460`.

A database that may come up by itself is asked again every 10 seconds: a PostgreSQL server that
does not accept the connection yet (it starts later than Flowyard, its user or database does not
exist yet, the password is refused) or goes away during the start (a restart in the middle of
the migration: the steps of one run share one transaction, so the cut-off run leaves the revision
it started from and the next try begins there again), and a SQLite database that
another program keeps locked. The page and the console show the reason of the latest try, and
once the database answers, Flowyard starts by itself. Every other problem waits for you: a wrong
encryption key, a database at another revision than this Flowyard needs, a data folder it may
not write to or another configuration error. Fix it and restart Flowyard (in Docker:
`docker compose restart`).

## Tests

```sh
.venv/bin/pip install -r requirements-dev.txt
./run_tests.sh        # the whole suite on SQLite, its database tests on a temporary PostgreSQL database, then vitest
./run_tests.sh --full # the whole suite on both databases (before a release)
```

The PostgreSQL run makes and drops a database `flowyard_test_<random>` on the server of `FLOWYARD_TEST_PG_HOST`
(`localhost`) as `FLOWYARD_TEST_PG_USER` (`postgres`, who must be allowed to create databases and roles); its
password comes from `PGPASSFILE` or `~/.pgpass`. An untracked file `.test.env` beside `run_tests.sh` may set the
three for your machine, one `NAME=value` a line.

- License: [AGPL-3.0-or-later](LICENSE)
- Contributing: [CONTRIBUTING.md](CONTRIBUTING.md)
- Security: [SECURITY.md](SECURITY.md)
