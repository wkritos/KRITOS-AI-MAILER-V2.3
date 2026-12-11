# KRITOS V2.3 — Bulk Mailer Pro

A Flask-based web dashboard for managing and running multi-threaded SMTP email campaigns with IMAP inbox verification, proxy support, dynamic template variables, and real-time logging. Ready to clone and run locally with no login or user setup required.

![KRITOS V2.3 Dashboard](assets/dashboard.jpg)

## Features

- **Web Dashboard** (`templates/index.html`):
  - **Dashboard**: Start, pause, and stop campaigns, monitor live progress, and view real-time logs.
  - **SMTP Config & SMTPS**: Add multiple SMTP accounts (`host|port|user|pass`), test connections asynchronously, and rotate across working servers.
  - **Proxy Manager**: Run `kritos_proxy.py` directly from the UI to test and collect working IMAP proxies, follow live output, or stop the job.
  - **Target Emails**: Manage recipient lists and export/clear target lists.
  - **HTML Message & Visual Editor**: Compose HTML or plain-text emails with live preview and dynamic placeholders (`[email]`, `[user]`, `[domain]`, `[date]`, `[time]`, `[random_string]`, `[random_number]`, `[random_9numbers]`, `[random_ip]`, `[os]`, `[browser]`, `[KRITOS]`).
  - **Settings**: Configure IMAP watch account credentials (`watch_user`, `watch_pass`, `watch_server`), threads, batch size, delay, and test email options.
  - **24H Stats & Error Guide**: Track recent sending statistics (`stats.json`) and troubleshoot common SMTP/IMAP errors.

## Quick Start

### 1. Install Dependencies

```bash
pip install -r requirements.txt
```

### 2. Configure (Optional)

Copy the example config if you want a starting `mailer_config.json` file (or configure everything directly from the web UI, which creates/updates `mailer_config.json`):

```bash
cp mailer_config.example.json mailer_config.json
```

### 3. Run Locally

```bash
python app.py
```

By default, `app.py` starts on `http://0.0.0.0:8080` (configurable via `HOST` and `PORT` environment variables). Running `python mailer.py` directly defaults to port `5000`.

## Project Structure

- `app.py` / `wsgi.py` — Application entry points for local runs, Gunicorn, Docker, and Wasmer.
- `mailer.py` — Core Flask app, `MailerEngine` campaign runner, SMTP/IMAP handlers, and REST API.
- `kritos_proxy.py` — Standalone and dashboard-integrated IMAP proxy checker.
- `proxy_utils.py` — Proxy URI parser and SOCKS/HTTP tunnel socket helpers.
- `templates/index.html` — Single-page dashboard UI.
- `mailer_config.example.json` — Clean template for `mailer_config.json`.
- `requirements.txt` — Python dependencies (`flask`, `PySocks`, `gunicorn`, `werkzeug`, `requests`).
- `Dockerfile`, `Procfile`, `wasmer.toml`, `app.yaml` — Deployment configurations.

## IMAP Proxies

IMAP connections use entries from `proxies.txt`. Plain `host:port` entries are treated as HTTP proxies; use `socks4://host:port` or `socks5://host:port` for SOCKS proxies. HTTPS-to-proxy (`https://`) is not supported. Authenticated proxies can use URI form, for example `http://user:encoded-password@host:port` or `socks5://user:encoded-password@host:port`; percent-encode reserved characters in credentials. IPv6 proxy addresses must be bracketed, for example `http://[2001:db8::1]:8080`. The legacy `host:port:user:password` form is also accepted for HTTP proxies. Unmarked proxy addresses are assumed to be HTTP; their type cannot be inferred from the address alone. The app tries up to 10 randomly ordered proxies, with a 5-second connection timeout per proxy, and continues to the next one when a proxy cannot connect. SMTP connections are not routed through these proxies.

`kritos_proxy.py` tests the TCP/TLS connection and unauthenticated IMAP greeting/capability exchange; it does not log in, open a mailbox, or read the account password. Set `watch_server` in `mailer_config.json` to an IMAP test server you own or are authorized to test. A proxy is classified as working if it completes that TLS/IMAP handshake. This check does not use an HTTP health-test endpoint, and its default concurrency is 5. The mailer itself still uses the configured account when it needs to check a mailbox.

You can run `kritos_proxy.py` from the dashboard's **Proxy Manager** tab, follow its output, or stop it. The dashboard limits checks to 5 concurrent workers and a target of 100 results, requires confirming authorization for the configured IMAP server, and prevents running the checker alongside a mail campaign.

## Deployment

### Docker

```bash
docker build -t kritos-mailer .
docker run -p 8080:8080 kritos-mailer
```

### Gunicorn

```bash
gunicorn --bind 0.0.0.0:8080 --workers 1 --threads 8 --timeout 120 wsgi:application
```

## Tests

```bash
python -m unittest test_proxy_manager.py test_proxy_utils.py
```
