import calendar
import csv
import hmac
import io
import os
import re
import secrets
import sqlite3
import tempfile
import time
from datetime import date

from flask import (
    Flask, Response, abort, flash, g, redirect, render_template, request,
    session, url_for,
)
from werkzeug.routing import BaseConverter
from werkzeug.security import check_password_hash, generate_password_hash

import segno
from markupsafe import Markup

import db
from entities import (
    ENTITIES, GROUPS, HIERARCHICAL_KINDS, LEVELS, LIFECYCLE, LIST_LABELS, OPEN_STATUSES,
    OUT_OF_SERVICE, ROLE_LEVEL, TICKET_STATUSES, Entity, fk_target,
)

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 5 * 1024 * 1024  # CSV uploads

PER_PAGE = 50
# Fields that can be changed on many assets at once.
BULK_FIELDS = ('state_id', 'location_id', 'group_id', 'manufacturer_id', 'supplier_id')


def _load_secret_key():
    key = os.environ.get('ITAM_SECRET_KEY')
    if key:
        return key
    path = os.path.join(db.BASE_DIR, 'secret.key')
    if not os.path.exists(path):
        with open(path, 'w') as handle:
            handle.write(secrets.token_hex(32))
    with open(path) as handle:
        return handle.read().strip()


app.secret_key = _load_secret_key()
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'


class EntityConverter(BaseConverter):
    regex = '|'.join(ENTITIES)

    def to_python(self, value):
        return ENTITIES[value]

    def to_url(self, value):
        return value.key if isinstance(value, Entity) else value


app.url_map.converters['entity'] = EntityConverter


# --------------------------------------------------------------------------
# Request plumbing: database, current user, CSRF, access control
# --------------------------------------------------------------------------

def get_db():
    if 'db' not in g:
        g.db = db.connect()
    return g.db


@app.teardown_appcontext
def close_db(_error):
    conn = g.pop('db', None)
    if conn is not None:
        conn.close()


@app.before_request
def load_user_and_check_csrf():
    g.user = None
    user_id = session.get('uid')
    if user_id:
        g.user = get_db().execute(
            'SELECT * FROM users WHERE id = ? AND active = 1', (user_id,)
        ).fetchone()

    if request.method == 'POST':
        sent = request.form.get('_csrf', '')
        expected = session.get('csrf', '')
        if not expected or not hmac.compare_digest(sent, expected):
            abort(400, 'Invalid or missing CSRF token.')

    if g.user is None and request.endpoint not in ('login', 'static'):
        return redirect(url_for('login'))


def csrf_token():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_hex(16)
    return session['csrf']


def user_level():
    return ROLE_LEVEL[g.user['role']]


def is_staff():
    return user_level() >= ROLE_LEVEL['technician']


def can_write_entity(entity):
    needed = 'technician' if entity.key == 'ticket' else entity.min_role
    return user_level() >= ROLE_LEVEL[needed]


def check_access(entity, write=False):
    needed = entity.min_role
    if entity.key == 'ticket' and write:
        needed = 'technician'
    if user_level() < ROLE_LEVEL[needed]:
        abort(403)


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
def error_page(error):
    return render_template('error.html', error=error), error.code


# --------------------------------------------------------------------------
# Query helpers
# --------------------------------------------------------------------------

def select_sql(entity):
    """SELECT with a LEFT JOIN per foreign key, exposing <field>__label."""
    joins, columns = [], []
    for field in entity.fields:
        if field.type != 'fk':
            continue
        table, label, _where = fk_target(field.fk)
        alias = 'j_' + field.name
        joins.append(f'LEFT JOIN {table} {alias} ON {alias}.id = t.{field.name}')
        columns.append(f'{label.format(a=alias)} AS {field.name}__label')
    select = ', '.join(['t.*'] + columns)
    return f'SELECT {select} FROM {entity.table} t ' + ' '.join(joins)


def fixed_where(entity):
    clauses = [f't.{col} = ?' for col in entity.where]
    return clauses, list(entity.where.values())


def fk_options(spec, exclude_id=None):
    table, label, where = fk_target(spec)
    sql = f'SELECT a.id, {label.format(a="a")} AS label FROM {table} a'
    if where:
        sql += ' WHERE ' + where.format(a='a')
    sql += ' ORDER BY label COLLATE NOCASE'
    return [
        (row['id'], row['label']) for row in get_db().execute(sql)
        if row['id'] != exclude_id
    ]


def fk_label(spec, value):
    if value in (None, ''):
        return ''
    table, label, _where = fk_target(spec)
    row = get_db().execute(
        f'SELECT {label.format(a="a")} AS label FROM {table} a WHERE a.id = ?',
        (value,),
    ).fetchone()
    return row['label'] if row else f'#{value}'


def choice_label(field, value):
    for key, text in field.choices or []:
        if str(key) == str(value):
            return text
    return ''


def column_label(entity, name):
    field = entity.by_name.get(name)
    return field.label if field else LIST_LABELS.get(name, name)


def cell(entity, row, name):
    """Human readable value of one column of a row."""
    field = entity.by_name.get(name)
    value = row[name]
    if field is None or value is None or value == '':
        return '' if value is None else value
    if field.type == 'fk':
        return row[name + '__label'] or ''
    if field.type == 'choice':
        return choice_label(field, value)
    if field.type == 'password':
        return ''
    return value


FK_LINKS = {
    'users': 'user', 'groups': 'group', 'suppliers': 'supplier',
    'software': 'software', 'computers': 'computer',
}


def cell_url(entity, row, name):
    field = entity.by_name.get(name)
    if field is None or field.type != 'fk' or not row[name]:
        return None
    key = FK_LINKS.get(field.fk)
    if key is None or ROLE_LEVEL[ENTITIES[key].min_role] > user_level():
        return None
    return url_for('show_item', entity=key, item_id=row[name])


def record_title(entity, row):
    return row[entity.title_field] or f'#{row["id"]}'


@app.context_processor
def template_globals():
    menu = []
    if g.get('user'):
        for group in GROUPS:
            items = [
                e for e in ENTITIES.values()
                if e.group == group and ROLE_LEVEL[e.min_role] <= user_level()
            ]
            if items:
                menu.append((group, items))
    return dict(
        csrf_token=csrf_token, menu=menu, cell=cell, cell_url=cell_url,
        column_label=column_label, choice_label=choice_label,
        record_title=record_title, ticket_entity=ENTITIES['ticket'], TICKET_STATUSES=TICKET_STATUSES, LEVELS=LEVELS,
        staff=bool(g.get('user')) and is_staff(),
        can_write=lambda e: g.get('user') is not None and can_write_entity(e),
    )


# --------------------------------------------------------------------------
# Login / account
# --------------------------------------------------------------------------

# Failed logins per (address, login), kept in memory: five misses lock that pair for 15 minutes.
FAILED_LOGINS = {}
MAX_FAILED_LOGINS = 5
LOGIN_LOCK_SECONDS = 900


def recent_failures(key):
    cutoff = time.time() - LOGIN_LOCK_SECONDS
    FAILED_LOGINS[key] = [t for t in FAILED_LOGINS.get(key, []) if t > cutoff]
    if not FAILED_LOGINS[key]:
        del FAILED_LOGINS[key]
        return 0
    return len(FAILED_LOGINS[key])


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        name = request.form.get('login', '').strip()
        key = (request.remote_addr, name.lower())
        if recent_failures(key) >= MAX_FAILED_LOGINS:
            flash('Too many failed attempts. Try again in 15 minutes.', 'error')
            return render_template('login.html'), 429
        user = get_db().execute(
            'SELECT * FROM users WHERE login = ? AND active = 1', (name,),
        ).fetchone()
        if user and user['password'] and check_password_hash(
                user['password'], request.form.get('password', '')):
            FAILED_LOGINS.pop(key, None)
            session.clear()
            session['uid'] = user['id']
            return redirect(url_for('dashboard'))
        FAILED_LOGINS.setdefault(key, []).append(time.time())
        flash('Incorrect login or password.', 'error')
    return render_template('login.html')


