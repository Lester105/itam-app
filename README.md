<h1 align="center">IT Asset Management (ITAM) App</h1>

<p align="center">
  A GLPI-style IT asset management and helpdesk web application built with Flask and SQLite.
</p>

## What it does

Modelled on the main menus of [GLPI](https://github.com/glpi-project/glpi):

| Menu | Contents |
|---|---|
| **Dashboard** | Item counts, tickets by status, open tickets by priority, computers by status, warranties and licenses expiring in 90 days |
| **Assets** | Computers, Monitors, Network devices, Printers, Phones, Peripherals. Peripherals and monitors can be *connected to* a computer |
| **Assistance** | Tickets (incident / request) with urgency × impact priority, categories, assignment, linked item, follow-ups and solutions |
| **Management** | Software, Licenses, Contracts, Suppliers |
| **Administration** | Users, Groups, with three profiles: `self-service`, `technician`, `super-admin` |
| **Setup** | Dropdowns: Locations (hierarchical), Statuses, Manufacturers, Models, Ticket categories |

Across every list: search, sorting, pagination, a general/detailed view toggle, and CSV export.
Every record keeps a history of changes. A global search box is in the sidebar.

### Asset lifecycle and workflows

| Feature | Where | How it works |
|---|---|---|
| **Check-out / check-in** | Asset detail page | Check-out assigns the item to a user and sets it to *Deployed*. Check-in returns it to *Storage*. Every change of user is kept in an assignment history |
| **Lifecycle rules** | Asset create / edit / bulk | Statuses: On order, Storage, Deployed, In Repair, Retired, Disposed. Only listed moves are allowed (for example Retired can go to Storage or Disposed, not straight back to Deployed). Disposed needs a disposal date, a method and *Data wiped = Yes*, and is final. Custom statuses added under Setup are not restricted |
| **Bulk edit** | Tick rows in any asset list | Set status or location, or delete, for many items. Status changes that break the lifecycle rules are skipped and reported |
| **CSV import** | *Import CSV* on an asset list | Upload, match columns to fields, preview (a dry run that saves nothing), then import. Locations and manufacturers are created as needed (`Site > Building` for locations). Rows whose serial or MAC already exists are skipped. Max 5000 rows |
| **Data quality** | Reports > Data quality | Duplicate serials, MACs and computer names, items with no serial / location / status, and items not changed for N days |
| **Cost and depreciation** | Asset fields, Reports > Costs | Purchase date, cost and depreciation period give a straight-line current value. Totals by type, location and group |
| **Purchase orders** | Management > Purchase orders | Add lines (type, quantity, unit cost, warranty and depreciation months). Once the order is *Ordered*, receive items against a line, optionally with serial numbers. Each received item becomes an asset in *Storage* with cost and warranty filled in. The order becomes *Partially received* or *Received* |
| **Alerts** | Reports > Alerts | Warranties, licenses and contracts that are expired or end within 90 days. *Create tickets* opens one ticket per asset whose warranty ends within 30 days (never twice for the same asset) |
| **Audits** | Tools > Audits | Pick a location and scan serial / inventory number / MAC / name. The audit lists what was found, what is missing (expected there but not scanned) and what was scanned but belongs elsewhere. Retired and Disposed items are not expected |
| **Labels** | *Print label* on an asset, or *Print labels* in the bulk bar | A printable sheet of 64 x 28 mm labels, each with a QR code, the inventory number, name, serial and location. Assets without an inventory number get `ITAM-000123` (their id) the first time they are printed. Scanning the QR code with a scanner or phone gives that number, which the audit scan box accepts. Up to 200 per sheet |
| **Email alerts** | `send_alerts.py` | A daily email digest of warranties, licenses and contracts that end within 30 days, to technicians and administrators that have an email address. See below |

All of these are for technicians and super-admins; self-service users cannot see them.

Profiles:

- **self-service** – can open tickets, see their own tickets and add follow-ups.
- **technician** – manages assets, tickets and the Management menu.
- **super-admin** – everything, including users, groups and Setup.

## Getting started

```bash
pip install -r requirements.txt
python itam_app.py
```

Open <http://127.0.0.1:5050>. On the first run the app creates the account `admin` with a **random password
and prints it in the terminal** (once). Log in and change it under *My account*. To choose the first password
yourself, set `ITAM_ADMIN_PASSWORD` before the first run.

The database (`itam.db`) and the session key (`secret.key`) are created on first run.
Set `ITAM_DB` or `ITAM_SECRET_KEY` to override them.

### Running it for other people

- The Flask debugger is off. It lets anyone who can reach the page run code, so only turn it on
  (`ITAM_DEBUG=1`) on your own machine.
- Five wrong passwords for the same login from the same address lock that login for 15 minutes. The count is kept
  in memory, so it resets when the app restarts.
- For real use, serve it with a production server instead of `python itam_app.py`, for example
  `pip install waitress` then `waitress-serve --port 5050 itam_app:app`, behind HTTPS.
- Back up `itam.db` regularly (copy the file while the app is idle).

### Email alerts

Set the mail server, then run `send_alerts.py` once a day (Windows Task Scheduler or cron):

```bash
export ITAM_SMTP_HOST=mail.example.com ITAM_SMTP_USER=alerts@example.com ITAM_SMTP_PASSWORD=...
python send_alerts.py --dry-run   # show the message and the recipients
python send_alerts.py             # send it
```

Optional: `ITAM_SMTP_PORT` (587), `ITAM_SMTP_FROM`, `ITAM_SMTP_SSL=1` for implicit TLS (port 465, otherwise STARTTLS is
used), `ITAM_URL` to add a link to the Alerts page, and `--days N` to look further ahead. Nothing is sent when
there is nothing to report. Recipients are the active technicians and super-admins with an email address on their
user record.

### Tests

```bash
python -m unittest discover tests
```

The tests run the whole app against a temporary copy of the sample data (`assets.db`); `itam.db` is not touched.
They also run on GitHub for every push.

## Importing existing data

```bash
python import_csv.py assets.db    # database of the previous version
python import_csv.py assets.csv   # spreadsheet export
```

Each row becomes a Computer. Keyboard, mouse, headset, power adapter, VGA and monitor serials become
separate items connected to that computer, and site / location / area become a Location tree
(`Site > Location > Area > POD`). Re-running the import skips serial numbers that already exist.

## Project layout

| File | Purpose |
|---|---|
| `entities.py` | One definition per item type: fields, sections, list columns, permissions |
| `db.py` | Table creation (generated from `entities.py`), seed data, history log |
| `itam_app.py` | Login, CSRF protection, generic list / detail / form / delete pages, tickets, dashboard, search |
| `import_csv.py` | Legacy data import |
| `send_alerts.py` | Email digest of expiring warranties, licenses and contracts |
| `tests/` | End-to-end tests (`python -m unittest discover tests`) |
| `templates/`, `static/` | Jinja templates and CSS |

To add a new item type, add an `Entity` in `entities.py`; its table, pages, menu entry, search and export come with it.

## Not included

Multi-entity tenancy, problems/changes, planning, knowledge base, rules, plugins, LDAP login, email collection,
network inventory agents, documents/attachments, approval workflows, camera scanning in the browser, and emails
other than the alert digest (for example ticket assignments).
