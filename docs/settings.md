# Help Me. settings

No setting is required to get started. The ones on this page are `HELPME_…` variables, written in a `.env` file next to
`compose.yml`. To create it, the first time:

```sh
cp .env.example .env
```

After each change:

```sh
docker compose up -d
```

A line left empty changes nothing. Never put a real key in `.env.example`, or in Git.

## Address and accounts

| Variable | Purpose |
|---|---|
| `HELPME_PUBLIC_URL` | Server address, in `https://`. By default, the one where the first account was created |
| `HELPME_COOKIE_SECURE` | `true` if the address is in `https://`. Set automatically on first start |
| `HELPME_ADMIN_EMAILS` | Accounts that can see the Administration page, separated by commas. By default, the first account |
| `HELPME_SESSION_DAYS` | How long you stay signed in to the dashboard (30 days) |

There is no open sign-up. The first account is created on first start, the next ones by invitation: open a computer, then
**Helpers › Create an invitation link**. Invited people must confirm their email address, so you need to set up email
sending. Otherwise, create their account yourself:

```sh
docker compose exec app python -m app.cli create-user --email someone@example.com --name Camille
```

**Proxy.** The server trusts the visitor address given by a proxy on the same machine or on a private network. If yours is
somewhere else, change `FORWARDED_ALLOW_IPS` in `compose.yml`. Never set it to `*`: anyone could then pretend to come from
any address and get around the limit on sign-in attempts.

## Email

For invitations, forgotten passwords and notifications. Any sending service will do.

```sh
HELPME_SMTP_HOST=smtp.example.com
HELPME_SMTP_PORT=587
HELPME_SMTP_USER=
HELPME_SMTP_PASSWORD=
HELPME_SMTP_FROM=Help Me <help@example.com>
```

## Helping from a phone on 4G

Picture and sound go straight from one device to the other. Some networks prevent this: a phone on 4G or 5G, a 4G router, a
company, a hotel. You then need a relay, which only sees encrypted data.

**The simplest: Cloudflare.** In its dashboard, under *Realtime › TURN Server*, create a key, then:

```sh
HELPME_TURN_CLOUDFLARE_KEY_ID=
HELPME_TURN_CLOUDFLARE_TOKEN=
```

As of December 2026, 1,000 GB per month are free; one hour of relayed help uses about 3 GB at most.

**Or your own relay, with coturn.** Open ports 3478 (UDP and TCP), 5349 (TCP) and a UDP range, for example 49152 to 65535.
In `/etc/turnserver.conf`:

```
use-auth-secret
static-auth-secret=<a long random secret>
realm=turn.example.com
cert=/path/fullchain.pem
pkey=/path/privkey.pem
no-cli
no-multicast-peers
denied-peer-ip=10.0.0.0-10.255.255.255
denied-peer-ip=172.16.0.0-172.31.255.255
denied-peer-ip=192.168.0.0-192.168.255.255
```

Then in `.env`:

```sh
HELPME_TURN_URLS=turn:turn.example.com:3478?transport=udp,turns:turn.example.com:5349?transport=tcp
HELPME_TURN_SECRET=<the same secret>
HELPME_TURN_OPERATOR=<who hosts the relay>
```

The relay has no limit by default. You can set some in the Administration page: length of a session, time per helper and per
month, and the volume that triggers an alert.

To try it: take control from a phone, with Wi-Fi turned off.

## AI pre-diagnosis

Each help request can be analyzed: summary, likely cause, steps to follow, signs of a scam. It is off by default and is
turned on in the **Administration** page. There are two engines:

- **Claude**, by Anthropic: put `ANTHROPIC_API_KEY` in `.env`. The screenshot is sent to Anthropic. By default, there are at
  most 30 analyses per computer and per month, and $5 per day.
- **A local model** with [Ollama](https://ollama.com), able to read images (for example `ollama pull qwen2.5vl:7b`). Nothing
  leaves your infrastructure. Without a graphics card, an analysis takes several minutes.

## PostgreSQL

By default, the data is in an SQLite file, which is more than enough for a family. For PostgreSQL:

| Variable | Default |
|---|---|
| `HELPME_DB_HOST` | empty: SQLite |
| `HELPME_DB_PORT` | `5432` |
| `HELPME_DB_NAME`, `HELPME_DB_USER` | `helpme` |
| `HELPME_DB_PASSWORD` | empty |
| `HELPME_DB_SSLMODE` | `prefer` in `compose.yml`; use `require` or `verify-full` if the database is on another machine |
| `HELPME_DATABASE_URL` | Full `postgresql://…` address; it replaces the others |

To check the connection, then copy the SQLite data into an empty database, right after filling in `.env`:

```sh
docker compose run --rm app python -m app.cli db-check
docker compose stop app
docker compose run --rm app python -m app.cli copy-to-postgres
docker compose up -d
```

Only run one instance of the server, even with PostgreSQL: it keeps the list of connected computers in memory.

## Backups

- **The data**: everything is in the `data` volume (database, screenshots, voice messages, notification keys). With
  PostgreSQL, also back up the database with `pg_dump`.

  ```sh
  docker compose stop app
  docker compose cp app:/data ./helpme-backup
  docker compose start app
  ```

- **The update key**, on the PC that builds the program: `%USERPROFILE%\.helpme\updater.key` and `updater.key.pub`.

## How long data is kept

In days; `0`: never deleted.

| Variable | Default | Data |
|---|---|---|
| `HELPME_RETENTION_SNAPSHOTS_DAYS` | 30 | Help requests and screenshots |
| `HELPME_RETENTION_MESSAGES_DAYS` | 365 | Messages |
| `HELPME_RETENTION_ALERTS_DAYS` | 180 | Alerts |
| `HELPME_RETENTION_LOGS_DAYS` | 365 | Remote control sessions and repairs |
| `HELPME_RETENTION_REVOKED_DAYS` | 30 | Removed computer |

## Legal information

If other people use your server, fill in these fields: they appear in the legal pages. These pages are templates written in
French, based on French law. They are not legal advice.

`HELPME_LEGAL_OPERATOR` (your name), `HELPME_LEGAL_ADDRESS`, `HELPME_LEGAL_EMAIL`, `HELPME_LEGAL_PUBLISHER` (publication
director), `HELPME_LEGAL_HOST` (hosting provider).

## Changing the server address

Computers that are already set up follow the new address by themselves, if it is in `https` and leads to the same server.

1. Point the new address to the same server.
2. Change `HELPME_PUBLIC_URL`, then run `docker compose up -d`.
3. Keep the old address working until every computer has reconnected.
4. Build the Windows program again with the new address.

## Administrator module

While you are helping, the **Administrator windows** button lets you act in the “Do you want to allow this app…” windows. The
person accepts it only once. There is nothing to set on the server.