@app.route('/logout', methods=['POST'])
def logout():
    session.clear()
    return redirect(url_for('login'))


@app.route('/account', methods=['GET', 'POST'])
def account():
    if request.method == 'POST':
        current = request.form.get('current', '')
        new = request.form.get('new', '')
        if not check_password_hash(g.user['password'], current):
            flash('Current password is incorrect.', 'error')
        elif len(new) < 4:
            flash('New password must be at least 4 characters.', 'error')
        else:
            conn = get_db()
            conn.execute(
                'UPDATE users SET password = ? WHERE id = ?',
                (generate_password_hash(new), g.user['id']),
            )
            conn.commit()
            flash('Password changed.', 'success')
            return redirect(url_for('account'))
    return render_template('account.html')


# --------------------------------------------------------------------------
# Dashboard and global search
# --------------------------------------------------------------------------

@app.route('/')
def dashboard():
    conn = get_db()
    data = {}

    ticket_where, ticket_params = '', []
    if not is_staff():
        ticket_where, ticket_params = ' WHERE requester_id = ?', [g.user['id']]

    counts = {
        row['status']: row['n'] for row in conn.execute(
            f'SELECT status, COUNT(*) AS n FROM tickets{ticket_where} GROUP BY status',
            ticket_params,
        )
    }
    data['ticket_counts'] = [(num, name, counts.get(num, 0)) for num, name in TICKET_STATUSES]

    data['recent_tickets'] = conn.execute(
        'SELECT id, title, status, priority, date_added FROM tickets'
        + (ticket_where + ' AND' if ticket_where else ' WHERE')
        + f' status IN {OPEN_STATUSES} ORDER BY priority DESC, id DESC LIMIT 8',
        ticket_params,
    ).fetchall()

    if is_staff():
        data['asset_counts'] = [
            (e, conn.execute(
                'SELECT COUNT(*) FROM assets WHERE itemtype = ?', (e.key,)
            ).fetchone()[0])
            for e in ENTITIES.values() if e.group == 'Assets'
        ]
        data['by_state'] = conn.execute(
            "SELECT COALESCE(d.name, 'No status') AS name, COUNT(*) AS n "
            "FROM assets a LEFT JOIN dropdowns d ON d.id = a.state_id "
            "WHERE a.itemtype = 'computer' GROUP BY d.name ORDER BY n DESC"
        ).fetchall()
        data['warranties'] = conn.execute(
            "SELECT id, itemtype, name, serial, warranty_end FROM assets "
            "WHERE warranty_end BETWEEN date('now', 'localtime') AND date('now', 'localtime', '+90 days') "
            "ORDER BY warranty_end LIMIT 8"
        ).fetchall()
        data['licenses'] = conn.execute(
            "SELECT id, name, expire_date FROM licenses "
            "WHERE expire_date BETWEEN date('now', 'localtime') AND date('now', 'localtime', '+90 days') "
            "ORDER BY expire_date LIMIT 8"
        ).fetchall()
    return render_template('dashboard.html', **data)


@app.route('/search')
def search():
    q = request.args.get('q', '').strip()
    results = []
    if q:
        conn = get_db()
        like = f'%{q}%'
        for entity in ENTITIES.values():
            if ROLE_LEVEL[entity.min_role] > user_level():
                continue
            clauses, params = fixed_where(entity)
            if entity.key == 'ticket' and not is_staff():
                clauses.append('t.requester_id = ?')
                params.append(g.user['id'])
            clauses.append('(' + ' OR '.join(f't.{f} LIKE ?' for f in entity.search_fields) + ')')
            params += [like] * len(entity.search_fields)
            rows = conn.execute(
                f'SELECT t.id, t.{entity.title_field} AS title FROM {entity.table} t '
                f'WHERE {" AND ".join(clauses)} LIMIT 10', params,
            ).fetchall()
            if rows:
                results.append((entity, rows))
    return render_template('search.html', q=q, results=results)


# --------------------------------------------------------------------------
# Generic list / detail / create / edit / delete
# --------------------------------------------------------------------------

def list_columns(entity, detailed):
    if detailed:
        names = [f.name for f in entity.fields if f.type != 'password']
        return names + ['date_added'] if entity.table == 'tickets' else names
    return entity.list_fields


