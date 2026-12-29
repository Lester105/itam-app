"""
Import legacy asset data into the new database.

Usage:
    python import_csv.py assets.csv     # spreadsheet export (27 columns)
    python import_csv.py assets.db      # the database of the previous version

Each legacy row becomes a Computer. Its keyboard, mouse, headset, power
adapter, VGA adapter and monitors become separate items connected to it, and
site / location / area values become a Location tree (Site > Location > ...).
Computers whose serial number already exists are skipped, so the script can be
run more than once.
"""

import csv
import os
import sqlite3
import sys

import db

COLUMN_MAP = [
    (0, 'serial'), (1, 'mac'), (2, 'model'), (3, 'keyboard'), (4, 'mouse'),
    (5, 'monitor_left'), (6, 'monitor_right'), (7, 'power_adapter'), (8, 'vga'),
    (9, 'headset'), (10, 'location'), (11, 'sub_location'), (12, 'area'),
    (13, 'sub_area'), (14, 'qeid'), (15, 'pein'), (16, 'user'), (17, 'site'),
    (18, 'po_number'), (19, 'image'), (20, 'hpdm_hostname'), (21, 'tag_number'),
    (22, 'date_deployed'), (23, 'date_returned'), (24, 'warranty_start'),
    (25, 'warranty_end'), (26, 'status'),
]

# legacy column -> (item type, label)
CONNECTED_ITEMS = [
    ('keyboard', 'peripheral', 'Keyboard'),
    ('mouse', 'peripheral', 'Mouse'),
    ('headset', 'peripheral', 'Headset'),
    ('power_adapter', 'peripheral', 'Power adapter'),
    ('vga', 'peripheral', 'VGA adapter'),
    ('monitor_left', 'monitor', 'Monitor (left)'),
    ('monitor_right', 'monitor', 'Monitor (right)'),
]

BLANK_MARKERS = ('', '#n/a')


def clean(value):
    value = (value or '').strip()
    return None if value.lower() in BLANK_MARKERS else value


def get_or_create_user(conn, login):
    row = conn.execute(
        'SELECT id FROM users WHERE login = ? COLLATE NOCASE', (login,)
    ).fetchone()
    if row:
        return row['id']
    # No password: this person can be assigned items but cannot log in.
    return conn.execute(
        "INSERT INTO users (login, role, active) VALUES (?, 'self-service', 1)", (login,)
    ).lastrowid


def import_row(conn, row):
    """Returns the number of items created (0 when skipped)."""
    serial = clean(row.get('serial'))
    if not serial:
        return 0
    if conn.execute(
        "SELECT 1 FROM assets WHERE itemtype = 'computer' AND serial = ?", (serial,)
    ).fetchone():
        return 0

    location_id = None
    for part in (row.get('site'), row.get('location'), row.get('sub_location'),
                 row.get('area'), row.get('sub_area')):
        if clean(part):
            location_id = db.get_or_create_dropdown(
                conn, 'location', clean(part), location_id
            )

    model = clean(row.get('model'))
    status = clean(row.get('status'))
    login = clean(row.get('user'))
    shared = {
        'location_id': location_id,
        'state_id': db.get_or_create_dropdown(conn, 'state', status) if status else None,
        'user_id': get_or_create_user(conn, login) if login else None,
    }
    name = clean(row.get('hpdm_hostname')) or serial

    def insert(values):
        columns = ', '.join(values)
        marks = ', '.join('?' * len(values))
        return conn.execute(
            f'INSERT INTO assets ({columns}) VALUES ({marks})', list(values.values())
        ).lastrowid

    computer_id = insert({
        'itemtype': 'computer', 'name': name, 'serial': serial,
        'otherserial': clean(row.get('tag_number')),
        'model_id': db.get_or_create_dropdown(conn, 'model', model) if model else None,
        'mac': clean(row.get('mac')), 'po_number': clean(row.get('po_number')),
        'image': clean(row.get('image')), 'qeid': clean(row.get('qeid')),
        'pein': clean(row.get('pein')),
        'date_deployed': clean(row.get('date_deployed')),
        'date_returned': clean(row.get('date_returned')),
        'warranty_start': clean(row.get('warranty_start')),
        'warranty_end': clean(row.get('warranty_end')),
        **shared,
    })

    created = 1
    for column, itemtype, label in CONNECTED_ITEMS:
        value = clean(row.get(column))
        if value:
            insert({
                'itemtype': itemtype, 'name': f'{label} - {name}', 'serial': value,
                'parent_id': computer_id, **shared,
            })
            created += 1
    return created


def read_csv(path):
    with open(path, newline='', encoding='utf-8-sig') as handle:
        reader = csv.reader(handle)
        next(reader)  # header row
        for number, record in enumerate(reader, start=2):
            if len(record) < len(COLUMN_MAP):
                print(f'  Row {number}: skipped (only {len(record)} columns)')
                continue
            yield {name: record[index] for index, name in COLUMN_MAP}


def read_legacy_db(path):
    source = sqlite3.connect(path)
    source.row_factory = sqlite3.Row
    for row in source.execute('SELECT * FROM assets ORDER BY id'):
        yield dict(row)
    source.close()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    path = sys.argv[1]
    if not os.path.exists(path):
        print(f'File not found: {path}')
        sys.exit(1)

    rows = read_legacy_db(path) if path.lower().endswith('.db') else read_csv(path)

    conn = db.connect()
    db.init_db(conn)

    computers = skipped = items = 0
    for row in rows:
        created = import_row(conn, row)
        if created:
            computers += 1
            items += created - 1
        else:
            skipped += 1
    conn.commit()

    print(f'Imported {computers} computers and {items} connected items into {db.DB_PATH}')
    print(f'Skipped {skipped} rows (blank or already-existing serial)')
    conn.close()


if __name__ == '__main__':
    main()
