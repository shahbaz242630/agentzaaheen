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
- A copy of this repository (download it, or `git clone` it, which makes updates easier). With a
  ready-made image (see **Ready-made images**), this `deploy` folder is enough.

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
checks it answers. (With a ready-made image it downloads and checks the image instead: see
**Ready-made images**.) Database updates run by themselves when the new version starts. If the new
version does not start, the script goes back to the version that ran before and tells you.

- Downloaded a new release instead of using git? Unpack it over this folder (keep your `.env` and `secrets` folder) and
  run `./update.sh --no-pull` (Windows: `.\update.ps1 -NoPull`).
- To see what it would do without changing anything: `--dry-run` (Windows: `-DryRun`).

Going back restores the program, not a database the new version already changed. If the version
before cannot read it, restore your backup.

## Ready-made images (signed)

Instead of building Agent Zaaheen on your computer, you can run the ready-made image that the
project's release workflow builds, signs and publishes on GitHub's container registry. It starts in
a minute or two instead of 5 to 15, and you do not need the rest of the repository: this `deploy`
folder is enough.

Set it in `.env` (or the first time: `AGENTZAAHEEN_IMAGE=... ./install.sh`):

```
AGENTZAAHEEN_IMAGE=ghcr.io/OWNER/agentzaaheen:1.2.3
```

Use the address and version from the release you want (`OWNER` is the GitHub account that
publishes it). The choices:

| `AGENTZAAHEEN_IMAGE` | What install and update do |
| --- | --- |
| empty (the default) | build from the code in this folder, as above |
| `...:1.2.3` | that exact release; to update, change the number and run the update |
| `...:latest` | the newest release every time you run the update |
| `...@sha256:...` | exactly that image and nothing else |

Every time it gets an image, the script:

1. downloads it and **pins it by its digest** (a fingerprint of its exact contents), so it cannot
   change underneath you;