@app.route('/<entity:entity>')
def list_items(entity):
    check_access(entity)
    conn = get_db()

    q = request.args.get('q', '').strip()
    clauses, params = fixed_where(entity)

    if entity.key == 'ticket':
        if not is_staff():
            clauses.append('t.requester_id = ?')
            params.append(g.user['id'])
        status = request.args.get('status', '')
        if status == 'open':
            clauses.append(f't.status IN {OPEN_STATUSES}')
        elif status.isdigit():
            clauses.append('t.status = ?')
            params.append(int(status))

    filter_values = {}
    for name in entity.filters:
        value = request.args.get(name, '')
        filter_values[name] = value
        if not value.isdigit():
            continue
        if name == 'location_id':
            ids = db.subtree_ids(conn, int(value))
            clauses.append(f't.location_id IN ({",".join("?" * len(ids))})')
            params += ids
        else:
            clauses.append(f't.{name} = ?')
            params.append(int(value))

    if q:
        clauses.append('(' + ' OR '.join(f't.{f} LIKE ?' for f in entity.search_fields) + ')')
        params += [f'%{q}%'] * len(entity.search_fields)

    where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
    view = 'detailed' if request.args.get('view') == 'detailed' else 'general'
    columns = list_columns(entity, view == 'detailed')

    sort = request.args.get('sort', '')
    direction = 'DESC' if request.args.get('dir') == 'desc' else 'ASC'
    order = entity.sort
    if sort in columns:
        field = entity.by_name.get(sort)
        if field is not None and field.type == 'fk':
            order = f'{sort}__label COLLATE NOCASE {direction}'
        else:
            order = f't.{sort} COLLATE NOCASE {direction}'

    base = select_sql(entity) + where
    total = conn.execute(f'SELECT COUNT(*) FROM ({base})', params).fetchone()[0]

    if request.args.get('export') == 'csv':
        return export_csv(entity, conn.execute(f'{base} ORDER BY {order}', params).fetchall())

    pages = max(1, -(-total // PER_PAGE))
    page = min(max(request.args.get('page', 1, type=int), 1), pages)
    rows = conn.execute(
        f'{base} ORDER BY {order} LIMIT ? OFFSET ?',
        params + [PER_PAGE, (page - 1) * PER_PAGE],
    ).fetchall()

    return render_template(
        'list.html', entity=entity, rows=rows, columns=columns, total=total,
        page=page, pages=pages, q=q, view=view, sort=sort, direction=direction,
        filter_values=filter_values,
        filter_options={n: fk_options(entity.by_name[n].fk) for n in entity.filters},
        bulk_options=({n: fk_options(entity.by_name[n].fk) for n in BULK_FIELDS}
                      if entity.table == 'assets' and can_write_entity(entity) else None),
        status=request.args.get('status', ''),
        args={k: v for k, v in request.args.items() if k not in ('page', 'export')},
    )


def export_csv(entity, rows):
    names = [f.name for f in entity.fields if f.type != 'password']
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([column_label(entity, n) for n in names])
    for row in rows:
        writer.writerow([cell(entity, row, n) for n in names])
    return Response(
        out.getvalue(), mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename={entity.key}.csv'},
    )


def find_row(entity, item_id):
    clauses, params = fixed_where(entity)
    clauses.append('t.id = ?')
    return get_db().execute(
        select_sql(entity) + ' WHERE ' + ' AND '.join(clauses), params + [item_id]
    ).fetchone()


def load_row(entity, item_id):
    row = find_row(entity, item_id)
    if row is None:
        abort(404)
    if entity.key == 'ticket' and not is_staff() and row['requester_id'] != g.user['id']:
        abort(404)
    return row


def related_items(entity, row):
    """Small cross-reference lists shown under a record."""
    conn = get_db()
    blocks = []
    if entity.table == 'assets':
        children = conn.execute(
            'SELECT id, itemtype, name, serial FROM assets WHERE parent_id = ? ORDER BY itemtype, name',
            (row['id'],),
        ).fetchall()
        blocks.append((
            'Connected items',
            [(url_for('show_item', entity=c['itemtype'], item_id=c['id']),
              c['name'], f"{ENTITIES[c['itemtype']].label} · {c['serial'] or 'no serial'}")
             for c in children],
        ))
    if entity.table == 'assets' or entity.key == 'user':
        column = 'asset_id' if entity.table == 'assets' else 'requester_id'
        tickets = conn.execute(
            f'SELECT id, title, status FROM tickets WHERE {column} = ? ORDER BY id DESC LIMIT 20',
            (row['id'],),
        ).fetchall()
        blocks.append((
            'Tickets',
            [(url_for('show_item', entity='ticket', item_id=t['id']), t['title'],
              choice_label(ENTITIES['ticket'].by_name['status'], t['status']))
             for t in tickets],
        ))
    if entity.key == 'user':
        owned = conn.execute(
            'SELECT id, itemtype, name FROM assets WHERE user_id = ? ORDER BY name LIMIT 50',
            (row['id'],),
        ).fetchall()
        blocks.append((
            'Assigned items',
            [(url_for('show_item', entity=a['itemtype'], item_id=a['id']), a['name'],
              ENTITIES[a['itemtype']].label) for a in owned],
        ))
    if entity.key == 'purchase_order':
        received = conn.execute(
            'SELECT id, itemtype, name, serial FROM assets WHERE po_number = ? '
            'ORDER BY id DESC LIMIT 100', (row['number'],),
        ).fetchall()
        blocks.append((
            'Received items',
            [(url_for('show_item', entity=a['itemtype'], item_id=a['id']), a['name'],
              ENTITIES[a['itemtype']].label) for a in received],
        ))
    if entity.key == 'software':
        licenses = conn.execute(
            'SELECT id, name, expire_date FROM licenses WHERE software_id = ? ORDER BY name',
            (row['id'],),
        ).fetchall()
        blocks.append((
            'Licenses',
            [(url_for('show_item', entity='license', item_id=l['id']), l['name'],
              l['expire_date'] or 'no expiry') for l in licenses],
        ))
    return blocks


@app.route('/<entity:entity>/<int:item_id>')
def show_item(entity, item_id):
    check_access(entity)
    conn = get_db()
    row = load_row(entity, item_id)

    history = conn.execute(
        "SELECT l.*, COALESCE(u.login, 'system') AS who FROM logs l "
        'LEFT JOIN users u ON u.id = l.user_id '
        'WHERE l.entity = ? AND l.item_id = ? ORDER BY l.id DESC LIMIT 100',
        (entity.key, item_id),
    ).fetchall() if is_staff() else []

    followups = []
    if entity.key == 'ticket':
        followups = conn.execute(
            "SELECT f.*, COALESCE(u.login, 'unknown') AS who FROM ticket_followups f "
            'LEFT JOIN users u ON u.id = f.user_id WHERE f.ticket_id = ? ORDER BY f.id',
            (item_id,),
        ).fetchall()

    return render_template(
        'detail.html', entity=entity, row=row, history=history,
        followups=followups, related=related_items(entity, row),
        **detail_extras(entity, row),
    )


def detail_extras(entity, row):
    """Extra data for the workflow cards on some detail pages."""
    conn = get_db()
    extra = {}
    if entity.table == 'assets':
        extra['assignments'] = conn.execute(
            'SELECT a.*, COALESCE(' + fk_target('users')[1].format(a='u') + ", '(deleted user)') AS who, "
            "COALESCE(b.login, '') AS by_login FROM assignments a "
            'LEFT JOIN users u ON u.id = a.user_id LEFT JOIN users b ON b.id = a.by_user_id '
            'WHERE a.asset_id = ? ORDER BY a.id DESC', (row['id'],),
        ).fetchall()
        extra['user_options'] = fk_options('users')
        extra['finance'] = book_value(row)
    elif entity.key == 'purchase_order':
        lines = conn.execute(
            'SELECT * FROM po_lines WHERE po_id = ? ORDER BY id', (row['id'],)
        ).fetchall()
        extra['lines'] = lines
        extra['po_total'] = sum(l['quantity'] * (l['unit_cost'] or 0) for l in lines)
        extra['asset_types'] = [e for e in ENTITIES.values() if e.table == 'assets']
    elif entity.key == 'audit':
        extra['report'] = audit_report(conn, row)
    return extra


def book_value(row):
    """Straight-line depreciation to zero over the depreciation period."""
    cost, bought, months = row['purchase_cost'], row['purchase_date'], row['depreciation_months']
    if not cost or not bought or not months:
        return None
    try:
        start = date.fromisoformat(bought)
    except ValueError:
        return None
    elapsed = max((date.today() - start).days / 30.4375, 0)
    ratio = min(elapsed / months, 1)
    return {
        'cost': cost, 'ratio': ratio,
        'value': round(cost * (1 - ratio), 2), 'accumulated': round(cost * ratio, 2),
    }


def state_name(state_id):
    if not state_id:
        return None
    row = get_db().execute('SELECT name FROM dropdowns WHERE id = ?', (state_id,)).fetchone()
    return row['name'] if row else None


def lifecycle_error(entity, old_state_id, merged):
    """Check a status change against the lifecycle rules. `merged` is the record as it will be."""
    if entity.table != 'assets':
        return None
    new_id = merged.get('state_id')
    if new_id == old_state_id:
        return None
    old, new = state_name(old_state_id), state_name(new_id)
    allowed = LIFECYCLE.get(old)
    if old and new and allowed is not None and new not in allowed:
        return (f'Status cannot change from {old} to {new}. '
                f'Allowed: {", ".join(allowed) or "none"}.')
    if new == 'Disposed' and not (
            merged.get('disposal_date') and merged.get('disposal_method')
            and merged.get('data_wiped') == 1):
        return 'Disposed items need a disposal date, a disposal method and data wiped = Yes.'
    return None


def record_assignment(conn, asset_id, user_id, note=None):
    """Close the open assignment of an asset and, if given, open a new one."""
    conn.execute(
        "UPDATE assignments SET returned_at = datetime('now') "
        'WHERE asset_id = ? AND returned_at IS NULL', (asset_id,),
    )
    if user_id:
        conn.execute(
            'INSERT INTO assignments (asset_id, user_id, by_user_id, note) VALUES (?, ?, ?, ?)',
            (asset_id, user_id, g.user['id'], note),
        )


def collect(entity, form, existing):
    """Validate a submitted form. Returns (values, errors)."""
    values, errors = {}, []
    for field in entity.editable_fields:
        if field.staff_only and not is_staff():
            continue
        raw = (form.get(field.name) or '').strip()
        value = None

        if field.type == 'password':
            if raw:
                value = generate_password_hash(raw)
            elif existing is not None:
                continue
        elif raw and field.type == 'choice':
            match = [k for k, _ in field.choices if str(k) == raw]
            if match:
                value = match[0]
            else:
                errors.append(f'{field.label}: invalid choice.')
        elif raw and field.type == 'fk':
            value = int(raw) if raw.isdigit() else None
        elif raw and field.type == 'number':
            try:
                value = float(raw)
            except ValueError:
                errors.append(f'{field.label} must be a number.')
        elif raw and field.type == 'date':
            try:
                value = date.fromisoformat(raw).isoformat()
            except ValueError:
                errors.append(f'{field.label} must be a valid date.')
        elif raw:
            value = raw

        if value is None and field.required:
            errors.append(f'{field.label} is required.')
        values[field.name] = value
    return values, errors


def finalize(entity, values, existing):
    """Server-side derived values (ticket priority, dates, defaults)."""
    merged = dict(existing) if existing else {}
    merged.update(values)

    if existing is None:
        for field in entity.editable_fields:
            if values.get(field.name) is None and field.default is not None:
                values[field.name] = field.default
        merged.update(values)

    if entity.key == 'ticket':
        urgency = int(merged.get('urgency') or 3)
        impact = int(merged.get('impact') or 3)
        values['priority'] = (urgency + impact + 1) // 2

        if existing is None and not merged.get('requester_id'):
            values['requester_id'] = g.user['id']
        status = int(merged.get('status') or 1)
        if merged.get('assignee_id') and status == 1:
            status = values['status'] = 2
        if status in (4, 5):
            if not merged.get('date_solved'):
                values['date_solved'] = date.today().isoformat()
        else:
            values['date_solved'] = None
    return values


def describe_changes(entity, existing, values):
    changes = []
    for name, new in values.items():
        field = entity.by_name.get(name)
        if field is None:
            continue
        old = existing[name]
        if field.type == 'password':
            changes.append('Password changed')
            continue
        if str(old if old is not None else '') == str(new if new is not None else ''):
            continue
        if field.type == 'fk':
            old_text, new_text = fk_label(field.fk, old), fk_label(field.fk, new)
        elif field.type == 'choice':
            old_text, new_text = choice_label(field, old), choice_label(field, new)
        else:
            old_text, new_text = old or '', new or ''
        changes.append(f'{field.label}: {old_text or "(empty)"} → {new_text or "(empty)"}')
    return '\n'.join(changes)


def form_context(entity, item, existing_id=None):
    options = {
        f.name: fk_options(f.fk, exclude_id=existing_id if f.fk == 'dd:' + entity.key else None)
        for f in entity.editable_fields if f.type == 'fk'
    }
    return dict(entity=entity, item=item, existing_id=existing_id, options=options)


@app.route('/<entity:entity>/new', methods=['GET', 'POST'])
def create_item(entity):
    check_access(entity, write=entity.key != 'ticket')
    conn = get_db()

    if request.method == 'POST':
        values, errors = collect(entity, request.form, None)
        problem = lifecycle_error(entity, None, values)
        if problem:
            errors.append(problem)
        if not errors:
            values = finalize(entity, values, None)
            try:
                columns = list(entity.where) + list(values)
                cursor = conn.execute(
                    f'INSERT INTO {entity.table} ({", ".join(columns)}) '
                    f'VALUES ({", ".join("?" * len(columns))})',
                    list(entity.where.values()) + list(values.values()),
                )
            except sqlite3.IntegrityError:
                conn.rollback()
                errors.append(unique_message(entity))
        if errors:
            for message in errors:
                flash(message, 'error')
            return render_template('form.html', **form_context(entity, values))

        if entity.table == 'dropdowns':
            db.rebuild_completenames(conn, entity.key)
        if entity.table == 'assets' and values.get('user_id'):
            record_assignment(conn, cursor.lastrowid, values['user_id'], 'Assigned on creation')
        db.write_log(conn, entity.key, cursor.lastrowid, g.user['id'], 'created')
        conn.commit()
        flash(f'{entity.label} created.', 'success')
        return redirect(url_for('show_item', entity=entity, item_id=cursor.lastrowid))

    item = {f.name: f.default for f in entity.editable_fields}
    for field in entity.editable_fields:
        if field.name in request.args and not (field.staff_only and not is_staff()):
            item[field.name] = request.args[field.name]
    if entity.key == 'ticket':
        item['requester_id'] = g.user['id']
    return render_template('form.html', **form_context(entity, item))


def unique_message(entity):
    if entity.table == 'users':
        return 'That login is already in use.'
    if entity.table == 'purchase_orders':
        return 'That order number already exists.'
    return 'A computer with that serial number already exists.'


@app.route('/<entity:entity>/<int:item_id>/edit', methods=['GET', 'POST'])
def edit_item(entity, item_id):
    check_access(entity, write=True)
    conn = get_db()
    existing = load_row(entity, item_id)

    if request.method == 'POST':
        values, errors = collect(entity, request.form, existing)
        problem = lifecycle_error(entity, existing['state_id'] if 'state_id' in existing.keys() else None,
                                  {**dict(existing), **values})
        if problem:
            errors.append(problem)
        if not errors:
            values = finalize(entity, values, existing)
            try:
                sets = ', '.join(f'{name} = ?' for name in values)
                conn.execute(
                    f"UPDATE {entity.table} SET {sets}, date_mod = datetime('now') WHERE id = ?",
                    list(values.values()) + [item_id],
                )
            except sqlite3.IntegrityError:
                conn.rollback()
                errors.append(unique_message(entity))
        if errors:
            for message in errors:
                flash(message, 'error')
            return render_template(
                'form.html', **form_context(entity, {**dict(existing), **values}, item_id)
            )

        if entity.table == 'dropdowns':
            db.rebuild_completenames(conn, entity.key)
        if entity.table == 'assets' and values.get('user_id') != existing['user_id']:
            record_assignment(conn, item_id, values.get('user_id'), 'Changed in edit form')
        changes = describe_changes(entity, existing, values)
        if changes:
            db.write_log(conn, entity.key, item_id, g.user['id'], 'updated', changes)
        conn.commit()
        flash(f'{entity.label} updated.', 'success')
        return redirect(url_for('show_item', entity=entity, item_id=item_id))

    return render_template('form.html', **form_context(entity, existing, item_id))


def referencing_specs(entity):
    if entity.table == 'dropdowns':
        return ['dd:' + entity.key]
    if entity.table == 'assets':
        return ['assets'] + (['computers'] if entity.key == 'computer' else [])
    return {'users': ['users'], 'usergroups': ['groups'], 'suppliers': ['suppliers'],
            'software': ['software']}.get(entity.table, [])


@app.route('/<entity:entity>/<int:item_id>/delete', methods=['POST'])
def delete_item(entity, item_id):
    check_access(entity, write=True)
    conn = get_db()
    row = load_row(entity, item_id)

    if entity.table == 'users' and item_id == g.user['id']:
        flash('You cannot delete your own account.', 'error')
        return redirect(url_for('show_item', entity=entity, item_id=item_id))

    remove_record(conn, entity, item_id)
    conn.commit()
    flash(f'{entity.label} "{record_title(entity, row)}" deleted.', 'success')
    return redirect(url_for('list_items', entity=entity))


def remove_record(conn, entity, item_id):
    """Delete a record and clear every reference to it. The caller commits."""
    specs = referencing_specs(entity)
    seen = set()
    for other in ENTITIES.values():
        for field in other.fields:
            if field.type == 'fk' and field.fk in specs and (other.table, field.name) not in seen:
                seen.add((other.table, field.name))
                conn.execute(
                    f'UPDATE {other.table} SET {field.name} = NULL WHERE {field.name} = ?',
                    (item_id,),
                )

    conn.execute(f'DELETE FROM {entity.table} WHERE id = ?', (item_id,))
    conn.execute('DELETE FROM logs WHERE entity = ? AND item_id = ?', (entity.key, item_id))
    if entity.table == 'dropdowns':
        db.rebuild_completenames(conn, entity.key)


# --------------------------------------------------------------------------
# Tickets: follow-ups and solutions
# --------------------------------------------------------------------------

@app.route('/ticket/<int:item_id>/followup', methods=['POST'])
def add_followup(item_id):
    entity = ENTITIES['ticket']
    check_access(entity)
    conn = get_db()
    ticket = load_row(entity, item_id)

    content = request.form.get('content', '').strip()
    if ticket['status'] == 5:
        flash('This ticket is closed.', 'error')
    elif not content:
        flash('Follow-up text is required.', 'error')
    else:
        is_solution = is_staff() and request.form.get('is_solution') == 'on'
        conn.execute(
            'INSERT INTO ticket_followups (ticket_id, user_id, content, is_solution) '
            'VALUES (?, ?, ?, ?)',
            (item_id, g.user['id'], content, int(is_solution)),
        )
        new_status = request.form.get('status', '')
        if is_solution:
            new_status = '4'
        if is_staff() and new_status.isdigit() and int(new_status) != ticket['status']:
            status = int(new_status)
            conn.execute(
                'UPDATE tickets SET status = ?, date_solved = ?, '
                "date_mod = datetime('now') WHERE id = ?",
                (status, date.today().isoformat() if status in (4, 5) else None, item_id),
            )
            db.write_log(
                conn, 'ticket', item_id, g.user['id'], 'updated',
                f'Status: {choice_label(entity.by_name["status"], ticket["status"])} → '
                f'{choice_label(entity.by_name["status"], status)}',
            )
        db.write_log(conn, 'ticket', item_id, g.user['id'], 'followup added')
        conn.commit()
        flash('Follow-up added.', 'success')
    return redirect(url_for('show_item', entity=entity, item_id=item_id))


# --------------------------------------------------------------------------
# Asset workflows: check-out / check-in, bulk edit, CSV import
# --------------------------------------------------------------------------

def require_assets(entity):
    if entity.table != 'assets':
        abort(404)


@app.route('/<entity:entity>/<int:item_id>/checkout', methods=['POST'])
def checkout_item(entity, item_id):
    check_access(entity, write=True)
    require_assets(entity)
    conn = get_db()
    row = load_row(entity, item_id)

    raw = request.form.get('user_id', '')
    who = fk_label('users', int(raw)) if raw.isdigit() else ''
    if not who:
        flash('Choose a user.', 'error')
        return redirect(url_for('show_item', entity=entity, item_id=item_id))

    deployed = db.get_or_create_dropdown(conn, 'state', 'Deployed')
    problem = lifecycle_error(entity, row['state_id'], {**dict(row), 'state_id': deployed})
    if problem:
        flash(problem, 'error')
        return redirect(url_for('show_item', entity=entity, item_id=item_id))

    conn.execute(
        "UPDATE assets SET user_id = ?, state_id = ?, "
        "date_deployed = COALESCE(NULLIF(date_deployed, ''), ?), date_returned = NULL, "
        "date_mod = datetime('now') WHERE id = ?",
        (int(raw), deployed, date.today().isoformat(), item_id),
    )
    record_assignment(conn, item_id, int(raw), request.form.get('note', '').strip() or None)
    db.write_log(conn, entity.key, item_id, g.user['id'], 'checked out', f'Checked out to {who}')
    conn.commit()
    flash(f'Checked out to {who}.', 'success')
    return redirect(url_for('show_item', entity=entity, item_id=item_id))


@app.route('/<entity:entity>/<int:item_id>/checkin', methods=['POST'])
def checkin_item(entity, item_id):
    check_access(entity, write=True)
    require_assets(entity)
    conn = get_db()
    row = load_row(entity, item_id)

    if not row['user_id']:
        flash('This item is not checked out.', 'error')
        return redirect(url_for('show_item', entity=entity, item_id=item_id))

    # Back to stock, unless the lifecycle rules do not allow it from this status.
    stock = db.get_or_create_dropdown(conn, 'state', 'Storage')
    if lifecycle_error(entity, row['state_id'], {**dict(row), 'state_id': stock}):
        stock = row['state_id']

    conn.execute(
        "UPDATE assets SET user_id = NULL, state_id = ?, date_returned = ?, "
        "date_mod = datetime('now') WHERE id = ?",
        (stock, date.today().isoformat(), item_id),
    )
    record_assignment(conn, item_id, None)
    db.write_log(conn, entity.key, item_id, g.user['id'], 'checked in',
                 f'Returned by {row["user_id__label"]}')
    conn.commit()
    flash('Checked in.', 'success')
    return redirect(url_for('show_item', entity=entity, item_id=item_id))


@app.route('/<entity:entity>/bulk', methods=['POST'])
def bulk_action(entity):
    check_access(entity, write=True)
    require_assets(entity)
    conn = get_db()

    back = request.form.get('next', '')
    if not back.startswith('/') or back.startswith('//'):
        back = url_for('list_items', entity=entity)

    ids = [int(i) for i in request.form.getlist('ids') if i.isdigit()]
    action = request.form.get('action', '')
    if not ids:
        flash('Select at least one item.', 'error')
        return redirect(back)

    if action == 'labels':
        return labels_page(conn, ids)

    done, failed = 0, []
    for item_id in ids:
        row = find_row(entity, item_id)
        if row is None:
            continue
        if action == 'delete':
            remove_record(conn, entity, item_id)
        elif action in BULK_FIELDS:
            raw = request.form.get('value', '')
            new = int(raw) if raw.isdigit() else None
            if action == 'state_id':
                problem = lifecycle_error(entity, row['state_id'], {**dict(row), 'state_id': new})
                if problem:
                    failed.append(f'{row["name"]}: {problem}')
                    continue
            conn.execute(
                f"UPDATE assets SET {action} = ?, date_mod = datetime('now') WHERE id = ?",
                (new, item_id),
            )
            changes = describe_changes(entity, row, {action: new})
            if changes:
                db.write_log(conn, entity.key, item_id, g.user['id'], 'updated', changes)
        else:
            flash('Choose an action.', 'error')
            return redirect(back)
        done += 1
    conn.commit()

    if done:
        flash(f'{"Deleted" if action == "delete" else "Updated"} {done} item(s).', 'success')
    for message in failed[:5]:
        flash(message, 'error')
    if len(failed) > 5:
        flash(f'...and {len(failed) - 5} more items could not be changed.', 'error')
    return redirect(back)


def resolve_fk(conn, spec, text):
    """Find (or create, for simple lists) the record a CSV cell refers to."""
    if spec.startswith('dd:'):
        kind = spec[3:]
        parts = text.split('>') if kind in HIERARCHICAL_KINDS else [text]
        found = None
        for part in parts:
            if part.strip():
                found = db.get_or_create_dropdown(conn, kind, part.strip(), found)
        return found
    if spec in ('users', 'groups', 'suppliers'):
        table, column = {'users': ('users', 'login'), 'groups': ('usergroups', 'name'),
                         'suppliers': ('suppliers', 'name')}[spec]
        row = conn.execute(
            f'SELECT id FROM {table} WHERE {column} = ? COLLATE NOCASE', (text,)
        ).fetchone()
        if row:
            return row['id']
        if spec == 'users':
            # No password: can be assigned items but cannot log in.
            return conn.execute(
                "INSERT INTO users (login, role, active) VALUES (?, 'self-service', 1)", (text,)
            ).lastrowid
        return conn.execute(f'INSERT INTO {table} (name) VALUES (?)', (text,)).lastrowid
    if spec == 'computers':
        row = conn.execute(
            "SELECT id FROM assets WHERE itemtype = 'computer' "
            'AND (name = ? COLLATE NOCASE OR serial = ? COLLATE NOCASE)', (text, text),
        ).fetchone()
        return row['id'] if row else None
    return None


def run_import(conn, entity, data_rows, mapping, commit):
    """
    Create assets from CSV rows. `mapping` is {column index: field name}.
    Nothing is kept unless `commit` is true, so the same code serves as a dry run.
    """
    result = {'created': 0, 'duplicates': 0, 'errors': 0, 'messages': []}

    def note(line, kind, text):
        if len(result['messages']) < 200:
            result['messages'].append((line, kind, text))

    conn.execute('SAVEPOINT import_rows')
    for line, record in enumerate(data_rows, start=2):
        data = {}
        for index, name in mapping.items():
            text = record[index].strip() if index < len(record) else ''
            data[name] = '' if text.lower() == '#n/a' else text
        if not any(data.values()):
            continue
        if not data.get('name') and data.get('serial'):
            data['name'] = data['serial']

        unresolved = None
        for name, text in list(data.items()):
            field = entity.by_name[name]
            if field.type == 'fk' and text:
                found = resolve_fk(conn, field.fk, text)
                if found is None:
                    unresolved = f'{field.label} "{text}" was not found'
                    break
                data[name] = str(found)
        if unresolved:
            result['errors'] += 1
            note(line, 'error', unresolved)
            continue

        values, errors = collect(entity, data, None)
        problem = lifecycle_error(entity, None, values)
        if problem:
            errors.append(problem)
        if errors:
            result['errors'] += 1
            note(line, 'error', ' '.join(errors))
            continue

        duplicate = None
        if values.get('serial'):
            duplicate = conn.execute(
                'SELECT id FROM assets WHERE itemtype = ? AND serial = ? COLLATE NOCASE',
                (entity.key, values['serial']),
            ).fetchone()
        if not duplicate and values.get('mac'):
            duplicate = conn.execute(
                'SELECT id FROM assets WHERE mac = ? COLLATE NOCASE', (values['mac'],)
            ).fetchone()
        if duplicate:
            result['duplicates'] += 1
            note(line, 'duplicate', f'{values["name"]} matches existing item #{duplicate["id"]}')
            continue

        values = finalize(entity, values, None)
        columns = list(entity.where) + list(values)
        try:
            new_id = conn.execute(
                f'INSERT INTO assets ({", ".join(columns)}) VALUES ({", ".join("?" * len(columns))})',
                list(entity.where.values()) + list(values.values()),
            ).lastrowid
        except sqlite3.IntegrityError:
            result['errors'] += 1
            note(line, 'error', 'Violates a uniqueness rule.')
            continue
        if values.get('user_id'):
            record_assignment(conn, new_id, values['user_id'], 'Assigned on import')
        db.write_log(conn, entity.key, new_id, g.user['id'], 'created', 'Imported from CSV')
        result['created'] += 1

    if commit:
        conn.execute('RELEASE import_rows')
        conn.commit()
    else:
        conn.execute('ROLLBACK TO import_rows')
        conn.execute('RELEASE import_rows')
    return result


def remove_old_imports(max_age=86400):
    """Uploads that were never imported or cancelled are deleted after a day."""
    folder = tempfile.gettempdir()
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if re.fullmatch(r'itam_import_[0-9a-f]{32}\.csv', name) \
                and time.time() - os.path.getmtime(path) > max_age:
            try:
                os.remove(path)
            except OSError:
                pass


def import_path(token):
    if not re.fullmatch(r'[0-9a-f]{32}', token):
        abort(404)
    return os.path.join(tempfile.gettempdir(), f'itam_import_{token}.csv')


def guess_mapping(header, targets):
    """Match CSV headers to fields by name or label, ignoring case and punctuation."""
    def norm(text):
        return re.sub(r'[^a-z0-9]', '', text.lower())

    by_key = {}
    for field in targets:
        by_key.setdefault(norm(field.name), field.name)
        by_key.setdefault(norm(field.label), field.name)
    mapping, used = {}, set()
    for index, title in enumerate(header):
        name = by_key.get(norm(title))
        if name and name not in used:
            mapping[index] = name
            used.add(name)
    return mapping


@app.route('/<entity:entity>/import', methods=['GET', 'POST'])
def import_upload(entity):
    check_access(entity, write=True)
    require_assets(entity)

    if request.method == 'POST':
        upload = request.files.get('file')
        if not upload or not upload.filename:
            flash('Choose a CSV file.', 'error')
        else:
            text = upload.read().decode('utf-8-sig', errors='replace')
            rows = list(csv.reader(io.StringIO(text)))
            if len(rows) < 2:
                flash('The file needs a header row and at least one data row.', 'error')
            elif len(rows) > 5001:
                flash('At most 5000 rows can be imported at a time.', 'error')
            else:
                remove_old_imports()
                token = secrets.token_hex(16)
                with open(import_path(token), 'w', newline='', encoding='utf-8') as handle:
                    csv.writer(handle).writerows(rows)
                return redirect(url_for('import_preview', entity=entity, token=token))
    return render_template('import.html', entity=entity)


@app.route('/<entity:entity>/import/<token>', methods=['GET', 'POST'])
def import_preview(entity, token):
    check_access(entity, write=True)
    require_assets(entity)
    path = import_path(token)
    if not os.path.exists(path):
        abort(404)
    with open(path, newline='', encoding='utf-8') as handle:
        rows = list(csv.reader(handle))
    header, data_rows = rows[0], rows[1:]

    targets = [f for f in entity.editable_fields if f.type != 'password']
    if request.method == 'POST':
        valid = {f.name for f in targets}
        mapping = {}
        for index in range(len(header)):
            name = request.form.get(f'map_{index}', '')
            if name in valid and name not in mapping.values():
                mapping[index] = name
    else:
        mapping = guess_mapping(header, targets)

    conn = get_db()
    commit = request.method == 'POST' and request.form.get('do') == 'import'
    result = run_import(conn, entity, data_rows, mapping, commit)
    if commit:
        os.remove(path)
        flash(f'Imported {result["created"]} item(s); skipped {result["duplicates"]} duplicate(s) '
              f'and {result["errors"]} row(s) with errors.', 'success')
        return redirect(url_for('list_items', entity=entity))

    return render_template(
        'import_preview.html', entity=entity, token=token, header=header,
        sample=data_rows[:3], total=len(data_rows), targets=targets,
        mapping=mapping, result=result,
    )


# --------------------------------------------------------------------------
# Reports: data quality, costs and alerts
# --------------------------------------------------------------------------

def require_staff():
    if not is_staff():
        abort(403)


@app.route('/quality')
def quality():
    require_staff()
    conn = get_db()
    days = max(request.args.get('days', 365, type=int), 1)

    def duplicates(column, where=''):
        return conn.execute(
            f'SELECT itemtype, {column} AS value, COUNT(*) AS n, GROUP_CONCAT(id) AS ids '
            f"FROM assets WHERE {column} IS NOT NULL AND {column} != '' {where} "
            f'GROUP BY itemtype, UPPER({column}) HAVING n > 1 ORDER BY n DESC LIMIT 100'
        ).fetchall()

    def count(where):
        return conn.execute(f'SELECT COUNT(*) FROM assets WHERE {where}').fetchone()[0]

    return render_template(
        'quality.html', days=days,
        dup_serials=duplicates('serial'), dup_macs=duplicates('mac'),
        dup_names=duplicates('name', "AND itemtype = 'computer'"),
        stale=conn.execute(
            'SELECT id, itemtype, name, serial, COALESCE(date_mod, date_added) AS last_change '
            "FROM assets WHERE COALESCE(date_mod, date_added) < datetime('now', ?) "
            'ORDER BY last_change LIMIT 100', (f'-{days} days',),
        ).fetchall(),
        missing=[
            ('without a serial number', count("serial IS NULL OR serial = ''")),
            ('without a location', count('location_id IS NULL')),
            ('without a status', count('state_id IS NULL')),
        ],
        entities=ENTITIES,
    )


@app.route('/reports/costs')
def cost_report():
    require_staff()
    rows = get_db().execute(
        'SELECT a.itemtype, a.purchase_cost, a.purchase_date, a.depreciation_months, '
        'loc.completename AS location, grp.name AS grp '
        'FROM assets a LEFT JOIN dropdowns loc ON loc.id = a.location_id '
        'LEFT JOIN usergroups grp ON grp.id = a.group_id WHERE a.purchase_cost IS NOT NULL'
    ).fetchall()

    tables = {'type': {}, 'location': {}, 'group': {}}
    total = {'count': 0, 'cost': 0.0, 'value': 0.0}
    for row in rows:
        book = book_value(row)
        # Items without a depreciation period are carried at their purchase cost.
        value = book['value'] if book else row['purchase_cost']
        keys = {
            'type': ENTITIES[row['itemtype']].plural,
            'location': row['location'] or 'No location',
            'group': row['grp'] or 'No group',
        }
        for table, key in keys.items():
            entry = tables[table].setdefault(key, {'count': 0, 'cost': 0.0, 'value': 0.0})
            entry['count'] += 1
            entry['cost'] += row['purchase_cost']
            entry['value'] += value
        total['count'] += 1
        total['cost'] += row['purchase_cost']
        total['value'] += value

    ordered = {
        name: sorted(entries.items(), key=lambda item: -item[1]['cost'])
        for name, entries in tables.items()
    }
    return render_template('costs.html', tables=ordered, total=total)


def expiring(conn, table, column, label_sql):
    """Rows whose date `column` is up to 90 days ahead or already past (bounded)."""
    return conn.execute(
        f'SELECT t.id, {label_sql} AS label, t.{column} AS due, '
        f"CAST(julianday(t.{column}) - julianday(date('now', 'localtime')) AS INTEGER) AS days "
        f"FROM {table} t WHERE t.{column} IS NOT NULL AND t.{column} != '' "
        f"AND t.{column} <= date('now', 'localtime', '+90 days') AND t.{column} >= date('now', 'localtime', '-365 days') "
        f'ORDER BY t.{column} LIMIT 500'
    ).fetchall()


def warranty_rows(conn):
    return conn.execute(
        'SELECT t.id, t.itemtype, t.name AS label, t.warranty_end AS due, '
        "CAST(julianday(t.warranty_end) - julianday(date('now', 'localtime')) AS INTEGER) AS days "
        'FROM assets t LEFT JOIN dropdowns s ON s.id = t.state_id '
        "WHERE t.warranty_end IS NOT NULL AND t.warranty_end != '' "
        "AND t.warranty_end <= date('now', 'localtime', '+90 days') AND t.warranty_end >= date('now', 'localtime', '-365 days') "
        "AND COALESCE(s.name, '') NOT IN ('Retired', 'Disposed') "
        'ORDER BY t.warranty_end LIMIT 500'
    ).fetchall()


@app.route('/alerts')
def alerts():
    require_staff()
    conn = get_db()

    def buckets(rows):
        spans = [('Expired', lambda d: d < 0), ('Within 30 days', lambda d: 0 <= d <= 30),
                 ('31 to 60 days', lambda d: 30 < d <= 60), ('61 to 90 days', lambda d: 60 < d <= 90)]
        return [(title, [r for r in rows if test(r['days'])]) for title, test in spans]

    return render_template(
        'alerts.html',
        warranties=buckets(warranty_rows(conn)),
        licenses=buckets(expiring(conn, 'licenses', 'expire_date', 't.name')),
        contracts=buckets(expiring(conn, 'contracts', 'end_date', 't.name')),
    )


@app.route('/alerts/tickets', methods=['POST'])
def alert_tickets():
    """One ticket per asset whose warranty ends within 30 days; never twice for the same asset."""
    require_staff()
    conn = get_db()
    created = 0
    for row in warranty_rows(conn):
        if not 0 <= row['days'] <= 30:
            continue
        exists = conn.execute(
            "SELECT 1 FROM tickets WHERE asset_id = ? AND title LIKE 'Warranty expiring:%' "
            f'AND status IN {OPEN_STATUSES}', (row['id'],),
        ).fetchone()
        if exists:
            continue
        cursor = conn.execute(
            'INSERT INTO tickets (title, content, type, status, urgency, impact, priority, '
            'requester_id, asset_id) VALUES (?, ?, 2, 1, 3, 2, 3, ?, ?)',
            (f'Warranty expiring: {row["label"]}',
             f'The warranty of {row["label"]} ends on {row["due"]} ({row["days"]} days). '
             'Decide whether to renew the warranty or plan a replacement.',
             g.user['id'], row['id']),
        )
        db.write_log(conn, 'ticket', cursor.lastrowid, g.user['id'], 'created', 'From warranty alerts')
        created += 1
    conn.commit()
    flash(f'Created {created} ticket(s).' if created else 'No new tickets needed.', 'success')
    return redirect(url_for('alerts'))


# --------------------------------------------------------------------------
# Purchase orders: lines and receiving
# --------------------------------------------------------------------------

def add_months(start, months):
    index = start.month - 1 + int(months)
    year, month = start.year + index // 12, index % 12 + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def parse_number(raw, integer=False):
    """Blank gives None. Raises ValueError for anything that is not a non-negative number."""
    raw = (raw or '').strip()
    if not raw:
        return None
    value = float(raw)
    if value < 0 or (integer and value != int(value)):
        raise ValueError(raw)
    return int(value) if integer else value


def editable_order(item_id):
    entity = ENTITIES['purchase_order']
    check_access(entity, write=True)
    return entity, load_row(entity, item_id)


@app.route('/purchase_order/<int:item_id>/line', methods=['POST'])
def add_po_line(item_id):
    entity, order = editable_order(item_id)
    conn = get_db()
    form = request.form
    try:
        quantity = parse_number(form.get('quantity'), integer=True)
        unit_cost = parse_number(form.get('unit_cost'))
        warranty = parse_number(form.get('warranty_months'), integer=True)
        depreciation = parse_number(form.get('depreciation_months'), integer=True)
    except ValueError:
        flash('Quantity, cost and months must be non-negative numbers.', 'error')
        return redirect(url_for('show_item', entity=entity, item_id=item_id))

    description = form.get('description', '').strip()
    itemtype = form.get('itemtype', '')
    if order['status'] in ('Received', 'Cancelled'):
        flash(f'A {order["status"].lower()} order cannot change.', 'error')
    elif not description or not quantity or ENTITIES.get(itemtype) is None \
            or ENTITIES[itemtype].table != 'assets':
        flash('A line needs a description, an item type and a quantity of at least 1.', 'error')
    else:
        conn.execute(
            'INSERT INTO po_lines (po_id, description, itemtype, quantity, unit_cost, '
            'warranty_months, depreciation_months) VALUES (?, ?, ?, ?, ?, ?, ?)',
            (item_id, description, itemtype, quantity, unit_cost, warranty, depreciation),
        )
        db.write_log(conn, 'purchase_order', item_id, g.user['id'], 'line added',
                     f'{quantity} x {description}')
        conn.commit()
        flash('Line added.', 'success')
    return redirect(url_for('show_item', entity=entity, item_id=item_id))


@app.route('/purchase_order/<int:item_id>/line/<int:line_id>/delete', methods=['POST'])
def delete_po_line(item_id, line_id):
    entity, _order = editable_order(item_id)
    conn = get_db()
    line = conn.execute(
        'SELECT * FROM po_lines WHERE id = ? AND po_id = ?', (line_id, item_id)
    ).fetchone()
    if line is None:
        abort(404)
    if line['received']:
        flash('A line with received items cannot be deleted.', 'error')
    else:
        conn.execute('DELETE FROM po_lines WHERE id = ?', (line_id,))
        conn.commit()
        flash('Line deleted.', 'success')
    return redirect(url_for('show_item', entity=entity, item_id=item_id))


@app.route('/purchase_order/<int:item_id>/line/<int:line_id>/receive', methods=['POST'])
def receive_po_line(item_id, line_id):
    entity, order = editable_order(item_id)
    conn = get_db()
    line = conn.execute(
        'SELECT * FROM po_lines WHERE id = ? AND po_id = ?', (line_id, item_id)
    ).fetchone()
    if line is None:
        abort(404)

    def back(message, category='error'):
        flash(message, category)
        return redirect(url_for('show_item', entity=entity, item_id=item_id))

    if order['status'] not in ('Ordered', 'Partially received'):
        return back('Set the order status to "Ordered" before receiving items.')
    remaining = line['quantity'] - line['received']
    try:
        quantity = parse_number(request.form.get('quantity'), integer=True)
    except ValueError:
        quantity = None
    serials = [s.strip() for s in request.form.get('serials', '').splitlines() if s.strip()]
    if not quantity or quantity > remaining:
        return back(f'Enter a quantity between 1 and {remaining}.')
    if len(serials) > quantity:
        return back('There are more serial numbers than items being received.')

    stock = db.get_or_create_dropdown(conn, 'state', 'Storage')
    today = date.today()
    warranty_end = (add_months(today, line['warranty_months']).isoformat()
                    if line['warranty_months'] else None)
    try:
        for i in range(quantity):
            serial = serials[i] if i < len(serials) else None
            reference = serial or f'{order["number"]}-{line_id}-{line["received"] + i + 1}'
            new_id = conn.execute(
                'INSERT INTO assets (itemtype, name, serial, state_id, supplier_id, po_number, '
                'purchase_date, purchase_cost, depreciation_months, warranty_start, warranty_end) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (line['itemtype'], f'{line["description"]} - {reference}', serial, stock,
                 order['supplier_id'], order['number'], today.isoformat(), line['unit_cost'],
                 line['depreciation_months'], today.isoformat() if warranty_end else None,
                 warranty_end),
            ).lastrowid
            db.write_log(conn, line['itemtype'], new_id, g.user['id'], 'created',
                         f'Received on purchase order {order["number"]}')
    except sqlite3.IntegrityError:
        conn.rollback()
        return back('A serial number is already used by another computer. Nothing was received.')

    conn.execute('UPDATE po_lines SET received = received + ? WHERE id = ?', (quantity, line_id))
    open_quantity = conn.execute(
        'SELECT SUM(quantity - received) FROM po_lines WHERE po_id = ?', (item_id,)
    ).fetchone()[0]
    status = 'Received' if open_quantity == 0 else 'Partially received'
    conn.execute(
        "UPDATE purchase_orders SET status = ?, date_mod = datetime('now') WHERE id = ?",
        (status, item_id),
    )
    db.write_log(conn, 'purchase_order', item_id, g.user['id'], 'received',
                 f'{quantity} x {line["description"]}. Status: {status}')
    conn.commit()
    return back(f'Received {quantity} item(s) into stock.', 'success')


# --------------------------------------------------------------------------
# Audits: scan what is physically there against what the system expects
# --------------------------------------------------------------------------

def audit_report(conn, audit):
    ids = db.subtree_ids(conn, audit['location_id']) if audit['location_id'] else []
    base = (
        'SELECT a.id, a.itemtype, a.name, a.serial, loc.completename AS location '
        'FROM assets a LEFT JOIN dropdowns loc ON loc.id = a.location_id '
        'LEFT JOIN dropdowns s ON s.id = a.state_id '
    )
    expected = conn.execute(
        base + f'WHERE a.location_id IN ({",".join("?" * len(ids))}) '
        f"AND COALESCE(s.name, '') NOT IN {OUT_OF_SERVICE} ORDER BY a.name", ids,
    ).fetchall() if ids else []
    scanned = conn.execute(
        base + 'JOIN audit_scans sc ON sc.asset_id = a.id WHERE sc.audit_id = ? ORDER BY sc.id DESC',
        (audit['id'],),
    ).fetchall()
    expected_ids = {r['id'] for r in expected}
    scanned_ids = {r['id'] for r in scanned}
    return {
        'expected': len(expected),
        'found': [r for r in scanned if r['id'] in expected_ids],
        'unexpected': [r for r in scanned if r['id'] not in expected_ids],
        'missing': [r for r in expected if r['id'] not in scanned_ids],
    }


@app.route('/audit/<int:item_id>/scan', methods=['POST'])
def audit_scan(item_id):
    entity = ENTITIES['audit']
    check_access(entity, write=True)
    conn = get_db()
    audit = load_row(entity, item_id)

    code = request.form.get('code', '').strip()
    if audit['status'] != 'Open':
        flash('This audit is closed.', 'error')
    elif not code:
        flash('Scan or type a serial number, inventory number, MAC address or name.', 'error')
    else:
        matches = conn.execute(
            'SELECT id, name FROM assets WHERE serial = ? COLLATE NOCASE '
            'OR otherserial = ? COLLATE NOCASE OR mac = ? COLLATE NOCASE '
            'OR name = ? COLLATE NOCASE LIMIT 2', (code, code, code, code),
        ).fetchall()
        if not matches:
            flash(f'Nothing matches "{code}".', 'error')
        elif len(matches) > 1:
            flash(f'More than one item matches "{code}". Scan its serial number instead.', 'error')
        else:
            conn.execute(
                'INSERT OR IGNORE INTO audit_scans (audit_id, asset_id, user_id) VALUES (?, ?, ?)',
                (item_id, matches[0]['id'], g.user['id']),
            )
            conn.commit()
            flash(f'Scanned {matches[0]["name"]}.', 'success')
    return redirect(url_for('show_item', entity=entity, item_id=item_id))


# --------------------------------------------------------------------------
# Labels: an inventory number and a QR code per asset, for printing
# --------------------------------------------------------------------------

MAX_LABELS = 200


def labels_page(conn, ids):
    """Give every asset an inventory number if it has none, then show printable labels."""
    labels = []
    for item_id in ids[:MAX_LABELS]:
        row = conn.execute(
            'SELECT a.id, a.itemtype, a.name, a.serial, a.otherserial, loc.completename AS location '
            'FROM assets a LEFT JOIN dropdowns loc ON loc.id = a.location_id WHERE a.id = ?',
            (item_id,),
        ).fetchone()
        if row is None:
            continue
        tag = row['otherserial']
        if not tag:
            tag = f'ITAM-{row["id"]:06d}'
            conn.execute('UPDATE assets SET otherserial = ? WHERE id = ?', (tag, row['id']))
            db.write_log(conn, row['itemtype'], row['id'], g.user['id'], 'updated',
                         f'Inventory number: {tag}')
        qr = segno.make(tag, error='m').svg_inline(scale=3, border=0)
        labels.append({'row': row, 'tag': tag, 'qr': Markup(qr)})
    conn.commit()
    if not labels:
        flash('Select at least one asset.', 'error')
        return redirect(url_for('dashboard'))
    return render_template('labels.html', labels=labels, capped=len(ids) > MAX_LABELS)


@app.route('/labels', methods=['POST'])
def print_labels():
    require_staff()
    ids = [int(i) for i in request.form.getlist('ids') if i.isdigit()]
    return labels_page(get_db(), ids)


# --------------------------------------------------------------------------

db.init_db(db.connect())

if __name__ == '__main__':
    # The debugger lets anyone who can reach the page run code, so it is opt-in.
    app.run(debug=os.environ.get('ITAM_DEBUG') == '1', port=5050, use_reloader=False)
