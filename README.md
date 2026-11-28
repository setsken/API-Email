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
  - [Example DNS configurations](#example-dns-configurations)
- [Configuration](#configuration)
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

Follow this guide to set up receiving emails on your domain.

1. **Ensure port `25` is open**  
This is the port the smtp server uses. Some ISPs block this so you may need to use a tunnel or host maildrop in the cloud.
2. **Create an `A` record in your dns settings**  
Create this on the domain you want the maildrop running on. The ip address should be pointed to the public ip address of the server running maildrop.
3. **Create an `MX` record in your dns settings**  
Create this on the domain you want emails to be sent to. It should be pointed to the domain you created your `A` record on.
4. **Edit `.env` and change the domain to your domain**  
Edit the .env file and set `DOMAIN` to the domain you are receiving emails on (so the domain you created the MX record on). This is used for email address generation. If you are using docker, edit the DOMAIN environment variable directly.

---

### Example DNS configurations
This is what the dns configuration should look like once you have created the records.

---

**If you are running maildrop on a different domain/subdomain than the one you are receiving emails on:**

| Type | Domain                | Points To                |
| ---- | --------------------- | ------------------------ |
| `A`  | `maildrop.domain.com` | Your server's IP address |
| `MX` | `domain.com`          | `maildrop.domain.com`    |

In this configuration, you would be able to access maildrop from http://maildrop.domain.com:5000 (or preferably https://maildrop.domain.com if you are running a reverse proxy with https)

---

**If you are running maildrop on the same domain/subdomain than the one you are receiving emails on:**

| Type | Domain       | Points To                |
| ---- | ------------ | ------------------------ |
| `A`  | `domain.com` | Your server's IP address |
| `MX` | `domain.com` | `domain.com`             |

In this configuration, you would be able to access maildrop from http://domain.com:5000 (or preferably https://domain.com if you are running a reverse proxy with https)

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

## Admin panel

Open `/admin` and log in with a password: `ADMIN_PASSWORD` for the owner, or a password the owner gave to a user.

The panel has two columns: addresses on the left (with search and their own scrolling), emails on the right, newest first and refreshed every 5 seconds. One-time codes and verification links are detected and shown in front of each email; click a code to copy it. Click an address to see only its emails. The trash icon next to an email deletes it for good. When the panel is narrow (a phone, the split screen) the columns become tabs.

**Only codes and links are kept.** An email with neither is dropped on arrival, everywhere, including the temporary mail page; each drop is logged with its sender and subject, and the email itself stays in Resend. The exception is an email whose body could not be loaded from Resend: it is kept, so that a failure shows up in the panel instead of mail silently vanishing.

Because a missed code or link loses the email, detection (`src/backend/code_extractor.py`) is checked against the shapes of real emails in `tests/test_detection.py`. When an email goes missing, add its shape there, then run `python tests/test_detection.py`.

Addresses are grouped into folders: the tabs at the top switch between all addresses and a single folder. An address added while a folder is open goes into it; the menu of an address (the three dots or a right click on it) copies it, changes its note, moves it or removes it. Deleting a folder keeps its addresses, just without a folder.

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