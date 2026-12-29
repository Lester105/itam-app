"""
Email a digest of warranties, licenses and contracts that expired recently or
end soon, to every active technician and administrator that has an email address.

Run it once a day with the Windows Task Scheduler or cron:

    python send_alerts.py            # send
    python send_alerts.py --dry-run  # print the message instead of sending
    python send_alerts.py --days 14  # look 14 days ahead (default 30)

Settings come from environment variables:

    ITAM_SMTP_HOST      mail server (required to send)
    ITAM_SMTP_PORT      default 587
    ITAM_SMTP_USER      login, optional
    ITAM_SMTP_PASSWORD  password, optional
    ITAM_SMTP_FROM      sender address, default is ITAM_SMTP_USER
    ITAM_SMTP_SSL       set to 1 for implicit TLS (usually port 465); otherwise STARTTLS is used
    ITAM_URL            address of the app, added to the message (optional)
"""

import argparse
import os
import smtplib
import sys
from email.message import EmailMessage

import db
from itam_app import expiring, warranty_rows


def build_digest(conn, days=30):
    """Return the message text, or None when nothing needs attention."""
    sections = [
        ('Warranties', warranty_rows(conn)),
        ('Licenses', expiring(conn, 'licenses', 'expire_date', 't.name')),
        ('Contracts', expiring(conn, 'contracts', 'end_date', 't.name')),
    ]
    lines = []
    for title, rows in sections:
        # Items that expired more than a month ago were reported already.
        rows = [r for r in rows if -30 <= r['days'] <= days]
        if not rows:
            continue
        lines.append(f'{title} ({len(rows)})')
        for r in rows:
            when = f'expired {-r["days"]} day(s) ago' if r['days'] < 0 else f'ends in {r["days"]} day(s)'
            lines.append(f'  - {r["label"]}: {r["due"]} ({when})')
        lines.append('')
    if not lines:
        return None
    url = os.environ.get('ITAM_URL')
    if url:
        lines.append(f'Details: {url.rstrip("/")}/alerts')
    return '\n'.join(lines).rstrip() + '\n'


def recipients(conn):
    rows = conn.execute(
        "SELECT email FROM users WHERE active = 1 AND role IN ('technician', 'super-admin') "
        "AND email IS NOT NULL AND email != ''"
    ).fetchall()
    return sorted({r['email'] for r in rows})


def send(text, to):
    host = os.environ.get('ITAM_SMTP_HOST')
    user = os.environ.get('ITAM_SMTP_USER')
    sender = os.environ.get('ITAM_SMTP_FROM') or user
    if not host or not sender:
        raise SystemExit('Set ITAM_SMTP_HOST and ITAM_SMTP_FROM (or ITAM_SMTP_USER) first.')

    message = EmailMessage()
    message['Subject'] = 'Asset alerts: warranties, licenses and contracts ending soon'
    message['From'] = sender
    message['To'] = ', '.join(to)
    message.set_content(text)

    port = int(os.environ.get('ITAM_SMTP_PORT', '587'))
    if os.environ.get('ITAM_SMTP_SSL') == '1':
        server = smtplib.SMTP_SSL(host, port, timeout=30)
    else:
        server = smtplib.SMTP(host, port, timeout=30)
    with server:
        if os.environ.get('ITAM_SMTP_SSL') != '1':
            server.starttls()
        if user:
            server.login(user, os.environ.get('ITAM_SMTP_PASSWORD', ''))
        server.send_message(message)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--days', type=int, default=30, help='how far ahead to look (default 30)')
    parser.add_argument('--dry-run', action='store_true', help='print the message, send nothing')
    args = parser.parse_args(argv)

    conn = db.connect()
    text = build_digest(conn, args.days)
    to = recipients(conn)
    conn.close()

    if text is None:
        print('Nothing to report.')
        return 0
    if args.dry_run:
        print(f'To: {", ".join(to) or "(nobody has an email address)"}\n\n{text}')
        return 0
    if not to:
        print('No active technician or administrator has an email address.', file=sys.stderr)
        return 1
    send(text, to)
    print(f'Sent to {len(to)} recipient(s).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
