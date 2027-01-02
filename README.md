# Flowyard

Flowyard is a self-hosted workflow automation tool: build workflows from nodes on a
canvas and run them by hand, by webhook or on a schedule.

Everything other tools sell as "enterprise" is part of the one open-source edition:
permissions on individual workflows, complete user administration, LDAP and SSO,
and insights. There is no paid edition and no license key.

It runs [in Docker](#docker), the shortest way to try it, or [on a server without Docker](#a-server-without-docker), with
SQLite or a PostgreSQL of your own.

## Screenshots

![The workflow editor: steps on a canvas, with sticky notes](screenshots/editor.webp)

| | |
|---|---|
| ![The overview of every workflow you may see](screenshots/overview.webp) | ![A run: what every step received and gave on](screenshots/run.webp) |
| **Overview**: every workflow from every project you may see. | **Runs**: each step shows how many items it gave on; a click shows them. |
| ![A step's window with its input, parameters and output](screenshots/step-window.webp) | ![Insights: runs and failures by day](screenshots/insights.webp) |
| **A step's window**: its input, its parameters and its output side by side, and how many items meet each condition. | **Insights**: runs, failures and average time by day. |
| ![The custom step maker, five steps from a name to an installed step](screenshots/custom-step-maker.webp) | ![The editor in the light theme](screenshots/editor-light.webp) |
| **Custom steps**: your own step for a service's API, made in a guide of five parts. | **Light theme**: one click in the side panel switches it. |

The pictures come from a throwaway instance with made-up data.

## Install

### Docker

The ready-made image from [Docker Hub](https://hub.docker.com/r/speedfirecze/flowyard), for `linux/amd64` and
`linux/arm64`, built at every release: nothing to build, no git.

```sh
mkdir flowyard && cd flowyard
curl -fsSL -o docker-compose.yml https://raw.githubusercontent.com/SpeeDFireCZE/Flowyard/main/docker-compose.hub.yml
docker compose up -d                          # starts Flowyard: http://127.0.0.1:8460
docker compose pull && docker compose up -d   # an update
```

Or built from the source:

```sh
git clone https://github.com/SpeeDFireCZE/Flowyard.git && cd Flowyard
docker compose up -d --build                # builds the image and starts Flowyard: http://127.0.0.1:8460
docker compose logs -f                      # what it is doing
git pull && docker compose up -d --build    # an update
```

The image (`Dockerfile`) builds the editor from `frontend/vendor/` and runs Flowyard on Python 3.13 as
its own user (UID 10001). It brings no database: [the first visit](#the-first-visit) asks for one;
a PostgreSQL of your own is reached by its address. Everything Flowyard keeps is in `./data` next to
`docker-compose.yml` (the database choice, the keys, SQLite, the files of runs, the log): back it up
as a folder. Settings go into `.env` beside it (template [`.env.example`](.env.example)): `BIND=0.0.0.0` opens Flowyard to the
network (the default `127.0.0.1` is for a reverse proxy on the same server), `FLOWYARD_PUBLIC_URL`
and `FLOWYARD_TRUSTED_PROXIES` for the proxy. A `./data` that is not empty and not Flowyard's is never
touched: the log says the `chown` to run. A command of `manage.py` runs as Flowyard's user, so that
what it writes into `/data` stays Flowyard's: `docker compose exec -u 10001 flowyard python manage.py …`.

### A server without Docker

It takes Python 3.12 or newer (Debian 13 and Ubuntu 24.04 have it), git, and [Node.js 24](https://nodejs.org/en/download),
which only builds the workflow editor. The Node.js of these systems is older (18 in Ubuntu 24.04), so it comes from
[NodeSource](https://github.com/nodesource/distributions), for every user (that of nvm is one user's):

```sh
sudo apt install git curl python3 python3-venv
curl -fsSL https://deb.nodesource.com/setup_24.x | sudo -E bash -
sudo apt install nodejs                     # node --version says v24
```

Flowyard gets a user of its own, the code in `/opt/flowyard/app` and its data beside it:

```sh
sudo useradd --system --create-home --home-dir /opt/flowyard --shell /usr/sbin/nologin flowyard
sudo -u flowyard -H bash                    # all the next lines as this user, none of them with sudo
git clone https://github.com/SpeeDFireCZE/Flowyard.git /opt/flowyard/app    # the code; the data goes beside it
cd /opt/flowyard/app                        # everything below belongs into this folder
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
bash frontend/install.sh                    # the editor's packages, from frontend/vendor/
npm --prefix frontend run build             # the editor, into flowyard/static/editor/
exit
```

On another processor than x64 (a Raspberry Pi) run `npm --prefix frontend ci --ignore-scripts` instead of
`frontend/install.sh`.

What it is to know goes into `/opt/flowyard/flowyard.env` (every variable is in the table of [Configuration](#configuration);
a comment has a line of its own):

```ini
# the keys, the SQLite database, the files of runs, the backups and the logs
FLOWYARD_DATA_DIR=/opt/flowyard/data
# opens it to the network; leave it out behind a reverse proxy on this server
FLOWYARD_HOST=0.0.0.0
```

And `/etc/systemd/system/flowyard.service` starts it with the server:

```ini
[Unit]
Description=Flowyard
Wants=network-online.target
After=network-online.target

[Service]
User=flowyard
WorkingDirectory=/opt/flowyard/app
EnvironmentFile=/opt/flowyard/flowyard.env
ExecStart=/opt/flowyard/app/.venv/bin/python run.py
Restart=always
RestartSec=5
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now flowyard        # http://<the server>:8460, the first visit makes the first admin
journalctl -u flowyard -f                   # what it is doing
```

That is plain `http://`, where a password can be read on the way: for more than a try put
[a reverse proxy](#behind-a-reverse-proxy) with a certificate in front.

**An update** comes from the browser, *Settings → Updates → Update and restart*, or by hand (`main` is always the newest
release):

```sh
sudo systemctl stop flowyard
sudo -u flowyard -H bash -c 'cd ~/app && git pull && .venv/bin/pip install -r requirements.txt &&
  bash frontend/install.sh && npm --prefix frontend run build'
sudo systemctl start flowyard               # backs the database up and brings it to the new version
```

`manage.py` needs the same variables as the server:

```sh
sudo -u flowyard -H bash -c 'set -a; . ~/flowyard.env; cd ~/app && .venv/bin/python manage.py users'
```

It runs under your own account too, without the user `flowyard`: clone it into your home, and in the unit write your login as
`User=`, the folder as `WorkingDirectory=` and in `ExecStart=`. Without `FLOWYARD_DATA_DIR` the data goes into `~/.flowyard`,
where `manage.py` finds it by itself. Whoever breaks into Flowyard then has your account.

With PostgreSQL the backups need `pg_dump` of at least the server's version, and *Update and restart* makes one first. Ubuntu
24.04 has only 16 of its own (Debian 12 has 15), so for a newer server take it from PostgreSQL's repository:

```sh
sudo apt install postgresql-common
sudo /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh   # adds the repository
sudo apt install postgresql-client-17                          # the major version of your server
```

It may stand beside an older one: Flowyard takes the right one, without a restart.

### The first visit

With no `FLOWYARD_DATABASE_URL` and no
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
.venv/bin/python manage.py reset-password --email you@example.com    # a forgotten password; their API keys go too
.venv/bin/python manage.py migrate                                     # upgrade the database
```

Accounts can be managed there too: `users` lists them, `disable --email …` and `enable --email …`
lock an account out and let it back, `set-role --email … --role admin|member` changes its
role and `revoke-sessions --email …` signs it out everywhere (never the last active local admin with
a password). The team projects a disabled account was the last owner of stay without an owner until an admin adds one.

Until the first admin exists, both pages answer only on IP addresses, `localhost`, the host of `FLOWYARD_PUBLIC_URL`
and those of `FLOWYARD_ALLOWED_HOSTS`, so a web page cannot claim a fresh instance through DNS rebinding.

### Behind a reverse proxy

Set `FLOWYARD_PUBLIC_URL` to the address people use and
`FLOWYARD_TRUSTED_PROXIES` to the proxy's address; otherwise sign-in may be refused as a
cross-origin request. Flowyard needs a host of its own (`https://flowyard.example.com`, no path after it), and the proxy
must let in bodies as large as your files (nginx: `client_max_body_size`, 1 MB unless set). Flowyard believes what the
nearest trusted proxy says: of `X-Forwarded-Proto` and `X-Forwarded-Host` the last value, of `X-Forwarded-For` the last address that is not a trusted
proxy's. With several proxies in a row, the inner ones pass the outer one's scheme and host on
unchanged.

Caddy brings the certificate and passes on all that is needed; its `Caddyfile`:

```
flowyard.example.com {
    reverse_proxy 127.0.0.1:8460
}
```

nginx, in the `server` block of the name:

```nginx
location / {
    proxy_pass http://127.0.0.1:8460;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    client_max_body_size 100m;
    proxy_read_timeout 600s;
}
```

With either on the same server: `FLOWYARD_PUBLIC_URL=https://flowyard.example.com`, `FLOWYARD_TRUSTED_PROXIES=127.0.0.1`, and
no `FLOWYARD_HOST`.

## Configuration

Configuration is read from environment variables. The table lists all of them; the top of
[`flowyard/config.py`](flowyard/config.py) describes them in more detail.

| Variable | Meaning |
|---|---|
| `FLOWYARD_DATA_DIR` | where keys and the SQLite database live (default `~/.flowyard`) |
| `FLOWYARD_DATABASE_URL` | e.g. `postgresql://flowyard@db:5432/flowyard`; unset: chosen at the first visit (`database.json`) |
| `FLOWYARD_SECRET_KEY` | signs the tokens of the pages' forms (default: generated once into `secret_key` in the data directory) |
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
| `FLOWYARD_DOCKER` | `1` in a Docker image built for Flowyard: Settings → Updates then names the commands of an update (`docker compose pull && docker compose up -d`, or a build from the source) instead of offering the button |
| `FLOWYARD_AUTO_MIGRATE` | `0` keeps the server from upgrading the database on start: it then refuses a database at another revision, and you run `manage.py migrate` yourself |

`manage.py` reads the same variables, so that it reaches the database and the encryption key of
the server, and three of its own for scripts (in Docker each needs `-e`: compose passes only the variables it names):

| Variable | Meaning |
|---|---|
| `FLOWYARD_ADMIN_PASSWORD` | the password `create-admin` gives the first admin, instead of asking for it (the older names, `create-owner` and `FLOWYARD_OWNER_PASSWORD`, work too) |
| `FLOWYARD_NEW_PASSWORD` | the password `reset-password` sets, instead of asking for it |
| `FLOWYARD_NEW_ENCRYPTION_KEY` | the key `change-encryption-key` changes to, when the one in use comes from `FLOWYARD_ENCRYPTION_KEY` |

Back up the data directory's `secret_key` and `encryption_key` files together with the
database, or keep the two variables with it; in Docker the data directory needs a volume of its
own, also when the database is PostgreSQL. A lost `secret_key` only refuses the forms of
pages open since before. Without
the old `encryption_key` the secrets stored in the database cannot be decrypted: if the database
holds none, Flowyard takes the new key over on the next start and logs a warning; otherwise it
refuses to start. Then restore the old key (the file, or `FLOWYARD_ENCRYPTION_KEY`). Only if it
is lost for good, `python manage.py forget-encryption-key --discard-secrets` deletes the secrets
it encrypted (enter them again afterwards) and lets Flowyard start with the new key.

May somebody else have seen the key? Stop Flowyard, every server of the instance, and run
`python manage.py change-encryption-key --yes`: it backs the database up, makes a new key and writes every
stored secret with it, so nobody enters anything again. The key before stays beside the new one as
`encryption_key.<its id>`; backups made with it are restored for as long as it is there. A key of
`FLOWYARD_ENCRYPTION_KEY` only you can change: give the new one in `FLOWYARD_NEW_ENCRYPTION_KEY`, then set it for the
server. Other servers of the instance need the new key too, and whoever signed in to a form with a
password does so once more. If somebody may have had the database or a backup as well, change the
passwords and tokens that are in it. In Docker: `docker compose stop`, then `docker compose run --rm flowyard python
manage.py change-encryption-key --yes`, then `docker compose up -d`.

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

## Language and look

The interface is in English, with a Czech translation. English is the default: the first-admin
setup can pick another default language for the instance, admins change it under
*Settings*, and each user can pick their own under *My account*. The browser's language decides
only the pages before there is a database to ask: *Choose the database* and the page of a failed
start. See [TRANSLATING.md](TRANSLATING.md).

*My account* also lists where the account is signed in: each browser with its system, address, since when
and when it was last active. Sign out one of them, or everywhere else at once.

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
role there at once, and it can allow its people API keys of their own. An admin can make a member of a group its
*group admin*, who adds people to it and takes them out on the page *Groups* (by name; the addresses of others only
the admins read).

In a team project every member, a person or a group, has a role:

| Role | What it may do |
|---|---|
| viewer | see the project's workflows, their runs and the members |
| runner | also run the workflows |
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
*Secret stores*, *Runs*, *Files*, *Tasks and backups*, *Database*, *Log*, *Updates* and *Trash*:

- **Users** lists every account with its role, source, state and last sign-in. *Add user* makes a
  local account with a first password, which the user changes under *My account*, or without one: with a mail server
  (*Email*) and `FLOWYARD_PUBLIC_URL` set the person gets an invitation, a link that holds for 7 days and works once,
  to choose it. The sign-in page then offers *Forgot your password?* too, a link by email that holds for an hour. The menu of a
  row changes the role, the exception for API keys of their own and the password, and disables,
  enables or deletes the account. It offers only what you may do: nobody disables or deletes
  themselves, and one who changes their own role is signed out with it. Each item opens its
  dialog on the account's own address (`/settings?section=users&user=<id>`), so the page stays
  light with hundreds of accounts.
- **Groups** are cards with their members and group admins; a group can allow its members API keys of their own.
- **Sign-in** turns local passwords, one LDAP directory and any number of OpenID Connect providers
  (Keycloak, Authentik, Entra ID ...) on and off; turning one off says first how many sessions end.
  *LDAP* takes the server (LDAPS or StartTLS, the certificate checked), a service account, the user
  and group filters and mappings, one a line: `<group DN> → <group of Flowyard>` or `→ admin`.
  *Test connection* shows what the saved directory says about a name, without signing anybody in.
  A *provider* takes its issuer, client ID and secret, the allowed e-mail domains and required
  groups (who gets an account at the first sign-in) and mappings of its groups claim; its dialog
  shows the callback address to give the provider, which needs `FLOWYARD_PUBLIC_URL`. *Test
  connection* checks the form's values (the discovery, the issuer, the signing keys, the client ID and
  secret, and for a saved provider whether it accepts the callback address); when they work it saves
  the provider (a new one turned off) and shows its callback address. With *Reach the provider
  through an internal address* (a provider in the same network, http allowed), the issuer may be left
  empty and the internal address given with its path (`http://keycloak:8080/realms/acme`): the issuer
  is the one the provider names there, which must be its public address. At every
  sign-in the mapped groups and an admin role follow the source: whoever is in none of them there any more loses them
  here, also when the provider then leaves the claim out. An account from a source has no
  password here and its sign-in lasts at most `FLOWYARD_EXTERNAL_SESSION_HOURS`. An account of the directory belongs to
  the entry's own number there (`entryUUID`, in Active Directory `objectGUID`), so somebody moved or renamed keeps it. An
  entry made anew at the same place (a directory built again) is theirs when it has their e-mail address; with another
  address it is somebody else's, who gets an account of their own. When a provider cannot be asked for the groups at a
  sign-in, they stay as they were, and where a group is required nobody gets in.
  *Users* can add an
  SSO account beforehand (e-mail and provider), which the person's first sign-in there links.
  A sign-in at a provider waits for the person's return in the server's memory (ten minutes): a restart in between
  makes them start again, and of several servers on one database it must come back to the one it began at.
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
- **Log** has three logs, chosen at its top. The *application log* shows the end of a log file
  (100 to 2000 lines, all or one level, whole lines in a box that scrolls both ways) and downloads
  the whole file. The *API log* lists every request made
  with a key that exists, refused ones too, the newest first, 25 a page, filtered by the user
  (or the service keys), the key and the start of the address, and downloads as text. Flowyard writes its log to
  `<FLOWYARD_DATA_DIR>/logs/flowyard.log` (only its own user may read it). The page and the
  download replace every password, key and token Flowyard knows, and whatever looks like one,
  with `***`. What Flowyard prints on the console stays where the service manager puts it
  (`journalctl`, `docker compose logs`). The *audit log* lists what people did, the newest first, 25 a page:
  who signed in and from where, who gave whom which rights, who changed a credential, a workflow or the
  settings, who downloaded a file of a run. Filter it by who (a part of a name or an e-mail), what, the start of the address and the days;
  it downloads as text with every detail. It never holds a password or another secret. Refused sign-ins stay
  for 90 days, everything else until the log rotates.
- **Log → Rotation**: each of the three logs is put aside at a number you choose, of MB (1 to 100) or of days (1
  to 365), or at once with *Rotate now*, and a new one begins. So many older ones stay (0 to 100), to be
  downloaded on the same page; the oldest beyond them is deleted. The application log starts a new file as it
  writes a line, at 10 MB with 5 older ones by default; by days, also at 100 MB. The API log and the audit log
  are kept in the database: the task *Rotate the logs* looks once an hour whether it is time, writes their lines
  into a text file (`logs/api` and `logs/audit` in the data folder, for Flowyard's own user only) and deletes them
  there. The API log goes after 15 days by default, with one older one kept; the audit log stays whole until you
  choose a number. A backup does not have the older logs: they are files on the server that made them. What still
  waits to be sent on stays in the log, a request with an API key for 30 days at most. Refused sign-ins, which any
  stranger writes, are never put aside, and by its size the audit log goes once a day at most: nobody pushes the
  older ones out by writing much.
- **Log → Send the log on**: each of the three logs can also go elsewhere, each with a setting of its own and
  *Test and save*. *OpenSearch or Elasticsearch* (`_bulk` into one index) and a *webhook* (the lines as a JSON
  array; Logstash's http input takes it too) get each line within seconds, signed in with a user and password,
  an API key or a token. People get a message: an *e-mail* to the addresses there, or *Telegram*, *Discord* and
  *ntfy* as *Notifications* has them, at most every 15 minutes, every hour or once a day, and only when there
  is something new; it has the newest lines that fit and counts the rest. Secrets are replaced as on the page.
  While the target is away the lines wait: those of the audit log and of the API log in the database (of the API
  log for 30 days), so neither a restart nor a second server loses one. A line comes twice when its
  answer was lost: the same letter by letter, and in an index one document. Those of the application log wait in
  memory, at most 10,000, and go once more as Flowyard stops. One line a target fails with while it takes the
  others is left out, counted on the page and named in the application log. No redirect is followed. Turned off or
  sent elsewhere, the old target still gets what was there by then: the audit log's last line is who did that.
- **Notifications** tell of what goes wrong, for the whole instance: through *Email* (addresses, by the
  instance's mail server of *Email*), *Telegram* (a bot's token and a chat ID), *Discord* (a webhook) and *ntfy* (a
  server, https://ntfy.sh by default, a topic, an optional token, a priority), each on or off with *Test and save*;
  its secrets are kept encrypted and never shown again. It tells only of the instance's own troubles, which a
  step *Notify* in a workflow cannot see (a workflow tells of its own failures through *Notify* in its *On error*):
  a **secret store failing**, **sign-in through LDAP or SSO** not working (the directory or provider does not
  answer), the **instance's mail server failing**, **Email received** not reading its mailbox in production, a
  **maintenance task failing**, the **disk running out of space** and a **slow database** (the limits of both are set
  there), and a **step that got stuck** (it did not stop, so its run was ended without it); and only on a change: the
  first failure, then "works again" once it has not failed for five minutes. Each event's title and text are yours,
  with its variables (`{store}`, `{provider}`, `{task}`, `{error}` …; *What the variables mean* lists them), and
  *Default texts* puts them back. `{link}` is a full address with `FLOWYARD_PUBLIC_URL`.
- **Tasks and backups** runs the instance's maintenance tasks, one at a time even across processes,
  each with its schedule (on or off; every few hours, every day, every few days, once a week; a time), *Run now*, its
  last run and what it did: **Upkeep of runs**, **Empty the trash** and **Rotate the logs** (every hour),
  **Check for updates** (off by default: whether a new
  release is out), **Accounts gone from LDAP** (off by default: deletes
  the accounts the directory no longer has, or disables and marks those others rely on, with workflows, a team project
  or a shared credential of their own) and **Backup**: when (a time in the instance's time zone), how often (every day, every few days, once a
  week), how many to keep (7 by default) and where (`backups/` in the data folder, or a full path; or one
  place of *Where the backups go*: Amazon S3 or a compatible one such as MinIO, Azure Blob by its account key or a SAS
  token, or WebDAV such as ownCloud, OpenCloud and Nextcloud, with *Test and save*; the backups go there only, kept
  there, optionally encrypted with the backups' password (AES-256) before they leave; one that cannot be sent stays in
  the data folder, said; the backups before an update or a migration always stay in the data folder), on by default
  at 03:00. *Back up now* runs it at once; the card says how the last run ended and when the next one is. A backup
  is the database, and the files of the runs when *Back up the files of runs too* is ticked (SQLite through its own backup API, PostgreSQL through `pg_dump` of at least the server's
  version: the Docker image brings those of PostgreSQL 17 and 18, a newer server needs its major in the Dockerfile's
  `PG_CLIENTS`; without Docker install `postgresql-client-<major>`), written whole or not at all, readable by Flowyard's user only, with the
  encryption key's id and the schema's revision in a `.json` beside it. Keep the key apart: a backup is restored
  only with the key it was made with (the one in use, or one kept beside it as `encryption_key.<its id>`), and only by the same or a newer Flowyard. Restore only backups Flowyard
  made itself: a PostgreSQL backup is SQL that `psql` runs, so a file from somebody else can run commands on the server. *Download* gives the backup with its `.json` in one `.tar`, which `manage.py restore` takes;
  *Restore…* (confirmed) restarts Flowyard, which writes the backup into the live database before anything opens
  it, then migrates it; everybody signs in again after it, with the passwords of the backup. Every restore first backs up what is there; so do a migration of a database with data (once per starting
  revision) and an update from *Updates*, which a backup that fails stops. Without the web:
  `manage.py backup`, `manage.py backups` and, with Flowyard stopped, `manage.py restore FILE --yes`.
- **Trash** holds what was deleted: a deleted workflow or team project goes there instead of
  away, and nobody sees it any more. A workflow in the trash is switched off; restored, it comes
  back out of production and has to be deployed again. A workflow comes back only into a live
  project (restore its project first), a project only while no other team project took its name.
  What stays longer than the days set here (30 by default, 1 to 3650) is deleted for good, at most
  once an hour; *Delete for good* does it at once.
- **Updates** shows the running version and asks GitHub for new releases of a repository
  (`SpeeDFireCZE/flowyard` by default, changeable): only when you press *Check for updates*, or once a day when
  you switch the daily check on. A newer release puts a button at the foot of the side panel; its window shows
  the notes of every release you skipped. An admin updates there with *Update and restart*: Flowyard checks that
  the new version runs here (the Python of `python-minimum`, a trial of its packages, Node.js when the editor
  changed) before downloading anything, downloads exactly the release the window showed (the commit of its tag
  on the followed branch, `git merge --ff-only`; never whatever else the branch holds, and only over https or
  ssh), installs the packages, builds the editor when it changed, puts the old code back if one of them fails,
  and restarts itself; the database is migrated by the new version when it starts. This works where Flowyard was
  installed with `git clone` on a branch that follows the repository and may write its own folder; elsewhere the
  window says why not (in Docker an update is a new image: `docker compose pull && docker compose up -d`, or
  `git pull && docker compose up -d --build` of one built from the source). Of several servers on one database stop all before the first one
  starts with the new version. *Restart Flowyard* restarts it without an update. Admins
  read and change the tab. The update runs while the page waits for its answer, which can take minutes when
  packages change: behind a reverse proxy allow it that long (nginx: `proxy_read_timeout 600s;`). If the proxy
  gives up first, the update still finishes and Flowyard restarts; open the page again after a while.

A new key, of your own (*My account* → *API keys*) or a service key, is shown once, right after it
is made, with *Copy*: the page after the form takes it from the server's memory, where it waits for
ten minutes for the account that made it, and a reload or the way back no longer shows it.

## Workflows and projects

The start page, *Overview*, lists every workflow of the projects you see. A search finds
workflows by their names and tags; neither case nor accents count, so `creme` finds "Crème". The
list can be filtered by one project and one tag and sorted by the last change, the name or the
newest first, and it comes in pages of 5 to 100, as you choose. With JavaScript the list follows the filters in place
and the address bar follows the list; without it the button *Filter* sends them. A row opens its
workflow, and its menu duplicates, moves or deletes it. A workflow's page holds its name,
description (up to 2000 characters) and tags, and shows its flow; *Open editor*, or a click on the
flow, opens the editor over the whole page.

In the **editor** a click on the empty canvas opens *Steps* at the right: a click on a step adds it
where the canvas was clicked, and a step dragged from *Steps* lands where it is let go. *Steps* opens folded:
*Flowyard* holds Flowyard's own steps under Triggers, Actions, Logic and Data; under *Services* each service has
its section, its triggers inside; the search opens what matches. A field with common values
offers them in a list as you type, anything else may still be typed: a CSV's separator, the time zone, a
date pattern (with now written in it), an HTTP code by its name; the Webhook's signature is filled in for GitHub,
Gitea or Shopify at once; Schedule's time is picked with a time picker. A field that names a field of the data
(Sort, Summarize, Split out, Merge, Compare…) offers the names the step's input has, and a field dragged from the
Input panel onto it writes its plain name. Sort's fields, Summarize's calculations, Switch's cases and the
SQL steps' parameters are rows (up to 10, 25 cases, 200 parameters), added, removed and moved; each of Switch's cases keeps
its output, so its connections stay when other cases come and go. A workflow, an exported file or a run of an older
Flowyard is converted when it is read. With the step's credential chosen, **Load from the service** fills a field's
list from the service itself: a mailbox's folders, an AI provider's models, Akamai's contracts, groups and
properties, a Discord bot's channels, Jira's projects, issue types, priorities and statuses — by an editor who may use
the credential, through the same guard of hosts as a run, nothing kept. Steps move by
dragging and connect from the dot of an output to the dot of an input; *Delete* removes what is
selected, and Ctrl+Z / Ctrl+Shift+Z undo and redo. The mouse wheel held down moves the canvas; the right
button opens the editor's menu (a long press on a touch screen), where *Add a sticky note* sticks a note to a step's
side or puts it anywhere on the canvas; notes are saved with the workflow. A click on a step chooses it and shows its
bar, a double click (or the pencil in the bar) opens its settings: *Input*,
*Settings* and *Output* (the data of the editor's last run). A step that is renamed takes along the expressions that
read it by its name (`steps["Fetch"]`), and one that reads a step the workflow does not have is marked. *Save to UAT* keeps
an unfinished workflow
(warnings at its steps); *Save to production* wants it complete: a trigger, every required value,
connections between existing steps and no circle. An environment turned off by hand stays off after a save. A webhook's
path is unique in its environment. A workflow has at most 500 steps and 2000 connections; a text field of a step takes
10 000 characters, the HTML of an e-mail 100 000. A JSON with a mistake stays in its field and its step is marked:
nothing is saved or run until it is mended.
*Versions* lists the saved versions, the newest first, with who saved each, when, and which is in UAT or
production: *Open* shows one read only (the canvas and its steps' windows), *Compare with the editor* shows what
differs, *Restore into the editor* puts it there as an unsaved change (Undo takes it back; *Save* makes it a new
version), and *Compare UAT with production* shows what differs between the two. *Settings → Runs* keeps the last
50 versions of a workflow (0: all); the one in UAT, the one in production and those a run or somebody's unsaved changes
still name stay.
*Changes* compares the editor with the version in production (or UAT); when somebody saved a newer
version meanwhile, a save shows the changes against it and *Merge* puts that version in the editor
with copies of your added and changed steps beside it, for you to connect; what it did not take over (steps and
connections you removed, packages, notes) stands listed beside. Viewers and runners see the editor read only.

Unsaved changes are kept for you on the server a moment after each one, so they are there when you come back, on another
computer too. When they cannot be kept (you were signed out, the server is away, another window keeps its own) a bar says
so and why, the editor tries again by itself, and leaving the page asks first.

*Import steps* puts the steps of a file into the open workflow, as pasted ones: a workflow's export or a file of
steps, under the workflow's steps from its left (never over them, room kept for their notes and the packages'
frames), with their connections and notes, in one *Undo*; the canvas then shows the whole. *Export* gives what the canvas
shows (unsaved changes and an older version too) or the chosen steps as such a
file, only their structure or with their settings. A credential never goes into a file nor comes from one: the steps
put in ask for theirs again. Steps copied from another Flowyard come without their credentials, the people and the
workflows they name; a start keeps its path unless another one has it.

**Packages.** *Pack into a package* (over several chosen steps with one way in and one way out, or in the menu of the
right button on a step) puts them into a frame of their own, folded or open, and the step *Run package* runs them in the
flow, from as many places as you like; each call gets what came in at the frame's *Package input* and gives on what
reaches its *Package output*. *Unpack* puts them back. A package holds no start, Loop, Approval, Form or other *Run
package*.

**From n8n.** *Import* on the overview and *Import steps* in the editor also take a workflow exported from n8n (or
steps copied in its editor). Its nodes become Flowyard's steps where there is one: the starts (manual, webhook, form,
schedule, a mailbox, Telegram, Jira, an error, another workflow); IF, Filter, Switch (rules on one value), Merge, Wait, Loop,
Compare Datasets, Execute Workflow, Stop and Error; Set, Code, Split Out, Limit, Sort, Remove Duplicates, Rename Keys,
Aggregate, Summarize, Date & Time, Crypto, XML, HTML, Markdown, Convert to File, Extract from File, Compression; HTTP Request,
Respond to Webhook, the page that ends a form, GraphQL, Send Email, Telegram, Discord, SSH, FTP, Jira, PostgreSQL and MySQL
(a query, and the statement that reading, inserting, updating or deleting rows stands for); with their connections, their
retry, failure and off settings, their notes, and the sticky notes. Where one node does what two steps do here, it becomes
two.
Expressions become Flowyard's: `$json.a` → `json.a`, `$('Fetch').item.json.id` → `origin["Fetch"].id`, `"No. " + $json.id`
→ `No. {{ json.id }}`, `$json.paid ? "yes" : "no"` → `"yes" if json.paid else "no"`; `??`, `||`, `` `a ${b}` ``, the usual
methods of texts and lists (`split`, `replace`, `join`, `includes`, `toFixed`, …) and `Math`, `JSON`, `Number`, `String`
and `Object.keys` too. They give what they gave there: a number written as a text counts as one, `==` takes `5` and `"5"`
for the same, a field is of the kind the node says. A few things are Flowyard's own way: nothing in a text is empty (there
`undefined`), a list or an object in a text is JSON (there `a,b`), an empty list or object counts as nothing in `||`, `&&`
and `? :`, an emoji is one letter (there two), and `.` in a regular expression takes a carriage return too. Functions
(`map(x => …)`), patterns (`/a/g`) and dates stay in JavaScript, and the note says so. Of a loop that nothing leads back
to only the first batch runs, and a step that is off gives on by its first output, both as there.
HTTP Request comes set to give *only the body*, as n8n does, so what is behind it works with the answer itself; its file is
`file`, and whatever else has another name here is read by it (a command's `stdout` → `command.output`, `concatenated_name`
→ `join_name`). A form's fields get names of small letters, digits and `_` (`URL` → `url`), and what reads them reads those;
a webhook or a form that asked who calls stays closed until you set that up here. A JSON body written as text with `{{ }}`
becomes JSON. Dates count in the time zone of the workflow, or of your instance when the file says none.

A node without a step here, or with settings its step does not take, becomes a step of the same name that **stops the run**
until you set it up, so nothing behind it works with the wrong items; its note says what it was, which of its outputs led
where, and its settings. So does a call that would go out without its query, headers or body. A note on
any other step says what did not come along: a setting, an expression still in JavaScript, a field nothing here gives, the code
to check, a whole item that is not the same here. Only a Loop goes round here: a connection that led back by itself is left
out, and said. No credential comes in: a
note names the one the node used in n8n, to choose here again; a password typed into a call (under a name such as `password`,
`pwd` or `token`, in its address or a header) leaves the workflow for `{{ secret }}`, and its note asks for a *Secret*
credential; one typed into any other step stays there, and is said. A webhook's address here
differs from n8n's: change it where it is called; a path another workflow has already gets a number.

**Runs.** *Run* in the editor runs what the editor holds, even unsaved, in UAT; *Run* on a workflow's
page runs its UAT or its production version (a runner and up): a menu when both have a start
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
a failed item as its *Settings* say: *Stop the run* (the default), go on with the item as it came, or
send it to the step's output *Error* (then on the canvas; the item there has the reason in
`{{ json.error.message }}`), with up to 5 retries 1 to 60 seconds apart (what a service did before its answer was lost is
done again: a second issue, a second message). The editor's tab *Runs* lists the workflow's runs, the newest first, with filters of state and environment; a run's own flow is drawn as it ran, and a
click on a step opens its window with that run's data. *Runs* and *Insights* in the head of the
workflow's page open the tab *Runs* and the workflow's insights (without JavaScript the page lists its
runs), and a run's address opens the tab *Runs* with it (without JavaScript it lists every step with
its data).
*Tidy up* in the editor lays the flow out left to right, branches under each other (one *Undo*). A run keeps what came in
and went out of each step up to 1 MB, with the exact counts; a run may take 10 minutes; a step may
give at most 100 000 items and about 64 MB of data. Files (binary data) are kept apart, under `files/` in the data
folder: at most 100 MB each and 1 GB for one run; they go with their run, so back that folder up together
with the database. A step that reads a file takes one of at most 64 MB, a JSON file or XML of at most 10 MB; an answer
taken as data has at most 10 MB, one of *Respond to webhook* 1 MB. HTTP Request calls only public addresses (its SSRF
guard is always on); an answer that is neither JSON nor text becomes a file. Restarting the server ends a run in progress
as an interrupted error, never as one that runs for good.
Whoever may run a workflow stops its runs: *Stop* in the editor in the place of *Run* as long as the run goes on, *Stop the run* in the run's view. An admin sees
what runs now in the whole instance and what waits for a place in *Settings → Runs*, with the step each run is at and for how long, and stops any of them. A
stopped run ends at its next step, and most steps end what they wait for at once. One that does not react for 15 seconds, or that is 30 seconds past the time
limit, is ended without its step and gives its place to the next one; the step holds its memory until it ends by itself or the server is started again. A
server leaves at most 20 such steps behind, and one more keeps its place. A run that called the stopped one and waits for it ends with it.

**Insights.** *Insights* in the menu sums the runs of the workflows you see in *Production*, *UAT* or *All*
(a choice at the top, production by default), by hand too: runs, failures, the failure rate and average time of the
finished ones, and the time saved (successful runs × the minutes a run saves, set on each workflow's page). Choose
the last 24 hours (by hours), 7, 30 or 90 days, a year, or chosen days (at most 731), in the instance's time zone, and
a project; the chart is drawn on the server and its numbers are a table too. The sums are kept apart
from the runs, so deleting old runs changes no number; hours older than 90 days become days, and
sums older than two years go.

**Triggers.** Besides *Manual trigger*, a workflow starts by:

- **Form start**: a web page with the fields set in the step (text, long text, number, e-mail,
  date, a choice, a checkbox, a file; required or not, with hints; a field may be shown only when an earlier one
  equals, does not equal, contains, does not contain, starts with or ends with a value, or is empty or not)
  at `https://<your Flowyard>/form/<path>`
  (the production version while *Production on* is ticked), `/form-uat/<path>` and `/form-test/<path>` (once,
  while somebody *Listens for a test send*). It may be open to anybody, ask a name and password set in the
  step's window (kept hashed, outside the workflow; a sign-in page of the form, 12 hours, 10 wrong tries a
  minute), or let in only Flowyard's users who may run the workflow (the run is theirs, its item says who
  sent it, by name and e-mail, which whoever reads the workflow's runs sees; the form says so). A send is checked field by field and runs the workflow once (a double click too) with the values by
  name and its files (the cap of a file for all of them together); the browser goes at once to a page that waits
  for the run (a reload sends nothing again) and shows
  what **Form ending** set: a page (a title and a text with the run's data, as text, and *Start again*) or
  a redirect to an http or https address; without one, *Sent.*; a failed run, *Something went wrong*, never
  its error. The browser's *Back* stays on that page while the run works, and gives an empty form once it has
  ended. A send's page opens only in the browser that sent it, for 24 hours. A form's path may be a
  webhook's too (other addresses).
- **Webhook**: `https://<your Flowyard>/webhook/<path>` runs the version in production while
  *Production on* is ticked, `/webhook-uat/<path>` the version in UAT while *UAT on* is; otherwise
  the address answers 404, and another method than the step's 405. The call becomes the first item
  (`body` as JSON, the fields of a form or text, `query`, `headers` without `Authorization`,
  `Proxy-Authorization` and `Cookie`, `method`, `path`, and `url`: the whole address it came to, as it came, a public
  one or a cluster's own; later steps read it as `{{ steps["Webhook"][0].url }}`); the files of a form go to the item's
  files (a second one under a name as `<name>_2`).
  A body may be 2 MB (a form with files: the cap of a file and 2 MB for its fields). A call that comes
  in while the workflow goes to the trash or its environment is switched off runs nothing (404). The
  answer is `202` at once, or,
  with *Answer: after the last step*, the first item of the last step as JSON (10 MB at most) within 60 seconds
  (`500` when the run failed, `202` when it takes longer), or with *Answer: when Respond to webhook
  answers* the code, body and headers of the run's first *Respond to webhook* (`500 no_answer` when the
  run ends without one). 1 000 runs of a workflow waiting answer `429`. The step's window shows its
  three addresses with *Copy*: production, UAT, and `/webhook-test/<path>`, which answers once while
  somebody who may run the workflow *Listens for a test call* (two minutes): the call runs what is in
  the editor, saved or not, and the editor shows that run. **Caller proves itself** says who may call:
  - *No*: anybody who knows the path.
  - *Token*: `Authorization: Bearer <token>`. Flowyard makes two tokens for the step, one for the production
    address and one for the UAT and test addresses, shown in its window to those who may edit the workflow (with
    *Copy* and *New token*, which stops the old one at once), kept encrypted, never in the workflow (its versions,
    an export or a copy).
  - *User and password*: `Authorization: Basic` with those of a credential; 10 wrong ones a minute from one address.
  - *Signature*: an HMAC of the body by a *Secret* credential, in the header you name (SHA-256, SHA-1 or SHA-512; hex
    or Base64; a prefix such as `sha256=`).

  A call without the right one gets `401` and runs nothing (`503` while its credential cannot be read, as with a
  vault down: the sender tries again); a change takes effect with the version saved to that environment.
  A call that runs nothing is one line in the log: the kind of address, the path, the method, the answer,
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
- **Jira: event**: starts when something happens in Jira Cloud or Data Center (issues,
  comments, links, worklogs, projects, versions, sprints, boards, users, Jira's settings), optionally
  only for issues of a JQL. Jira calls `/webhook/<path>?token=<the step's token>` (UAT: `/webhook-uat/…`);
  with a credential of a Jira administrator, Flowyard registers the webhook in Jira itself while the
  environment is on and removes it when it goes off (within half a minute); without one, the step's
  window shows the address and the events to tick in Jira. Jira Cloud signs its calls with a secret of
  the registration's own; once a signed call came, an unsigned one is refused. A webhook Flowyard can no
  longer remove (its credential gone) is said in the step's window: remove it in Jira, then *Forget*. One at another
  address (a copy of Flowyard restored elsewhere, `FLOWYARD_PUBLIC_URL` changed) or in a Jira the credential no longer
  names stays there, and the window and the log say where: remove it in Jira, or each event may start the workflow twice.
- **Email received**: each mail that arrives in a folder of an IMAP mailbox ([below](#email-received)).
- **Telegram message** and **Discord message**: each message a bot gets in its chats (those you list, or all; only
  commands when you like), or each new one in a channel, looked at every 5 to 300 seconds, by *Only when* too. As
  Email received: only what comes after the first look, once, in UAT only with *Run in UAT too*. One bot feeds
  every step that uses it.

**Steps.** *Jira* (issues, comments, attachments and users of Jira Cloud or Data Center,
the API chosen by the credential's kind; text written plainly, Cloud's rich text read back as
`<field>_text`); *Akamai* (purge the cache, an activation's state, or any call of Akamai's API, signed with
EdgeGrid: the path after the credential's address, common paths offered, Property Manager's IDs with their prefixes,
the answer's headers when asked); *HTTP Request* (gives `{status, headers, body}`, or only the body: its fields, or an item for
each element of a list; a JSON body, a file of the item as the body, or a form:
the JSON body's fields, urlencoded, with a file as multipart; a body goes with every method that has one, `GET` too;
*Authentication* by a credential, and a *Secret* credential
put where `{{ secret }}` stands behind the address's `?`, in a header, the query or the body as the call goes, only to
the secret's hosts, as it is (an expression that changes it is refused), never in clear once the call was encrypted, never in the run's records; *Do not check the server's certificate*, off, for a server of your own with a
self-signed one), *IF* (conditions: equals, does not equal, contains, does
not contain, starts with, does not start with, ends with, does not end with, greater, at least, less, at most, is empty,
is not empty, matches or does not match a regular expression; all or any of them, also in groups) and *Set fields*; *Filter* (keeps the items that meet IF's conditions); *Switch* (an item
to the first of its cases, up to 25, whose condition on its value holds, else to *Other*, which can be turned off: such
an item then goes nowhere; is empty and is not empty need no value, any other with an empty value holds for nothing; on
the canvas each output is named by its case's text, with its condition when it is not equals, or its number when the
step says so, and the step is as tall as its outputs);
*Merge* (inputs A and B: A then B, by position, or by a field: a number meets the text that writes it, two texts only the
same text, an empty value nothing; the fields of B win, the files of both stay; optionally only when both give items);
all of them, and *Remove duplicates* and *Summarize*, ignore blanks and line ends around a text and read a no-break space as a
blank, and a text of blanks alone is empty (capitals and the blanks between words count; a regular expression and `==`
compare to the letter; yes meets `true` and `TRUE`);
*Compare two inputs* (A and B paired by key fields or by their order, out by *Same*, *Different* - both, and the
fields that differ -, *Only in A* and *Only in B*; the fields compared named, or all);
*Wait* (0-300 seconds; a stop and the run's time limit cut it); *Stop and error* (ends the run with
your words); *No operation*; *Respond to webhook* (above). Data: *Sort*, *Limit*, *Remove duplicates*,
*Rename fields*, *Split out*, *Aggregate* (a field is named with a dot for depth, and by its own name when that has
dots; in a list of several a name with a comma stands in quotes: `id, "Price, CZK"`), *Summarize* (groups with count, sum, average, minimum,
maximum, joined texts; a dash or an empty value is left out of a sum, one such as `10 EUR` stops it. A number may be
written `12,50`, `1 250,50`, `1.250,50` or `1,250.50` too, here as in *Sort* and in conditions. What a comma or a dot means
is seen in the whole field: beside `980,00` a `1.250` is more than a thousand; where nothing shows it, `1,250` is no
number), *Date and time* (patterns YYYY MM DD HH mm ss, time
zones), *Cryptography* (hashes, HMAC, UUID, random text, Base64), *Code* (a few lines of JavaScript in QuickJS, apart from
the server, with 256 MB of memory and 60 seconds at most; a whole number of more than 15 digits comes in as a text, or
JavaScript would change it; its field
numbers its lines and checks it as it is written: the syntax by QuickJS itself, a name nothing declares and n8n's
names such as `$input` underlined, each finding listed with its line and column, a click puts the caret there; the line
the last run failed on is marked; a step that does not compile cannot go to production). Files and formats: *Convert to file* and *Extract from
file* (CSV, JSON as a list or an item a line, text; the blanks around a CSV's names and cells, or around a text, go when
the step says so, as a new one does; and base64: a file as base64 text in a field, or a field's base64 text as
a file, one an item), *XML* (a DOCTYPE is refused), *HTML* (CSS selectors), *Markdown* (these two apart from the server
too),
*Compression* (zip, gzip; at most 100 MB and 1 000 files unpacked). Flow control: *Loop in
batches* (the steps after its Batch run once for each batch; a connection back into its Back, the
only one that may close a circle, gathers what Done gives after the last batch; the canvas says how
many batches each step ran), *Approval* (sends a request with a link through *Notify*'s channels and waits,
for days when need be and without a worker, until anybody with the link, or the people and groups you choose, signed
in, approve or reject it, or it expires; a reminder and a comment if you like), *Form* (the same for a form: its
answers go on with the items), *Run a sub-workflow* (sends the items to a workflow that starts with *When a
workflow calls*, in one run or one for each item; waiting, it gives what that run's last step gave: the last one with
nothing after it that got any items)
and *When a workflow calls* (who may call: workflows of its project, or any). A called run is a run
of the called workflow, of its UAT or production version as the calling run's environment, at most
5 runs one after the other; with waiting it runs at once in the calling run's worker, under its time
limit, and stops with it. A call acts for whoever saved the version that runs, else (the editor's unsaved content) for the
person who started it: they must see the called workflow and be at least a runner of it (*Any workflow* opens it
to other projects' workflows, never to people who may not run it). Who reads the run and does not see the called
workflow is not told its name. Done gives what came back in the
order of the batches (within a batch, of the ways back); after Done an expression that reads a step
of the loop's batch sees its last batch.

**Testing a flow.** *Run* with a Webhook or a Form start listens on the step's test address (never a made-up
call), unless data are pinned to it; Run on the workflow's page opens the editor listening. A mouse over a step
(a tap on a touch screen) shows a bar of icons over it: *Run to this step*, *Turn off* (or on), *Remove the step* and *Edit*. *Run to this step* runs only the way from the start to it and takes, from the editor's last run, the
data of the steps before it that did not change (nor the connections into them), the call of a Webhook
start too, so the same data go on to the next step without a new call; with nothing to take from such a start it
listens, unless the way from it leads only through pinned steps and nobody reads its data. The canvas marks such steps (↺)
and the steps changed since the run (with what comes after them). With several starts leading to the
step, it asks which. *Edit* (or a double click) opens the step; Tab reaches a step and Enter shows its bar; a
runner who may not edit gets the bar too, with *Open the step*. The open step has *Run to this step* in its head, with
*Run the whole workflow* behind the arrow: its window stays open and shows what came out of it, or which other step
failed and why, with a button that opens that one. A test call gets what the last step
gave when its run stops before *Respond to webhook*, or when data are pinned to that step.

**A step turned off** (its bar, or its window's *Settings*) is hatched and marked *Off*: a run does not run it and
passes its items on to every output of its own (IF's true and false, each branch of Switch); a turned-off *Loop in
batches* gives them to *Done*. A start step is never turned off (turn the workflow off instead). A turned-off step
needs none of its values for production; Undo takes the switch back, and *Changes* says *Turned off* or *on*.

**Pinned data** are the editor's only: *Pin this output* in a step's window (after a run of the editor),
*Pin the last run's output* (a step not in it: the workflow's newest run that gave the step's whole output, any
environment, never another editor's run to a step), *Pin an earlier run's output* (a step in it: the newest other run
that gave it) or data typed by hand mark the step on the canvas, and the editor's
runs then take them instead of running the step. In a run by hand they are there whatever comes before them, and a step
that leads only to pinned ones does not run, unless a later one reads it; an output the step no longer has is left out.
*Run* waits for no call when data are pinned to its Webhook or Form start. A test call goes through the whole flow as in
production: the start gives what came, and a pinned step gives the data that the editor which listens shows when the flow
comes to it; the caller gets such data too when the answer is made of them. In a loop a pinned step gives its data once,
with the first batch that comes to it. A pin is the step's output in its
window, shown as one, and the next steps' input before they run, overriding what the step gave in the last run. Such a run
is a debug run: as in a run to a step, *Approval* and *Form* ask nobody in it and go on with their answers for debugging;
only a test call through the whole flow asks for real. Pins are for trying the
flow out: kept with the workflow for its editors until *Unpin* or the next save, which drops them all so every
step works as saved; a pin taken from a run is a copy that outlives the run's keep days (the audit says which run it
came from).

**Debugging step by step**. Every run to a step is a **debug run**: the canvas and the step windows
show its data, but the tab Runs, the workflow's runs, Insights and the retention's count do not see it, and
there is one per workflow and person (a new one replaces the person's older one once it ended). *Run* of the
whole workflow is recorded as before. The editor opens with the person's newest run of its content, so
debugging goes on after a reload. The window of a step that has not run shows in *Input* what the steps before
it gave (each input of a Merge apart), and when some of them have no data, *Run the steps before* runs up to
the step without it.

**Expressions.** `{{ }}` in a step's parameters reads the item (`json.a.b`, `binary`, `index`), all
the step's items (`items`), the outputs of the steps that ran before it by name
(`steps["Fetch"][0].id` is the first item), the item of such a step this one was made of (`origin["Customers"].email`: for
each item its own, whatever steps stand between; where they put items together and nobody can tell, the run stops and says
so), the project's variables (`vars.region`), `workflow`, `execution` and `now`, in a sandbox. `json.price | number` is the
number a text writes; one that writes none stops the step. `json.price | decimals(2)` has two decimals, a half rounded up as on
a bill. `json.paid | text` is a value as it stands in a text: nothing is empty (`text(none)` leaves it as it is), yes is `true`,
`10.0` is `10`, a list is JSON; `~` and the filters of texts (`trim`, `upper`, `replace`, `shell_quote`…) take it so by themselves, Jinja's own
`string` as Python writes it. `json.order | stringify` is its JSON as JavaScript writes it, `| tojson` one with the names in order and
no apostrophe, for a command, `json.name | inside_quotes` a text for a place that stands in quotes already (`summary ~ "{{ … }}"`),
`json.answer | fromjson` the data such a text holds. `json.id is alike "5"` takes a number and its
text for the same.
What is to be done with a value stands behind it, one change after another: `json.url | split("/") | last` is the last part of a text,
`| at(2)` the third, `| at("customer.email")` a field of an object; `| cut(0, 5)` takes characters, `| pad(4)` makes `0007`,
`| wrap("No. ", ".pdf")` puts texts around, `| if_empty("?")` stands in for nothing and a text without a word in it, `| extract("number")` finds the first one (or an `"email"`, a `"url"`, what a pattern fits).
`| amount` reads a number as people write it (`1 250,50`), and so do `| plus(1)`, `| minus(1)`, `| times(1.21)`, `| divided_by(3)` and
`| rounded(2)` (or always `| rounded(0, "up")`), which count in decimals: 0.1 and 0.2 are 0.3. `| date("DD.MM.YYYY HH:mm", "Europe/Prague")`
writes a date, `| date("YYYY-MM-DD", written_as="DD.MM.YYYY")` one that is written so. Of a list, `json.rows | pluck("customer.email")` takes a
field of each element, `| ordered("price", reverse=true)` puts them in order and `| distinct("id")` leaves each once, as the steps *Sort* and
*Remove duplicates* do. Methods go by their names in JavaScript too, and never change the data: `json.url.split("/").pop()` is the last part,
`json.tags.length`, `json.name.trim().toUpperCase()`, `json.name.includes("a")`, `json.tags.join(", ")`, `json.price.toFixed(2)`. An
expression that asks for what is not there says what that was. Regular expressions:
`regex_test(text, pattern)`, `regex_extract(text, pattern, group)`, `regex_extract_all`,
`regex_replace(text, pattern, replacement)` (`\1`, `\g<name>`) and `regex_split`; IF and Filter
have *matches* and *does not match* the regular expression. A match may take one second, a quarter of
it with a group that repeats (write such a one as `(?:…)`), and give 100 000 matches; a pattern has at most 1000 characters, 30 000 parts with
what has to come `{n}` times written out, a text 1 MB. In a step's window a field of its input (or,
by *Data of*, of an earlier step: `origin["Name"].field`, for each item its own, or the first one, `steps["Name"][0].field`, where a step
between has put the items together; a step that has not run yet offers the steps leading to it) goes into a
parameter by dragging it or by *Insert*, and a parameter with `{{ }}` shows its result for the first item of the run
shown, each row of a name and a value and each condition too. *Insert* writes the value the way the place needs it. A text with blanks around
it gets `| trim`, *Code* gets JavaScript, and a setting that asks for the name of a field (*Sort by*, *Rename fields*…) gets the name. In a
command the value is one word (`| shell_quote`, for sh, bash, zsh and fish). In an SQL query it is `%s`, with the value among the parameters. JQL and
GraphQL get `| tojson`, or `| inside_quotes` where the quotes are there already, and so does a JSON inside a command or a query
(`curl -d '{"name": "…"}'`). Behind the `?q=` of an address it gets `| urlencode`. In a field of a number (*Wait*, *Limit*, a batch, a time
limit) it replaces the number that is there: `{{ json.minutes * 60 }}`. The result under the field is the number the step gets, or says why it
gets none. The numbers of a start step are typed, as it has no items yet.
Some places of a command take no value, because the server could run it: inside `sh -c '…'`, `ssh host …` or a program of `awk` or `sed`, in
`[[ … -gt … ]]`, before a pipe into `sh`, as the first word, in a heredoc or a comment. The window then says so and leaves the field as it was.
*Insert* does not follow what your script does with a variable: `eval "$X"` runs whatever `X=…` was given, quoted or not.

**A value built by clicking.** *Build a value* in *Set fields*, and beside every row of a name and a value (the headers and the query of
HTTP Request among them), opens a window: the name, what the value is made from (a field of the input or of an earlier step, the whole item, a
variable of the project, a text of your own, the time now), then one change after another from a menu: split and take a part, replace, trim, find a
number or an address in a text, calculate, round, write a date as, an element or a field of a list, join, when it is empty use… After
each stands the value as it is by then, the result at the bottom, for any item of the last run's input. *Join another value* puts more of them
into one text, with texts of your own between them and each with its own changes: `{{ json.first }} {{ json.last }}`. The window writes an
expression, the line of filters above, and reads one back, also one written by hand; one that is more than it can show stays as it is.

*Build a condition* in *IF* and *Filter*, and beside each of their conditions, opens the same window for what is compared: how, and with what (a
text or a number, or another field). It says whether the condition is met, for any item, with the values it compared, and by how many of the
items; the rows of the step's window say it for the first one. The value of *Switch* is built there too, and each of its cases says how many
items go to it. Items a condition cannot be worked out for, such as an empty price compared with 100, are counted apart, in red: a run fails at
them, unless the step's *On error* says otherwise. Of thousands of items the first ones are counted, as many as half a second allows. Where the
data kept of the run do not say it, no number stands there: for the place of an item in a batch of a loop inside a loop, say, or for all
the items when some were too many to keep. (Where both loops ran more than once, a step in the inner one shows `index`, `items` and the
other steps of all its batches together.)

**Conditions in groups.** *Add a group* in *IF* and *Filter* makes "(the price over 100 and paid) or VIP" of one step: within a group the
conditions are joined as *Combine* says, all or any, and the groups the other way round; the word stands between them. In a workflow's file a
condition of another group than the first says its number, `"group": 2`; an older Flowyard refuses such a file.

The switches *UAT on* and *Production on* are on the workflow's page (an editor and up); whether a
Schedule or Email received runs in UAT too is its step's switch *Run in UAT too*. *Settings → Runs* (admins) sets how much of a step's data a run keeps, how long a run
may take, the caps of files, how long and how many runs are kept (30 days and the last 1000 of a workflow unless you
change it: an hourly upkeep deletes the older finished ones with their data and files), and the internal hosts HTTP Request may call.

**Files of runs.** What a form, a call or a step brings as a file stays with its run, in the folder `files` of the data, and
goes with it. A workflow may delete the files sooner and keep the run: *Files of its runs* in its *Details* says as soon as a
run ends, or so many hours or days after it. A run then says which files it had and that they are deleted. A run that waits
(for an approval, a form) keeps them, so does one that another run called and still needs, and a run in UAT for an hour, so
that you can try the next step with its data. A workflow that it runs keeps its own copy of a file, as long as that one's
*Details* say. *Settings → Files* (admins) shows how much room all of them take, the largest,
the oldest or the longest unused first, with when a step last read a file or somebody downloaded it, and deletes the chosen
ones or all nobody has worked with for so many days, after a question that counts them. It opens none of them: a file is
opened from its run, by whoever sees the run. An admin of the instance sees every one, so that somebody can look after the
workflow of a person who left; each download is in the audit log, with who it was and which run.

Every workflow belongs to one project:

- Every account has its **personal project**. A new workflow goes there unless you choose
  another project. Only you and the instance's admins see it; it takes no other
  members, and it cannot be renamed or deleted.
- A **team project** is made by anybody signed in, who becomes its first owner. Its members are people and groups, each with a role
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
- Whoever sees a project sees its workflows. The admins see every project; their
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
| `GET`, `PATCH`, `DELETE /api/v1/workflows/{id}` | one workflow; a change sets `name`, `description`, `tags` (the whole list), `time_saved_minutes` (0-1440) and `files_kept_hours` (how long the files of its runs stay once a run ended, 0-8760; `null`: as long as the run) |
| `GET /api/v1/workflows/{id}/definition`, `GET /api/v1/workflows/{id}/versions`, `GET /api/v1/workflows/{id}/versions/{number}` | what its steps do: the newest saved version (with the numbers of those in UAT and production), who saved which version when, and one of them |
| `POST /api/v1/workflows/{id}/duplicate` | a copy named "… (copy)" in the instance's language, in the same project |
| `POST /api/v1/workflows/{id}/move` | to another project you see: `project_id` |
| `GET /api/v1/tags` | the tags of the workflows you see, or of one project (`?project=`) |
| `GET`, `PUT`, `POST /api/v1/workflows/{id}/webhook-tokens/{node_id}` | the tokens of a Webhook step that requires one (an editor, in a session): read them, make those missing (the same pair for everybody asking at once), or a new one for `environment` `production` or `uat` (the old one stops at once) |
| `GET`, `POST /api/v1/workflows/{id}/runs` | its runs, the newest first (`status`, `environment`, `trigger`, `page`); start a run by hand (a runner and up): `environment` (`uat` by default; `production`: the saved production version while production is on, without the fields below), `definition` (the editor's content, for an editor and up; none, or one who may not edit: the UAT version), `start_node_id` (the trigger, when there are several), `stop_at` and `reuse_run` (Run to this step: a debug run, listed nowhere), `stop_before` (up to `stop_at` without it), `pinned` (data in place of steps, with `definition` only: `{"step": {"main": [{"json": {}}]}}`); 202 with its `id`. A Webhook start needs a call, and with `definition` a Form start too: 422 with the field `webhook_call` unless `pinned` or `reuse_run` give its data |
| `GET /api/v1/workflows/{id}/editor-run` | the person's newest run of the editor's content, debug or not, as `GET /api/v1/runs/{id}`; 204 when there is none |
| `GET /api/v1/insights` | the numbers of insights (`period` = `24h`, `7d`, `30d`, `90d`, `1y` or `custom` with `from` and `to`, `project`, `workflow`, `sort`, `order`); a key needs `insights:read` |
| `GET /api/v1/runs/{id}` | one run: its state, error, the definition it ran (not for a key without `workflows:read`) and its steps (without their data) |
| `GET /api/v1/runs/{id}/steps/{step}`, `GET /api/v1/runs/{id}/files/{file}` | what came into a step and went out of it (the items that fit 1 MB, with the counts); a file of the run, always as an attachment |
| `POST /api/v1/runs/{id}/cancel` | stop a queued run at once, a running one at its next step, or without it after 15 seconds |
| `PATCH /api/v1/workflows/{id}/switches` | `uat`, `production` (each true or false; one left out stays; whether a Schedule or Email received runs in UAT too is the step's switch `uat_too`) |
| `GET`, `POST /api/v1/credentials` | the credentials you read, never a value (`set` names which values are set, for one who may use or manage it); a key needs `credentials:read`; a new one: `project`, `name`, `type` (`header`, `bearer`, `basic`, `query`, `secret`, or a service's: `smtp`, `postgres`, `oauth2`, `jira_cloud`…; `GET /api/v1/workflows/{id}/credential-form?types=…` describes the values of each), `production` and `uat` (values by name), `production_hosts`, `uat_hosts`, `uat_uses_production`, `workflow` (none: for the whole project), `store` and `references` (a vault) |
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
| `GET`, `POST /api/v1/groups/{id}/members`, `DELETE /api/v1/groups/{id}/members/{user_id}` | the users of a group (admins, and its group admins, who get no `email`): `user_id` |
| `GET`, `POST /api/v1/me/api-keys`, `DELETE /api/v1/me/api-keys/{id}` | your own API keys; a new one: `name` and `current_password`, your account's password (the answer holds the whole key as `token`, the only time it is shown) |
| `GET`, `POST /api/v1/api-keys`, `PATCH`, `DELETE /api/v1/api-keys/{id}` | every key (admins); a new service key: `name` and `scopes`; a change: `disabled`, and `scopes` of a service key (which projects and workflows a key reads is chosen on the pages; `limited` and `selection` say how many) |
| `GET /api/v1/openapi.json` | the description of the API (OpenAPI 3), for a session and for any valid key whatever its scopes; there is no `/docs` page |

### Custom steps

**Project variables** (*Variables* on a project's page) are values the workflows of a project share: a text, a number, yes or
no, or JSON (64 KB at most), with a value of their own for UAT when you want one. Everybody in the project reads them; an
editor makes and changes them. A run reads them as `{{ vars.region }}`, in *Code* as `vars.region`, or with the step *Read
variables*, and *Write variable* writes one in the run's own environment only (the last invoice done, a counter). A
password or a token does not belong there: that is a credential.

**Custom steps** in the side panel (an instance's admin) holds the steps people make from Flowyard's building
blocks and share as files (`<id>-<version>.flowyard-step.json`):

- **New step** opens the maker, a guide of five parts beside a picture of the step's window: what the step does (its
  name, icon, id and version), what the person using it fills in (its fields), where it connects and how it signs in
  (the hosts: nothing else is reached, not even by a redirect; a kind of credential), what it does (its operations:
  HTTP requests, also page after page, files over SMB, FTP and SFTP, commands over SSH, databases, emails, scripts in the
  Code step's sandbox, the items that go out), and **Try**, which
  runs an operation once with a credential you may use and shows what each block sent and got. A draft is saved as you
  type and is seen by no workflow until **Install**.
- **Import a step** reads a file and shows where it may connect before it is installed; **Export** gives the file.
- A version once installed never changes: **Edit** makes a draft of the next one. Installing it switches no
  workflow: a workflow that uses an older version offers **Update** in its editor (then check the step and save).
  Each version lists the workflows that use it; **Delete unused older versions** keeps the newest and every one in
  use.

### Credentials

*Credentials* in the menu keeps tokens and passwords a workflow uses without showing them: a
*Header*, *Bearer token*, *Basic auth*, *Query parameter*, a *Secret* (for `{{ secret }}` of HTTP Request,
Cryptography's HMAC and a webhook's signature) or an *OAuth2* client of any provider (with a sign-in there, *Connect*,
or client credentials; Flowyard renews its token itself), and the kinds of the services below.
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
A save therefore never leaves a credential its author may not use: it asks first and takes it off the steps
(*Take off and save*), and a copy of a workflow has only those the person who copies may use. A version nobody
changed goes on to production as it is, with its author's, unless the author may not use them any more.
HTTP Request sends a credential only to its hosts, and drops it on a redirect to another host; every
value a run used shows as `••••` in what it keeps. A host that repeats what it was sent (an echo, a debug page) gives the
value to the flow that called it: list such a host for no credential people use without seeing it. API keys read the
names with `credentials:read`.

**Services** take credentials of their own kinds, whose host is one of their values: *Email
(SMTP)*, *FTP*, *SSH and SFTP* (a password or a private key; the server's key checked against its
SHA256 fingerprint), *SMB share*, *PostgreSQL* and *MySQL or MariaDB*. Their steps: *Send email* (an
email for each item, files of the item attached), *FTP* (list, download, upload, rename, delete over
FTP, FTPS or SFTP), *SSH command* (its output and errors, 1 MB of each and without the blanks and the
ends of lines around them, and its exit code; the step waits until the command ends, for as long as the run may take, and one
that takes longer may go on on the server; when it leaves something in the background, *Wait for the whole
command* shows under it: ticked, the command ends with the `wait` of a Unix shell, with `wait $!` for a single one, whose exit code the step then
gives; a `wait` of your own before the end stays, and the tick is locked where the command waits by itself or none can be added; a script that puts
itself into the background it cannot wait for), *SMB share* (the same file operations), *GraphQL* (a query and its
variables, with HTTP Request's Authentication), *PostgreSQL* and *MySQL* (a query with the item's
values as parameters, `%s` in the query, so none is ever a part of it; its *Timeout* says how long
the database may take for an answer, a minute unless changed; rows as items or the count of rows
changed). A value of an item in a command is a part of the command: put each through the
filter `shell_quote` (`rm -- {{ json.name | shell_quote }}`; without the `--` a name that begins with
`-` is an option of `rm`), and in JQL through `tojson` (`reporter = {{ json.email | tojson }}`). A
command that runs what it is given (`sh -c`, `ssh`, `awk`) runs a value within it, quoted or not. Each connects only to its credential's host, through
the same guard as HTTP Request (an internal address only when an admin allowed it), by the run's
clock, and signs in only with the credential's own values (never the server's password file,
client certificate or Kerberos ticket). Encryption is chosen from a list in each service's own
words (for the databases: when the server offers it, always unchecked, always checked, never); an
optional value is removed on Edit by a box of its own; FTP without a user signs in as anonymous.
Downloads go straight into the run's files (the admin's caps); every transfer, command and query ends with the run's
time and when it is stopped, also when the server falls silent, and an upload that was cut is taken back; rows of a query come in
parts (100 000 rows or 10 MB at most), and of its columns with one name the last keeps it, those before are `id_1`, `id_2`.

**Notify** sends one message each time it runs (more messages take more steps) through the channels
ticked: *Email* (to addresses, through an *Email (SMTP)* credential of its own: never Settings → Email, which is the
instance's own, for invitations and passwords), *Telegram* (a bot and a chat
ID), *Discord* (a webhook) and *ntfy* (a server, https://ntfy.sh by default, a topic, an optional token, a priority).
The title and the text take `{{ }}` of the first item. (*Telegram: send a message* and *Discord: send a message* send one for
each item, through one bot or webhook.) A channel that fails does not stop the others; the step fails
naming it, unless *Go on when a channel fails* is on. The items go on with what was sent where.

**AI** asks a model one question for each item: *Claude*, *OpenAI* or *Gemini* (an API key each, which
goes only to the provider), or an *AI gateway* that speaks OpenAI's chat API (*LiteLLM*, *Bifrost*, a model of your
own: its address and an optional key; an internal address only when an admin allows it). It takes the model's name,
optional instructions, a prompt with `{{ }}` of the item, a temperature and the longest answer. It answers **text**,
or **data of a shape** you define in its window (fields: a name, a type - text, number, yes or no, list of texts -
and what it means): each provider is asked for exactly that shape, and an answer of another shape fails the item
(Retry and On error apply). The item goes on with `ai`: `{"text": …}` or `{"data": {…}}`, the model and the tokens
used.

<a id="email-received"></a>**Email received** starts a workflow for each mail that arrives in a folder of an IMAP mailbox
(a credential of the kind *Mailbox (IMAP)*), looking every 1 to 1440 minutes as a schedule does: in
production while production is on, in UAT while UAT is on and the step's *Run in UAT too* is ticked. Only mail that arrives
after its first look at the mailbox runs (a look that fails, e.g. a wrong password, does not count); each
mail runs once (also with two servers), then it is marked read, left or moved to another folder (once every other step
that looks at the folder had it, UAT's too). The item has the sender and recipients, subject, date, text, HTML and the
attachments as files of the run, first those beside its text (a picture shown in it is none; within the admin's caps, 100
at most); 20 mails a look, the rest at once after it; a
mail over 25 MB is passed over. A failure (a wrong password, a refused host) runs nothing and is said in the log once. *Only when*
takes up to 10 conditions on the subject, sender, recipients or text, all or any of them: a mail that does not fit
starts no run and is left as it is; Telegram (text, sender, chat) and Discord (text, author) take the same.

**Credentials in a vault**. An admin connects Infisical (Universal Auth), HashiCorp Vault (a token or AppRole, KV
version 2), AWS Secrets Manager (an IAM access key) or Azure Key Vault (a service principal) in *Settings → Secret
stores* and tests it. A credential then chooses where its values are kept: in Flowyard (the default) or in a connected
vault. Values typed in the form are written there as the credential's own secrets; a secret field may instead
take an existing secret. A secret belongs to a project or a workflow by its **key** (`fy-pr-…` /
`fy-wf-…`, shown with Copy on the project's and the workflow's page) in its tag, comment or metadata:
a person sees and uses only secrets of the projects and workflows they may edit, never one Flowyard made for a
credential, and a run checks the key again (a key removed in the vault stops the runs within a minute). Flowyard never
writes over or deletes a secret it did not make. In Infisical each credential's own secrets are a folder of their
own under the connection's folder, `<CREDENTIAL>_<MARK>/` with a secret a field (`HOST`, `PASSWORD`, …);
the folder goes with its last secret unless something else is in it. The tokens an OAuth2 credential got stay in
Flowyard's database, encrypted, also when its values are in a vault. A Vault token is best a periodic one
(`vault token create -period=720h -policy=flowyard`): Flowyard renews it, and tells the admins when Vault takes it no
more (*Settings → Notifications*). What the vault holds is not in Flowyard's backups: a backup has only where each secret
is, so one restored after credentials were moved or deleted names secrets that are gone; and a copy of Flowyard started
from a backup changes and deletes the secrets of the first one, so connect it to other paths, or give it a token that only
reads, before anybody edits a credential in it.

Every credential has the checkbox **For the whole project**: not
ticked (the default for a new one), it belongs to one workflow, offered and used only there; a
credential made from a step's window is that workflow's.

**A new credential from the editor**. In a step's window, *New credential* opens a window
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

- **A key of your own** (My account) reads what you may see, checked at every request: all of it, or only the areas,
  projects and workflows you choose for the key.
  The admins may always have one; anybody else when a group of theirs may, or by an
  exception on their account (allow or deny). An account from LDAP or OIDC may not have keys yet.
  When the permission goes, the keys stay listed and answer 403 `{"error": "key_not_allowed"}`
  until it comes back. An account may hold at most `api.own_key_limit` active keys (5; 0 means
  no limit); keys made before the limit was lowered keep working.
- **A service key** (Settings → API, made by an admin) belongs to the instance and
  keeps working when whoever made it leaves. It reads everything (`["*"]`, also what later
  versions add) or the scopes chosen, and only team projects, never a personal one: all of them, or only the projects
  and workflows chosen.

A key limited to some projects and workflows reads those as long as they are there, and nothing once all of them are
gone. *Rights…* in the key's menu changes what it reads.

What a key may read, and the scope it needs (a key without it gets 403
`{"error": "forbidden", "missing_scope": "…"}`):

| Scope | Routes |
|---|---|
| `projects:read` | `GET /api/v1/projects`, `GET /api/v1/projects/{id}` |
| `workflows:read` | `GET /api/v1/workflows`, `GET /api/v1/workflows/{id}` and its `/definition`, `/versions`, `/versions/{number}`, `/failure-workflows`, `/callable-workflows` and `/test-webhook`, `GET /api/v1/tags` |
| `executions:read` | the runs, with the data and files that went through them: `GET /api/v1/workflows/{id}/runs`, `GET /api/v1/runs/{id}`, `GET /api/v1/runs/{id}/steps/{step}`, `GET /api/v1/runs/{id}/files/{file}` |
| `credentials:read` | `GET /api/v1/credentials`, `GET /api/v1/credentials/{id}`: names, kinds and hosts, never a value |
| `users:read` | `GET /api/v1/users`, `GET /api/v1/groups`, `GET /api/v1/groups/{id}`: ids and names only |
| `insights:read` | `GET /api/v1/insights`: the numbers of the workflows of the team projects (in its selection) |
| any | `GET /api/v1/openapi.json`, the description of the API (OpenAPI 3): every route, its parameters and answers |

The database keeps only the SHA-256 of a key and its first characters, to tell keys apart. Its
last use is written at most once a minute.

Every request made with a key that exists is written to the log of API requests once it has been
answered, a refused one too, and also when the key is revoked in the meantime: the time, the key
(its name at the time, which stays when the key is revoked), its owner, the method, the path
without the query string (a key in the path is hidden), the status, the client's address and how
long the answer took. The admins read it under *Settings* → *Log* → *API log*, by user,
key and address, 25 requests a page, and download it as text. It rotates as *Log → Rotation* says: after 15 days
unless you choose otherwise, with one older log kept.

## Development

From a clone, with Python 3.12 or newer and Node.js 24; the data goes into `~/.flowyard` unless `FLOWYARD_DATA_DIR` says otherwise:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
bash frontend/install.sh                       # the workflow editor's packages, from frontend/vendor/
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

### Tests

```sh
.venv/bin/pip install -r requirements-dev.txt
./run_tests.sh        # the whole suite on SQLite, its database tests on a temporary PostgreSQL database, then vitest
./run_tests.sh --full # the whole suite on both databases (before a release)
```

The PostgreSQL run makes and drops databases and roles named `flowyard_test_…` on the server of `FLOWYARD_TEST_PG_HOST`
(`localhost`) as `FLOWYARD_TEST_PG_USER` (`postgres`, who must be allowed to create databases and roles); its
password comes from `PGPASSFILE` or `~/.pgpass`. An untracked file `.test.env` beside `run_tests.sh` may set the
three for your machine, one `NAME=value` a line.

- License: [AGPL-3.0-or-later](LICENSE)
- Contributing: [CONTRIBUTING.md](CONTRIBUTING.md)
- Security: [SECURITY.md](SECURITY.md)
