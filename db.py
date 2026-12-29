import os
import secrets
import sqlite3

from werkzeug.security import generate_password_hash

from entities import (
    DEFAULT_STATES, ENTITIES, EXTRA_COLUMNS, HIERARCHICAL_KINDS,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get('ITAM_DB', os.path.join(BASE_DIR, 'itam.db'))

FIXED_TABLES = """
CREATE TABLE IF NOT EXISTS ticket_followups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    user_id INTEGER,
    content TEXT NOT NULL,
    is_solution INTEGER NOT NULL DEFAULT 0,
    date_added TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    user_id INTEGER,
    action TEXT NOT NULL,
    detail TEXT,
    date_added TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL,
    by_user_id INTEGER,
    note TEXT,
    assigned_at TEXT DEFAULT CURRENT_TIMESTAMP,
    returned_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_assignments_asset ON assignments(asset_id);
CREATE TABLE IF NOT EXISTS po_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    po_id INTEGER NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    itemtype TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    unit_cost NUMERIC,
    warranty_months INTEGER,
    depreciation_months INTEGER,
    received INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS audit_scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    audit_id INTEGER NOT NULL REFERENCES audits(id) ON DELETE CASCADE,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    user_id INTEGER,
    scanned_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (audit_id, asset_id)
);
CREATE INDEX IF NOT EXISTS idx_logs_item ON logs(entity, item_id);
CREATE INDEX IF NOT EXISTS idx_assets_type ON assets(itemtype);
CREATE INDEX IF NOT EXISTS idx_assets_parent ON assets(parent_id);
CREATE INDEX IF NOT EXISTS idx_dropdowns_kind ON dropdowns(kind);
CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_assets_computer_serial
    ON assets(serial) WHERE itemtype = 'computer' AND serial IS NOT NULL;
"""


def connect(path=None):
    conn = sqlite3.connect(path or DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


def _table_columns():
    """Merge the columns of every entity that shares a table."""
    tables = {}
    for entity in ENTITIES.values():
        columns = tables.setdefault(entity.table, {})
        for name, ddl in EXTRA_COLUMNS.get(entity.table, []):
            columns[name] = ddl
        for field in entity.fields:
            columns[field.name] = field.sql_type + (' UNIQUE' if field.unique else '')
    return tables


def init_db(conn):
    for table, columns in _table_columns().items():
        body = ',\n    '.join(f'{name} {ddl}' for name, ddl in columns.items())
        conn.execute(
            f'CREATE TABLE IF NOT EXISTS {table} (\n'
            f'    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    {body},\n'
            f'    date_added TEXT DEFAULT CURRENT_TIMESTAMP,\n'
            f'    date_mod TEXT\n)'
        )
    # Databases created by an earlier version miss columns added since.
    for table, columns in _table_columns().items():
        have = {row['name'] for row in conn.execute(f'PRAGMA table_info({table})')}
        for name, ddl in columns.items():
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl.replace(' UNIQUE', '')}")
    conn.executescript(FIXED_TABLES)

    for state in DEFAULT_STATES:
        get_or_create_dropdown(conn, 'state', state)

    created_admin = False
    if not conn.execute('SELECT 1 FROM users').fetchone():
        # ITAM_ADMIN_PASSWORD fixes the first password; otherwise a random one is shown once.
        password = os.environ.get('ITAM_ADMIN_PASSWORD') or secrets.token_urlsafe(9)
        conn.execute(
            "INSERT INTO users (login, password, realname, role, active) "
            "VALUES ('admin', ?, 'Administrator', 'super-admin', 1)",
            (generate_password_hash(password),),
        )
        created_admin = True
        if not os.environ.get('ITAM_ADMIN_PASSWORD'):
            print(f'Created account "admin" with password: {password}\n'
                  'Change it under My account after logging in.')
    conn.commit()
    return created_admin


def get_or_create_dropdown(conn, kind, name, parent_id=None):
    """Return the id of a dropdown value, creating it when missing."""
    row = conn.execute(
        'SELECT id FROM dropdowns WHERE kind = ? AND name = ? COLLATE NOCASE '
        'AND parent_id IS ?',
        (kind, name, parent_id),
    ).fetchone()
    if row:
        return row['id']

    completename = name
    if parent_id:
        parent = conn.execute(
            'SELECT completename FROM dropdowns WHERE id = ?', (parent_id,)
        ).fetchone()
        completename = f"{parent['completename']} > {name}"

    return conn.execute(
        'INSERT INTO dropdowns (kind, name, parent_id, completename) VALUES (?, ?, ?, ?)',
        (kind, name, parent_id, completename),
    ).lastrowid


def rebuild_completenames(conn, kind):
    """Recompute 'A > B > C' names for a hierarchical dropdown."""
    if kind not in HIERARCHICAL_KINDS:
        conn.execute(
            "UPDATE dropdowns SET completename = name WHERE kind = ?", (kind,)
        )
        return

    rows = {
        r['id']: r for r in conn.execute(
            'SELECT id, name, parent_id FROM dropdowns WHERE kind = ?', (kind,)
        )
    }

    def full_name(row_id, seen=()):
        row = rows[row_id]
        parent = row['parent_id']
        if parent in rows and parent not in seen and parent != row_id:
            return f"{full_name(parent, seen + (row_id,))} > {row['name']}"
        return row['name']

    for row_id in rows:
        conn.execute(
            'UPDATE dropdowns SET completename = ? WHERE id = ?',
            (full_name(row_id), row_id),
        )


def subtree_ids(conn, location_id):
    """A location and all of its descendants."""
    return [
        r[0] for r in conn.execute(
            'WITH RECURSIVE tree(id) AS ('
            ' SELECT ? UNION ALL '
            " SELECT d.id FROM dropdowns d JOIN tree ON d.parent_id = tree.id"
            ' WHERE d.kind = \'location\') SELECT id FROM tree',
            (location_id,),
        )
    ]


def write_log(conn, entity, item_id, user_id, action, detail=''):
    conn.execute(
        'INSERT INTO logs (entity, item_id, user_id, action, detail) VALUES (?, ?, ?, ?, ?)',
        (entity, item_id, user_id, action, detail),
    )
