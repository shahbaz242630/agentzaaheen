# Run Agent Zaaheen on your own computer or server

This folder holds everything to run Agent Zaaheen yourself: on a home computer, an office PC or a
small rented server (a VPS). It runs in Docker, as two parts:

- **db**: the database (PostgreSQL). Only Agent Zaaheen can reach it.
- **app**: Agent Zaaheen and its page. The page opens only on the computer it runs on.

Your data, your keys and your passwords stay on your machine. Nobody else, including the makers of
Agent Zaaheen, can see them.

## What you need

- **Docker**:
  - Windows or macOS: [Docker Desktop](https://docs.docker.com/get-docker/). Start it once and wait
    until it says it is running.
  - Linux: [Docker Engine](https://docs.docker.com/engine/install/) with the Compose plugin.
- About 2 GB of free memory and 5 GB of free disk.
- A copy of this repository (download it, or `git clone` it, which makes updates easier).

## Install

Open a terminal in this `deploy` folder, then:

| Linux or macOS | Windows (PowerShell) |
| --- | --- |
| `./install.sh` | `.\install.ps1` |

If Windows refuses to run the script, use:
`powershell -ExecutionPolicy Bypass -File .\install.ps1`

The first time, Docker builds Agent Zaaheen, which takes 5 to 15 minutes. The script:

1. checks that Docker is installed and running,
2. writes a settings file called `.env` (the port and a few switches) and a random database password
   in `secrets/db_password` (only once; running the script again keeps both, and moves the password
   out of `.env` if an older install kept it there),
3. starts Agent Zaaheen and waits until it answers,
4. tells you the address to open: **http://localhost:8765**.

To use another port, set it the first time only: `AGENTZAAHEEN_PORT=9000 ./install.sh`
(Windows: `$env:AGENTZAAHEEN_PORT = '9000'; .\install.ps1`).

Running the install script again is safe: it starts Agent Zaaheen if it was stopped and changes
nothing else.

## First run: your passkey

Open **http://localhost:8765** in a browser **on the same computer**. The page asks you to set up a
passkey (Windows Hello, Touch ID, your phone or a security key). This first passkey makes you the
owner. It can be set up only from this computer, and only while no passkey exists yet.

**On a server you reach over the internet**, the page is not open to the internet (on purpose).
Reach it through SSH from your own computer:

```
ssh -L 8765:127.0.0.1:8765 you@your-server
```

Keep that window open and open **http://localhost:8765** on your own computer. The server sees the
connection as its own, so the first passkey works.

Then follow the page: your company's settings, then **Customize, Connectors** to connect the
services you use. Keys you paste there are locked in the vault on your machine.

**Lost every passkey?** Edit `.env`, set `AGENTZAAHEEN_RECOVER_OWNER=1`, run the install script
again, and read the one-time code with `docker compose logs app`. Type it on the page to set up a
new passkey. Then set it back to `0` and run the install script again.

## Update

| Linux or macOS | Windows |
| --- | --- |
| `./update.sh` | `.\update.ps1` |

**Make a backup first.** The update gets the newest code (`git pull`), builds it, starts it and
checks it answers. Database updates run by themselves when the new version starts. If the new
version does not start, the script goes back to the version that ran before and tells you.

- Downloaded a new release instead of using git? Unpack it over this folder (keep your `.env` and `secrets` folder) and
  run `./update.sh --no-pull` (Windows: `.\update.ps1 -NoPull`).
- To see what it would do without changing anything: `--dry-run` (Windows: `-DryRun`).

Going back restores the program, not a database the new version already changed. If the version
before cannot read it, restore your backup.

## Backup

| Linux or macOS | Windows |
| --- | --- |
| `./backup.sh /path/to/folder` | `.\backup.ps1 D:\Backups` |

This makes **one file**, such as `agentzaaheen-backup-2026-01-01-120000.age`, in the folder you
give. It holds the whole database and the app data, including the **vault master key** that unlocks
the keys you connected. The file is encrypted with [age](https://age-encryption.org) using a
passphrase **you type** when asked (twice).

- **The passphrase is never saved anywhere.** Keep it in a password manager. Without it, nobody can
  open the backup, not even us. If you press Enter without typing one, age makes a strong one and
  shows it once: write it down.
- Keep backups **off this computer**: a USB disk, another computer, or cloud storage. The file is
  encrypted, so cloud storage is fine.
- Back up before every update, and regularly (for example weekly).

## Restore

On the same computer, or a new one:

1. On a new computer, install first (see **Install**). It starts an empty Agent Zaaheen.
2. Run the restore with your backup file:

| Linux or macOS | Windows |
| --- | --- |
| `./restore.sh /path/to/agentzaaheen-backup-....age` | `.\restore.ps1 D:\Backups\agentzaaheen-backup-....age` |

It asks you to type `RESTORE` (because it **replaces everything** in this install), then the backup's
passphrase. It puts back the database and the vault master key, and starts Agent Zaaheen again. Sign
in with a passkey you had when the backup was made.

A wrong passphrase or a changed file is refused, and nothing is replaced.

You can also open a backup without Agent Zaaheen, with age itself:
`age -d agentzaaheen-backup-....age | tar x` gives `db.dump` (a PostgreSQL custom-format dump) and
`data/` (the vault master key and logs).

## Everyday commands

Run these in this folder:

| What | Command |
| --- | --- |
| Is it running? | `docker compose ps` |
| What is it doing? | `docker compose logs --tail 50 app` |
| Stop it | `docker compose stop` |
| Start it again | `./install.sh` or `.\install.ps1` |

It starts again by itself when the computer or Docker restarts.

## Uninstall

1. Make a backup if you may want your data again.
2. In this folder: `docker compose down --volumes --rmi all`
   This removes Agent Zaaheen, **its database and its vault master key**. Without a backup, they are
   gone for good. Then remove the version kept for going back:
   `docker image rm agentzaaheen-app:previous` (an error saying there is none is fine).
3. Delete the `.env` file, the `secrets` folder and this folder.

To remove the program but keep the data (to install again later): `docker compose down`.

## How it is kept safe

- The page is published on **127.0.0.1 only**: other computers on your network or the internet
  cannot open it. Change this only through `AGENTZAAHEEN_BIND` in `.env`, never by editing
  `compose.yaml`; anything other than `127.0.0.1` means the first passkey needs the one-time code.
- The database is never published outside Docker.
- Both parts run as users that are not administrators, with read-only system files and no extra
  powers. The images are pinned to exact versions.
- The database password is in `secrets/db_password`. Docker hands it to the two parts as a file
  (a Compose secret), never as a setting other programs can list. The `secrets` folder is yours
  only; neither it nor `.env` is ever part of the repository or a backup. Do not change the
  password file: the database keeps the password it was made with.
- The vault master key is made the first time Agent Zaaheen starts, inside its own Docker volume,
  and is saved only in your encrypted backups.