2. if [cosign](https://docs.sigstore.dev/cosign/system_config/installation/) is installed, **checks
   its signature**: it must have been signed by the project's own release workflow
   (`.github/workflows/images.yml`, on a release tag) and not changed since. If the check fails, the
   image is not used and what runs now stays as it is. If cosign is not installed, it says that the
   signature was not checked;
3. keeps the version that ran before, to go back to if the new one does not start.

Install cosign 3 or newer to have every image checked. To refuse any image that cannot be checked,
set `AGENTZAAHEEN_REQUIRE_SIGNATURE=1` in `.env`. An image that is not on
`ghcr.io/OWNER/NAME` (for example a copy in your own registry) needs `AGENTZAAHEEN_IMAGE_SIGNER` in
`.env`: the pattern of the signer cosign must see, for example
`^https://github\.com/OWNER/NAME/\.github/workflows/images\.yml@refs/tags/v[0-9]`.

Each image also carries its **software bill of materials** (an SPDX list of everything inside it),
signed the same way. To read it:

```
cosign verify-attestation --type spdxjson \
  --certificate-identity-regexp '^https://github\.com/OWNER/agentzaaheen/\.github/workflows/images\.yml@refs/tags/v' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  ghcr.io/OWNER/agentzaaheen:1.2.3
```

## A private model on this computer (optional)

Agent Zaaheen can use a model that runs on the same computer, so nothing you ask leaves it. The
bundle has an optional part for that, **off unless you turn it on**: `model`, which runs
[llama.cpp](https://github.com/ggml-org/llama.cpp)'s server. It is reached only by Agent Zaaheen,
at `http://model:8080`, and is never opened to your network.

It needs a computer with **at least 8 GB of memory free** for the model (more for bigger models), on
top of what Agent Zaaheen needs. It is much slower on a processor than on a graphics card.

1. Make a folder called `models` in this `deploy` folder and put a model file in GGUF format in it
   (for example one you downloaded from Hugging Face). Nothing is downloaded for you: you choose the
   model, so check its licence allows your use.
2. Add these lines to `.env` (use your file's name):

   ```
   COMPOSE_PROFILES=local-model
   AGENTZAAHEEN_MODEL_FILE=your-model-file.gguf
   ```

   Optional: `AGENTZAAHEEN_MODEL_CONTEXT=16384` (how much text the model reads at once; Agent
   Zaaheen needs at least 8192) and `AGENTZAAHEEN_MODEL_MEMORY=8g` (the most memory it may use).
3. Run the install script again. Check it started: `docker compose ps` shows `model` as healthy.
4. In the page, open **Customize, Models**, add a model host with the address `http://model:8080`
   and press **Test**.

(If `.env` already has a `COMPOSE_PROFILES` line, add to it with a comma: `COMPOSE_PROFILES=tunnel,local-model`.)

To turn it off again, take `local-model` out of the `COMPOSE_PROFILES` line in `.env` and run
`docker compose --profile local-model stop model`.

## Model on this machine, core in the bundle (Linux, advanced)

For a server that **already runs** its model servers (llama.cpp's `llama-server`) and SearXNG
outside Docker, and wants Agent Zaaheen itself in the bundle **without a second copy of the model**
(a large model holds most of the memory). Most people want the `local-model` part above instead.

Inside the bundle, `127.0.0.1` is the app's own container, not this computer. The app reaches this
computer at **`host.docker.internal`** instead. A model key may go there over plain `http`, but only
when that name is the app container's **own gateway**: the very computer it runs on (ADR-SEC-018
§6). Agent Zaaheen checks this itself, every time: the name must be exactly `host.docker.internal`,
the app must be in a container, the container must have exactly one default route, and every
address the name looks up to must be that route's gateway. The model's requests are then sent to
that gateway's number itself. Cloudflare Access's token never goes over plain `http`.

Docker's own `host-gateway` is the default bridge (`docker0`, usually `172.17.0.1`), but the bundle's
app sits on the bundle's network, whose gateway is another address. So you tell the bundle which one,
and your model servers listen there. One address for everything: simplest, and the only one that
passes the check.

**Not on Windows or macOS yet:** Docker Desktop's `host.docker.internal` is the desktop computer,
not the container's gateway inside Desktop's virtual machine, so this setup is refused there
(ADR-047 slice 7 decides).

**1. Find the bundle network's gateway and bridge** (the bundle must have started once):

```
GW=$(docker network inspect agentzaaheen_default --format '{{(index .IPAM.Config 0).Gateway}}')
BR=br-$(docker network inspect agentzaaheen_default --format '{{.Id}}' | cut -c1-12)
echo "$GW $BR"          # for example: 172.18.0.1 br-0123456789ab
```

It stays the same while the bundle's network exists (updates and restarts keep it). Only removing
the network (`docker compose down`, uninstall) can change it: then do steps 1 to 4 again.

**2. Tell the bundle.** Add to `.env`, then run `docker compose up -d app`:

```
AGENTZAAHEEN_HOST_GATEWAY=172.18.0.1        # your $GW
```

**3. Make the model servers listen on that address, never on `0.0.0.0`.** `llama-server` listens on
exactly one address (`--host`), so it moves from `127.0.0.1` to `$GW`: in each llama-server's
service, change `--host 127.0.0.1` to `--host 172.18.0.1` (your `$GW`), keep `--port` and
`--api-key-file` as they are. In systemd, add `After=docker.service` and `Restart=on-failure` to the
unit: the bridge address exists only once Docker has started. Then anything else on this computer
that used `127.0.0.1:<port>` must use `$GW:<port>`; on our kind of server that is **the host's own
`cloudflared`**: change its ingress for the model (`service: http://127.0.0.1:8766`, and `:8767`)
to `http://172.18.0.1:8766` (and `:8767`) and restart it. It still reaches the address: it is on
this computer. (A second listener on `127.0.0.1` would need an extra relay program; one address is
simpler and nothing else needs loopback.)

**Give the chat model two slots** (recommended): add `--parallel 2 --kv-unified --no-cache-idle-slots
--slot-prompt-similarity 0.01` to the chat model's `llama-server`. The chat then keeps what the model
already read while email triage and agents use the other slot, so a chat's first answer comes in
seconds instead of the model reading the whole prompt again (the bundle's own `model` service does
the same).

**SearXNG** in its own Docker project (for example `compose-searxng-1`, published on
`127.0.0.1:8768`): Docker can publish one port on two addresses, so keep loopback and **add** the
gateway in that project's compose file, then `docker compose up -d` there:

```
    ports:
      - "127.0.0.1:8768:8080"
      - "172.18.0.1:8768:8080"      # your $GW
```

**4. The firewall keeps the ports off every other interface.** A computer may accept a packet for
any of its addresses on any interface, so with `ufw` (default: deny incoming) allow these ports only
**from the bridge**, to the gateway:

```
sudo ufw allow in on "$BR" to "$GW" port 8766:8768 proto tcp comment 'Agent Zaaheen bundle to host models'
sudo ufw status numbered                    # no rule may open 8766-8768 on the public interface
```

Check from the app's container (no key needed for this one):
`docker compose exec -T app python -c "import urllib.request as u; print(u.urlopen('http://host.docker.internal:8766/health').status)"`
prints `200`. A refused or timed-out connection means the listener or the firewall rule is not
right yet.

**5. Re-point the hosts.** If the hosts were written by the first start (from `model-hosts.yaml`
or the start flags) and nobody changed them in the page, put the new addresses in
`config/model-hosts.yaml` (`chat: http://host.docker.internal:8766`, `embed: ...:8767`,
`search: ...:8768`, `key: true` as before) and restart: each such host follows its new address with
the same trust and key, its jobs with it, one audit entry each (`model_host.repointed`), and is
tested again. A move that would change a host's trust or key is refused and logged
(`model_host_repoint_refused`); a host you added or changed in the page never moves by itself.
Otherwise, in the page, Customize, Models, one host at a time:

1. **Add** a host: address `http://host.docker.internal:8766` (chat; `:8767` for meaning; `:8768`
   kind SearXNG for search), trust **private**, the same upstream model name, and the model key
   (SearXNG takes none). Press **Test**: it must pass. "A key goes over plain http only to this
   machine or a compose service" means step 1 or 2 is not right (`AGENTZAAHEEN_HOST_GATEWAY` must
   be exactly the bundle's gateway).
2. **Move the jobs** (chat levels, meaning, search) from the old `127.0.0.1` host to the new one.
3. **Remove** the old `127.0.0.1` host: from inside the bundle it never answered.

## Cloudflare Tunnel (optional)

A [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/)
lets people open the page at your own `https://` address (for example `https://app.example.com`)
with **nothing opened** on your router or firewall: the bundle's `tunnel` part (Cloudflare's own
`cloudflared`, pinned to an exact version) only dials **out** to Cloudflare. Because the address
points at the tunnel, not at a computer, moving to another computer needs no DNS change: the tunnel
goes wherever the live copy is. It is **off unless you turn it on**.

**Once, in Cloudflare** (a free account works; a person does this, the scripts never change your
Cloudflare account):

1. Zero Trust, **Networks, Tunnels, Create a tunnel**, type **Cloudflared**, give it a name. This is a
   *remotely-managed* tunnel: its addresses are set in Cloudflare, not in a file here.
2. On the install page Cloudflare shows a command with `--token eyJ...`. Copy the long text after
   `--token`: that is the **tunnel token**. Treat it like a password.
3. **Public hostnames, Add**: your address (for example `app.example.com`), service type **HTTP**,
   URL **`app:8765`** (that is `http://app:8765`: the bundle's own name for the page; use your
   `AGENTZAAHEEN_PORT` if you changed it). Not `localhost`: inside the bundle, `localhost` is the
   tunnel itself.
4. Strongly recommended: put the address behind **Cloudflare Access** (Zero Trust, Access,
   Applications) so only your people reach the sign-in page.

**On this computer**, give the token to the install script on its standard input (it is never on a
command line, in `.env` or in a log):

```
./install.sh --tunnel-token-stdin                         # it asks; paste, press Enter (not shown)
.\install.ps1 -TunnelTokenStdin                           # Windows
```

This saves the token **sealed with the vault master key** in the app data (`config/tunnel.sealed`),
so every backup carries it, adds `tunnel` to `COMPOSE_PROFILES` in `.env`, and starts the tunnel.
Then, on this computer's `http://localhost:8765`, save your address in **Customize, Settings, Site
address** (until then the page answers only at localhost). A passkey belongs to one address, so set
up a passkey at the new address too. Check: `docker compose logs --tail 20 tunnel` says
`Registered tunnel connection`.

Other commands: `./install.sh --tunnel` turns the tunnel on with the token already saved (one a
restore brought); `./install.sh --no-tunnel` turns it off (the token stays saved); to remove the
token: `docker compose exec -T app python -m tools.bundle_tunnel forget`; to see where it stands:
`docker compose exec -T app python -m tools.bundle_tunnel status`.

**Only a live copy runs the tunnel.** Two copies running one tunnel would split your visitors
between two computers. So the token is handed to `cloudflared` only by a **live** copy, through a
small folder kept in memory (never on disk, never in a backup). A copy in **standby** (after a
restore, or with `AGENTZAAHEEN_STANDBY=1`) hands it nothing: `docker compose ps` shows `tunnel` as
*restarting*, which is expected: it stops at once without a token and Docker tries again, waiting up
to a minute. When the owner presses **Go live**, the copy hands the token over and the tunnel
connects by itself within about a minute: no command to run.

### Moving the tunnel to another computer

`cloudflared` reads the token only when it starts, so the **old computer lets go first**:

1. On the **old** computer: make the last backup, then switch it off: `docker compose down`
   (or, to keep it as a spare in standby: put `AGENTZAAHEEN_STANDBY=1` in `.env`, run
   `docker compose up -d app`, then `docker compose restart tunnel`: it now waits, held).
2. On the **new** computer: `./install.sh --tunnel`, then `./restore.sh` with that backup. The token
   comes with the backup; the restored copy is in standby, so its tunnel waits.
3. On the new copy's page, press **Go live**. Within about a minute the tunnel connects from here.
   Your address, DNS and Cloudflare Access stay exactly as they were.

To go back, do the same the other way round. (Never run both copies live: if both connect, Cloudflare
sends each visitor to either one.)

## Server lists (optional)

Agent Zaaheen can also watch your sites and keys from a few small list files: the same files a
hand-made Agent Zaaheen server reads. They live in a `config` folder **inside the app data**
(`/data/config`), so every backup carries them and a restore puts them back. Every file is optional;
a part whose file is not there is simply off.

| File in `config` | What it turns on |
| --- | --- |
| `uptime.yaml` | uptime checks of your sites |
| `supabase.yaml` | the Supabase projects to read |
| `keys.yaml` | key expiry dates to warn about |
| `healthchecks.yaml` | the Healthchecks checks to show |
| `domains.yaml` | domain expiry dates |
| `fixes.yaml` | the fix guides shown with an alert |
| `knowledge.yaml` | each project's product documents |
| `briefs/` (a folder) | the project briefs |
| `company-knowledge.yaml` | your own documents for the Board's chat, read from `/data/docs-root` |
| `model-hosts.yaml` | the first model hosts; later, a new address for a host it wrote that nobody changed in **Customize, Models** |
| `otel.txt` | traces: its `endpoint=` and `user=` lines, sent with the Grafana token saved on the page (see Service keys below) |
| `slo.yaml` | uptime targets, read with the checker's D1 key and id saved on the page (see Alerts below); a `checker-db.txt` here wins over the saved id |

Copy your files in and restart. Run this in the `deploy` folder; `my-config` is your own folder with
the files. The files go in as Agent Zaaheen's own user, so a later restore can replace them.

| Linux or macOS | Windows |
| --- | --- |
| `tar -C my-config -cf - . \| docker compose exec -T app tar -C /data/config -xf -` | `cmd /c "tar -C my-config -cf - . \| docker compose exec -T app tar -C /data/config -xf -"` |

Then `docker compose restart app`.

At every start one line in `docker compose logs app` says which files were found and which were
not. A file that is there but cannot be used (for example a broken `model-hosts.yaml`) stops the
start and the log says what to fix.

**Alerts to the phone.** Alerts and the morning briefing go to the phone only when you turn it on:
set `AGENTZAAHEEN_SEND=1` in `.env` and run the install script again (it is `0`, off, by default).
Then save where they go on the page: **Customize, Settings, Alerts** (the owner, with their passkey):
the ntfy topic (phone alerts and the briefing), the Healthchecks ping address (told after each
briefing) and, for `slo.yaml`, the checker's D1 read key with its `ACCOUNT_ID/DATABASE_ID`. Each is
locked in the vault, so every backup carries it; **Test** tries the saved value. Agent Zaaheen reads
them when it starts, so run `docker compose restart app` after a change. One left unsaved is left
off, and the log says so. A copy in standby sends nothing, not even a test.

**Service keys.** The keys Agent Zaaheen uses at outside services are saved on the page too:
**Customize, Settings, Service keys** (the owner, with their passkey): the Exa and Tavily web search
keys (an agent's web search tries Exa, then Tavily), the Healthchecks **read-only** API key
(Monitoring reads your checks with it) and the Grafana **send-only** token (traces, with `otel.txt`
above). Each is locked in the vault, so every backup carries it. Only the Healthchecks key has a
**Test** (one read-only list of your checks); a search costs money and a test trace would land in
your trace store, so the others have none. Agent Zaaheen reads them when it starts, so run
`docker compose restart app` after a change. One left unsaved only turns its part off, and the log
says so.

## Backup

| Linux or macOS | Windows |
| --- | --- |
| `./backup.sh /path/to/folder` | `.\backup.ps1 D:\Backups` |

This makes **one file**, such as `agentzaaheen-backup-2026-01-01-120000.age`, in the folder you
give. It holds the whole database and the app data, including the **vault master key** that unlocks
the keys you connected and your **server lists** (`/data/config`). It also records which version of
Agent Zaaheen made it, and its database version. The file is encrypted with [age](https://age-encryption.org) using a
passphrase **you type** when asked (twice).

- **The passphrase is never saved anywhere.** Keep it in a password manager. Without it, nobody can
  open the backup, not even us. If you press Enter without typing one, age makes a strong one and
  shows it once: write it down.
- Keep backups **off this computer**: a USB disk, another computer, or cloud storage. The file is
  encrypted, so cloud storage is fine.
- Back up before every update, and regularly (for example weekly), or let it run every night by
  itself (next section).
- Every backup writes what it did, in plain words, to `agentzaaheen-backup.log` in the same folder.

## Nightly backups (without a person)

A backup that needs someone to type a passphrase cannot run at night. So Agent Zaaheen can also lock
backups to a **public key**: this computer can then make backups by itself, but **cannot open
them**. Only the matching **private key**, which you keep somewhere else (your password manager, a
USB stick in a drawer), opens them. If this computer is stolen, its backups stay closed.

**1. Make the key pair, on your own computer (not the server).** Install
[age](https://age-encryption.org) there, then:

```
age-keygen -o agentzaaheen-backup-key.txt
```

It prints the **public key** (`age1...`). The file holds the **private key**
(`AGE-SECRET-KEY-1...`): put the whole file in your password manager. Without it, nobody can open
these backups, not even us. Never copy the private key to the server: the backup refuses to run if it
finds one there.

**2. Give Agent Zaaheen the public key** (run in this `deploy` folder; paste your `age1...` key):

```
echo age1yourpublickey | docker compose exec -T app sh -c 'mkdir -p /data/config && cat > /data/config/backup-recipient.txt'
```

From now on every backup (by hand too) is locked to that key and asks for no passphrase. To go back
to passphrases, remove the file: `docker compose exec app rm /data/config/backup-recipient.txt`.

**3. Run it every night.** `--prune` (Windows: `-Prune`) also keeps the folder tidy: it keeps the
newest backup of each of the last **7 days**, **4 weeks** and **6 months** that have one, and removes
the rest. Only files named like `agentzaaheen-backup-....age` are ever removed. Templates are in the
`schedule` folder; change the paths marked `CHANGE` first.

| Computer | How |
| --- | --- |
| Linux (systemd) | `schedule/agentzaaheen-backup.service` + `.timer`; the steps are at the top of the `.service` file |
| macOS (launchd) | `schedule/com.agentzaaheen.backup.plist`; the steps are at its top |
| Windows (Task Scheduler) | one line in PowerShell, below |

```
schtasks /Create /TN "Agent Zaaheen backup" /SC DAILY /ST 03:30 /TR "powershell -NoProfile -ExecutionPolicy Bypass -File C:\path\to\deploy\backup.ps1 D:\Backups -Prune"
```

(Docker Desktop must be running at that time. Change both paths.)

**4. A copy off this computer (strongly advised).** A backup kept only on the computer it protects is
lost with it. Agent Zaaheen can copy each backup to a bucket in any S3-compatible storage **in your
own account**: Cloudflare R2, Amazon S3, Backblaze B2, Wasabi, MinIO. The files are encrypted before
they leave, so the storage company cannot read them.

1. In your storage account, make a bucket, and an access key that may only read, write and delete
   in that bucket.
2. Write `offsite.yaml` with your own values and copy it in:

   ```
   endpoint: https://YOUR-ACCOUNT-ID.r2.cloudflarestorage.com   # the storage's address, nothing after it
   bucket: your-bucket-name
   region: auto                 # R2: auto. Amazon S3: the bucket's region, such as eu-central-1
   prefix: agentzaaheen/        # the folder inside the bucket
   access_key_id: YOUR-ACCESS-KEY-ID
   prune: true                  # keep 7 daily / 4 weekly / 6 monthly in the bucket too
   ```

   | Linux or macOS | Windows |
   | --- | --- |
   | `docker compose exec -T app sh -c 'mkdir -p /data/config && cat > /data/config/offsite.yaml' < offsite.yaml` | `Get-Content offsite.yaml \| docker compose exec -T app sh -c 'mkdir -p /data/config && cat > /data/config/offsite.yaml'` |
3. Give it the **secret** access key. It is locked with the vault master key straight away, so it is
   never kept in plain text, not even inside a backup, and never shown in a log. Run this and paste
   the secret, then press Enter:

   `docker compose exec -T app python -m tools.bundle_offsite set-secret`
4. Check it: `docker compose exec -T app python -m tools.bundle_offsite check` says how many backups
   are in the bucket, or what is wrong.

From then on every backup is copied there right after it is made. If the copy fails, the backup on
this computer is kept, the log says why, and the script ends with an error (so the timer shows it);
the next backup tries again. One copy may be up to 5 GB.

**5. Be told when a backup fails (strongly advised).** A backup that runs at night is only read about
in `agentzaaheen-backup.log`. With a free [Healthchecks](https://healthchecks.io) check (or one on a
Healthchecks you run yourself), you are told instead:

1. In Healthchecks, add a check whose name starts with the short name (slug) of the project it
   belongs to, for example `myproject-backup`, with the backup's schedule (daily at 03:30, in your
   time zone) and a grace time of 1 hour. Choose how it alerts you there (email, phone app, chat).
   A name that starts with the project's short name is matched to that project on the dashboard with
   no tag to add; any check that matches no project is listed on Customize, Connectors to choose for.
2. Copy the check's **ping URL** (`https://hc-ping.com/...`) into Agent Zaaheen (paste your own):

   ```
   echo https://hc-ping.com/your-check-uuid | docker compose exec -T app sh -c 'mkdir -p /data/config && cat > /data/config/backup-ping.txt'
   ```

From then on every backup tells Healthchecks when it **begins**, and then that it **worked** (the
copy off this computer too, when one is set up) or that it **FAILED**: a failure alerts you at once.
If no word arrives at all (the computer is off, Docker is stopped, Agent Zaaheen is down), Healthchecks
alerts you by itself when the grace time is up. The ping URL is in the app data, so backups carry it.
Treat it like a password (anyone with it can mark the check as fine): the log shows only its host.
Only `https://` addresses are used. If Healthchecks cannot be reached, the log says so and the backup
itself is not affected. A copy in standby pings nothing. To stop the pings, remove the file:
`docker compose exec app rm /data/config/backup-ping.txt`.

(This is separate from the Healthchecks address under **Customize, Settings, Alerts**, which is told
after each morning briefing: give the backup its own check, with its own schedule.)

**6. Test a restore once a month.** A backup you have never restored is a hope, not a backup. This
restores the newest backup into a **throwaway copy** of Agent Zaaheen (its own database and data, on
port 8799, in standby so it reads no mail and sends nothing), checks its page answers and its database
version, then removes it. Your live install is not touched. It needs the private key, so a person runs
it:

| Linux or macOS | Windows |
| --- | --- |
| `./test-restore.sh /var/backups/agentzaaheen --identity <(your-password-manager-command)` | `.\test-restore.ps1 D:\Backups -Identity E:\agentzaaheen-backup-key.txt` |

On Linux and macOS, `<( ... )` hands the key over without saving it on the server; a file works too:
`--identity /media/usb/agentzaaheen-backup-key.txt`. On Windows, give the key file on a USB stick and
remove the stick afterwards. Another port: set `AGENTZAAHEEN_TEST_PORT` first. The test needs about
as much free memory as Agent Zaaheen itself. It ends with `test restore PASSED` or
`test restore FAILED` and why.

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

A backup locked to a public key (nightly backups) needs the private key instead of a passphrase:
add `--identity /path/to/agentzaaheen-backup-key.txt` (Windows: `-Identity E:\agentzaaheen-backup-key.txt`).
The key is handed to age through a pipe and is not copied into Agent Zaaheen.

A wrong passphrase, a wrong key or a changed file is refused, and nothing is replaced.

**A restored copy starts in standby.** It shows the dashboard and its checks, but it reads no
mailbox, sends nothing (no email replies, no phone alerts, no briefing) and runs no timed job. So it
is safe to restore onto a new computer while the old one still runs. When this copy should take over:

1. Switch the old copy off (or put it in standby), so only one copy reads your mail.
2. Open the new copy's dashboard and press **Go live** in the banner at the top. The owner confirms
   with their passkey. It goes live at once, with no restart.

To keep a copy in standby on purpose (a practice copy), put `AGENTZAAHEEN_STANDBY=1` in `.env` and run
`docker compose up -d app`: it then starts in standby every time, even after Go live. Remove the line
to let it stay live.

**Versions.** A backup made by a **newer** Agent Zaaheen than the one installed is refused, and
nothing is replaced: install that version first (set `AGENTZAAHEEN_IMAGE` in `.env` to it and run
the update), then restore again. A backup made by an **older** version is restored with a note; its
database is brought up to date when Agent Zaaheen starts.

You can also open a backup without Agent Zaaheen, with age itself:
`age -d agentzaaheen-backup-....age | tar x` gives `db.dump` (a PostgreSQL custom-format dump) and
`data/` (the vault master key and logs).

### Moving a hand-made server onto the bundle (ours)

Only for the project's own server, which still runs the older hand-made set-up (a systemd service,
Postgres in its own docker container, files in `/opt/agentzaaheen`). `tools/server_export.py` turns it
into **one backup in exactly this bundle's format** (the database, the vault master key from the
service's `vault_key` credential, the customer-name key, the config folder, the documents, the search
counts and the logs), locked to an age public key, so `restore.sh` takes it unchanged. Run it as
root on that server, from the app folder:

```sh
VAULT=$(systemctl cat agentzaaheen-core | grep -E '^LoadCredential(Encrypted)?=vault_key(:|$)')
systemd-run --wait --pipe --collect -p PrivateTmp=yes -p "$VAULT" \
  -p WorkingDirectory=/opt/agentzaaheen/app \
  /opt/agentzaaheen/app/.venv/bin/python -m tools.server_export \
  --recipient /root/agentzaaheen-backup.pub --dest /root/agentzaaheen-moves
```

`--recipient` is the public key file (`age1...`; never the private key). It needs `age` and
`docker` on the server and asks no question. Then restore the file in the bundle with
`./restore.sh FILE --identity PRIVATE-KEY-FILE`: the copy starts in standby, so the old service
keeps running until the owner presses Go live (after stopping the old service).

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
3. Delete the `.env` file, the `secrets` folder (and the `models` folder, if you made one) and this
   folder.

To remove the program but keep the data (to install again later): `docker compose down`.

## How it is kept safe

- The page is published on **127.0.0.1 only**: other computers on your network or the internet
  cannot open it. Change this only through `AGENTZAAHEEN_BIND` in `.env`, never by editing
  `compose.yaml`; anything other than `127.0.0.1` means the first passkey needs the one-time code.
- The database is never published outside Docker.
- Both parts run as users that are not administrators, with read-only system files and no extra
  powers. The images are pinned to exact versions. Ready-made Agent Zaaheen images are signed, and
  their signature is checked before they are used when cosign is installed.
- The database password is in `secrets/db_password`. Docker hands it to the two parts as a file
  (a Compose secret), never as a setting other programs can list. The `secrets` folder is yours
  only; neither it nor `.env` is ever part of the repository or a backup. Do not change the
  password file: the database keeps the password it was made with.
- The vault master key is made the first time Agent Zaaheen starts, inside its own Docker volume,
  and is saved only in your encrypted backups.
- The Cloudflare Tunnel's token (when you use one) is kept sealed with the vault master key. Opened,
  it exists only in a small in-memory folder that the app and the tunnel share, readable by them
  only, and only while this copy is live. The tunnel publishes nothing on this computer.
- A model key goes over plain `http` only to the app's own container (`127.0.0.1`), a part of the
  bundle (`http://model:8080`), or `host.docker.internal` when that name is the container's own
  gateway, this very computer ("Model on this machine, core in the bundle"). Anything else needs
  `https`. Cloudflare Access's token never goes over plain `http`.
