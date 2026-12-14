<h1>
    <img src="pictures/icon.svg" height="32" width="auto" alt="logo" style="vertical-align: middle; margin-right: 15px;">
    Maildrop
</h1>

*A simple self hostable email inbox*

![App Screenshot](pictures/app.png)

## Table of Contents
- [Table of Contents](#table-of-contents)
- [About The Project](#about-the-project)
  - [Features](#features)
- [Getting Started](#getting-started)
  - [Prerequisites](#prerequisites)
  - [Installation](#installation)
  - [Running with docker](#running-with-docker)
- [Connecting to your domain](#connecting-to-your-domain)
  - [Taking a domain out of use](#taking-a-domain-out-of-use)
- [Configuration](#configuration)
- [Outlook mailboxes](#outlook-mailboxes)
- [Sending](#sending)
- [API Reference](#api-reference)
- [License](#license)

## About The Project

Maildrop is a self hostable and easy to use email service that allows you to receive emails on any address on your domain.  

It is perfect for:
- People who want to easily use multiple email addresses.
- Signing up for services without without using your main email address.
- Easily creating multiple accounts on websites.

### Features

- [x] Random email generation
- [x] Use custom emails
- [x] Support for password protected inboxes
- [x] Clean UI
- [x] Easy setup
- [x] Automatic inbox clearing
- [x] (Optional) Sending Emails  
[Set up sending](#sending)

## Getting Started

If you wish to install maildrop and run it with python, follow this guide, if you wish to install it with docker instead, then proceed to [Running with Docker](#running-with-docker).

### Prerequisites

- Python 3
- pip

### Installation

1.  **Clone the repository**

    ```bash
    git clone https://github.com/haileyydev/maildrop.git
    cd maildrop
    ```

2.  **Create a venv and activate it**

    ```bash
    python -m venv venv
    source venv/bin/activate
    ```

3.  **Install the requirements**

    ```bash
    pip install -r requirements.txt
    ```

4.  **Run the application**

    ```bash
    sudo python app.py
    ```

Maildrop will be running on port 5000 and the smtp server on port 25.

**The application must be run as root for the SMTP server to work**

### Running with docker

Alternatively, you can run maildrop inside of a docker container using the official docker image.

Use this command to run maildrop in a docker container:
```
sudo docker run \
  -d \
  --restart unless-stopped \
  --name maildrop \
  -p 5000:5000 \
  -p 25:25 \
  -e DOMAIN="yourdomain.com" \
  haileyydev/maildrop:latest  
```
Or if you prefer docker compose, Add this to your compose.yml file:
```
services:
  maildrop:
    image: haileyydev/maildrop:latest
    container_name: maildrop
    restart: unless-stopped
    ports:
      - "5000:5000"
      - "25:25"
    environment:
      - DOMAIN=yourdomain.com
```
and then start it: `sudo docker compose up -d`


## Connecting to your domain

Mail reaches the site through Resend: Resend receives it on the domain and sends it to the `/webhook/resend` webhook. Adding a domain, or bringing back one that was removed, takes these steps.

1. **Resend → Domains → Add domain**, in the region `eu-west-1`.
2. **Create the records Resend lists** at the DNS provider (Porkbun here): the DKIM `TXT` record `resend._domainkey` and the sending records (`CNAME` `rsend` and `send` for new domains).
3. **Turn on Enable receiving** on the domain page in Resend. It shows the `MX` record to create.
4. **Create that `MX` record** on the domain itself (host `@`, priority `10`), with exactly the value Resend shows. Domains added since December 2026 run on Resend Forge and use `receive-euw1.forge.rmta.net`; older ones use `inbound-smtp.eu-west-1.amazonaws.com`. Keep only this one `MX` record: a second one with the same priority sends part of the mail to a server that rejects it.
5. **Press Verify now** in Resend until the domain and the `MX` record are `Verified` (DNS changes take up to 10 minutes).
6. **Add the domain to `DOMAINS`** in the service's variables on Railway, comma-separated with the others, and deploy. The site ignores mail for domains that are not listed. `GET /get_domains` shows the list the site uses.
7. **Test it** with an email that has a code in it, such as "Your code is 123456": emails without a code or a link are dropped.

### Taking a domain out of use

Remove it from `DOMAINS` only, and leave it in Resend with receiving on and its DNS as it is. Resend keeps accepting the mail and the site ignores it. Deleting the domain from Resend, or its `MX` record, makes every email to it bounce, and sites then stop writing to those addresses for good, even after the domain comes back: that happened to old OnlyFans accounts on two domains that were deleted from Resend from October to December 2026.

## Configuration

Edit .env to change these or set environment variables if you are using docker. These are currently all of the options

| Variable              | Description                                           |
| --------------------- | ----------------------------------------------------- |
| `FLASK_HOST`          | The host for the website.                             |
| `FLASK_PORT`          | The port for the website.                             |
| `SMTP_HOST`           | The host for the SMTP server.                         |
| `SMTP_PORT`           | The port for the SMTP server.                         |
| `INBOX_DB_FILE`       | The SQLite file where emails are stored.              |
| `MAX_INBOX_SIZE`      | The maximum size of stored emails, in bytes. Past it the oldest emails are dropped. |
| `PROTECTED_ADDRESSES` | A regex for inboxes that require a password.          |
| `PASSWORD`            | The password for protected inboxes.                   |
| `DOMAIN`              | The domain to be used for generating email addresses. |
| `DOMAINS`             | Comma-separated list of domains (overrides `DOMAIN`). |
| `RESEND_API_KEY`      | Resend API key, used to fetch received email bodies.  |
| `RESEND_WEBHOOK_SECRET` | Optional. Signing secret of the Resend webhook (`whsec_...`). When set, webhooks without a valid signature are rejected. |
| `DATA_DIR`            | Folder for the email database and the admin data. Defaults to the Railway volume (`RAILWAY_VOLUME_MOUNT_PATH`) or the current folder. |
| `ADMIN_PASSWORD`      | Password of the owner of the admin panel at `/admin`. The panel is disabled while it is empty. |
| `SECRET_KEY`          | Optional. Signs the admin session cookie; derived from `ADMIN_PASSWORD` if not set. |
| `TELEGRAM_BOT_TOKEN`  | Optional. Token from @BotFather; turns on the Telegram bot. |
| `PUBLIC_URL`          | Optional. Public address of the site for the Telegram webhook; on Railway `RAILWAY_PUBLIC_DOMAIN` is used. |
| `TELEGRAM_API_URL`    | Optional. Proxy for Bot API calls instead of `https://api.telegram.org` (see below). |
| `OUTLOOK_CLIENT_ID`   | Optional. Application (client) ID of the Azure app that connects Outlook mailboxes (see [Outlook mailboxes](#outlook-mailboxes)). |
| `OUTLOOK_CLIENT_SECRET` | Optional. A client secret of that app. Both are needed to connect mailboxes. |

## Admin panel

Open `/admin` and log in with a password: `ADMIN_PASSWORD` for the owner, or a password the owner gave to a user.

The panel has two columns: addresses on the left (with search and their own scrolling), emails on the right, newest first and refreshed every 5 seconds. One-time codes and verification links are detected and shown in front of each email; click a code to copy it. Click an address to see only its emails. The trash icon next to an email deletes it for good. When the panel is narrow (a phone, the split screen) the columns become tabs.

**Only codes and links are kept.** An email with neither is dropped on arrival, everywhere, including the temporary mail page; each drop is logged with its sender and subject, and the email itself stays in Resend. The exception is an email whose body could not be loaded from Resend: it is kept, so that a failure shows up in the panel instead of mail silently vanishing.

Because a missed code or link loses the email, detection (`src/backend/code_extractor.py`) is checked against the shapes of real emails in `tests/test_detection.py`. When an email goes missing, add its shape there, then run `python tests/test_detection.py`.

Addresses are grouped into folders: the tabs at the top switch between all addresses and a single folder. An address added while a folder is open goes into it; the menu of an address (the three dots or a right click on it) copies it, changes its note, moves it or removes it. Deleting a folder keeps its addresses, just without a folder.

**Many addresses at once:** drop a text file on the address list, or pick one with the button next to **+**. Every address in it on the site's domains goes into the open folder (or the one chosen in the form), the same way as one typed in: an address in another folder moves here. A message then counts the added ones, those already there, and the skipped ones (other domains, typos).

The switch in the top bar changes the view: **Панель**, **Сплит** (temporary mail on the left, the panel on the right) and **Почта** (temporary mail only).

**Users.** The owner creates users under **Пользователи**, gives each a password and chooses their folders. A user sees only those folders with their addresses and emails, and can add addresses, link Telegram groups and create API keys, all limited to them. Only the owner creates folders. There are no logins: the password alone tells who is logging in, so passwords must be unique.

**Privacy.** Addresses listed in the panel are private: for anyone without access to their folder, the public temporary mail page shows them as an empty inbox. Other addresses work as usual. The `/debug/*` endpoints require the owner's login.

## API for external programs

Programs can read codes and verification links from chosen folders with an API key, created in the panel under **API**. The API is read-only. See the `/api/docs` page of your installation, or [docs/API.md](docs/API.md).

## Telegram bot

The bot posts one-time codes (or the verification link, when an email has no code) to Telegram groups, and lets the group add addresses.

1. Create a bot with [@BotFather](https://t.me/BotFather) and put its token in `TELEGRAM_BOT_TOKEN`. On startup the app registers the webhook (`/telegram/webhook`) at its public address.
2. In the admin panel open **Telegram** → **Привязать группу**, add the bot to the group, and send the shown `/link` command there. The bot doesn't need admin rights: commands addressed to it (`/add@bot ...`), replies to its messages and its buttons always reach it. Only an address sent as a plain message right after a bare `/add` (without "reply") needs the bot to be an admin.
3. Tick the folders the group gets codes for. Each group only sees its own folders.

Commands in a linked group: `/add name@domain [note]` (the bot asks which folder), `/remove name@domain`, `/list`, `/help`.

**Railway and Telegram:** Telegram blocks some of Railway's IP ranges, so calls to `api.telegram.org` can time out (the Telegram panel in the admin shows the last error). The fix is a Cloudflare Worker that forwards the calls: deploy [docs/telegram-proxy-worker.js](docs/telegram-proxy-worker.js) as a worker and set `TELEGRAM_API_URL` to its address.

## Outlook mailboxes

The owner can connect personal Outlook and Hotmail mailboxes. The site then fetches their new emails itself, every 20 seconds, from the Inbox and Junk Email, and treats them like mail from Resend: codes and links are kept and go to the panel, Telegram and the API. This replaces forwarding rules, which Microsoft keeps turning off on personal mailboxes.

A mailbox delivers to its **twin**: the address on one of the site's domains that its forwarding rule used to send to. Its mail is filed under the twin, so programs reading codes by that address through the API keep working. A mailbox connected without a twin gets a row of its own, under its Outlook address.

**Setting it up, once:**
1. Register an app at https://aka.ms/appregistrations (an app made for n8n will do). Its **Supported account types** must include personal Microsoft accounts.
2. In the app's **Authentication**, add the platform **Web** with the redirect URI `https://<your site>/admin/outlook/callback`, exactly; on Railway that is `https://<RAILWAY_PUBLIC_DOMAIN>/admin/outlook/callback`.
3. In **Certificates & secrets**, make a client secret and copy its **Value**.
4. Set `OUTLOOK_CLIENT_ID` (the app's **Application (client) ID**) and `OUTLOOK_CLIENT_SECRET` on the server, and deploy.

**Connecting mailboxes:** press **Outlook** above the address list and paste the list of mailboxes, a line each: the Outlook address, its password and its twin, in any order (`box@outlook.com:password twin@domain`). The twin can be left out when it has the same name before `@` (letter case doesn't matter), or when its note names the mailbox. Rows can be pasted straight from a spreadsheet: in a row of cells the password is the last filled cell that isn't an address or a checkbox, so the Outlook password column has to be the rightmost one copied. The panel shows the length and first two characters of the first row's password to check it. The panel then goes through the list: each **Войти в ящик** copies the password and opens the Microsoft sign-in for that mailbox; paste the password, accept, and the panel comes back to the next one. Microsoft always asks to sign in, so a Microsoft account the browser is already signed in to isn't taken by mistake; when it offers to send a code instead, choose to use the password, or send the code to the twin, where it shows up in the panel. Signing in to another mailbox than the one asked for is refused. The passwords stay in that browser tab only and are never sent to the site. Mail received in the ten minutes before connecting is fetched too.

**Several browsers at once:** paste the same list in each browser (separate browsers or profiles, or private windows) and start it in each. Before every sign-in a browser asks the site for its next mailbox and gets one that no other browser is signing in to and that isn't connected yet, so they never take the same one. Only the addresses go to the site, the passwords stay in each browser. A browser holds its mailbox for 15 minutes from its last request, and keeps the ones it skipped; a closed browser's mailboxes go to the others after that, and **Остановить** gives them up at once. A browser whose remaining mailboxes are all held by others waits and checks again every 15 seconds.

The **Outlook** badge on an address turns yellow when its checks have failed for over ten minutes (Microsoft busy, no connection; they are retried, and the mail that came meanwhile is fetched at the first check that works). Shorter failures pass by themselves and only show in the badge's tooltip. A failing mailbox is checked less often, up to every two minutes or as long as Microsoft's `Retry-After` asks, and the log has Microsoft's error code and `request-id` for each failure. Click the badge for the details. It turns red when Microsoft no longer accepts the access, after a password change for example: choose **Переподключить Outlook** in its menu and sign in again. **Отвязать Outlook** stops fetching and keeps the address. Only the owner connects and unlinks mailboxes, and removes addresses that have one; users with the folder see the emails.

When an old forwarding rule still works, the same code arrives twice, from Resend and from the mailbox: a code or link repeating one the address got within 3 minutes isn't stored or sent again.

The access to the mailboxes (refresh tokens) is kept in `outlook_accounts.json` next to the other data: keep it private. The site only asks to read mail (`Mail.Read`), never to send or change it. Mail of Outlook addresses is never shown on the public temporary mail page, which serves only the site's own domains. The client secret expires (24 months at most): when every badge turns yellow with a message about `OUTLOOK_CLIENT_SECRET`, make a new secret in Azure and update the variable.

## Deploying on Railway

1. Create a service from this repository. Railway builds it with the `Dockerfile` (see `railway.json`) and passes the port in `$PORT`.
2. Attach a volume to the service (for example at `/data`). The app stores its data there through `RAILWAY_VOLUME_MOUNT_PATH`, so the inbox and the admin address list survive redeploys.
3. Set the variables: `DOMAINS`, `RESEND_API_KEY`, `ADMIN_PASSWORD` (and `PASSWORD` if you use protected inboxes).
4. In Resend, point the inbound webhook to `https://<your-app>.up.railway.app/webhook/resend`.
5. Recommended: copy the webhook's signing secret from Resend into `RESEND_WEBHOOK_SECRET`, so nobody else can post fake emails to the webhook.

## Sending
Maildrop also supports sending mail as an optional feature. Visit the [Sending Guide](docs/SENDING.md) for instructions.

## API Reference
Visit the [API Reference](docs/API.md) for instructions on interacting with maildrop via the simple JSON API.

## License

Distributed under the GNU General Public License v3.0.