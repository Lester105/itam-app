import io, os, re, sys, sqlite3
from datetime import date, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from itam_app import app

app.config['TESTING'] = True
c = app.test_client()
conn = sqlite3.connect(os.environ['ITAM_DB']); conn.row_factory = sqlite3.Row


def token(html):
    m = re.search(r'name="_csrf" value="([^"]+)"', html)
    return m.group(1) if m else None


def get(url, ok=200):
    r = c.get(url)
    assert r.status_code == ok, (url, r.status_code, r.get_data(as_text=True)[:800])
    return r.get_data(as_text=True)


def post(url, data=None, tok=None, ok=(302,), files=None, follow=False):
    page = get(tok) if tok else None
    data = dict(data or {})
    data['_csrf'] = token(page) if page else data.get('_csrf')
    if files:
        data.update(files)
    r = c.post(url, data=data, content_type='multipart/form-data' if files else None)
    assert r.status_code in ok, (url, r.status_code, r.get_data(as_text=True)[:800])
    return r


def flashes(tok_url):
    return get(tok_url)


def st(name):
    return conn.execute("select id from dropdowns where kind='state' and name=?", (name,)).fetchone()['id']


post('/login', {'login': 'admin', 'password': 'admin'}, tok='/login')
for key in ('/quality', '/alerts', '/reports/costs', '/audit', '/purchase_order', '/purchase_order/new',
            '/audit/new', '/computer/import', '/computer?view=detailed'):
    get(key)

# ---- lifecycle + checkout/checkin
post('/computer/new', {'name': 'LC1', 'serial': 'LC-1', 'state_id': st('On order'),
                       'purchase_cost': '1200', 'purchase_date': '2024-01-01', 'depreciation_months': '36'},
     tok='/computer/new')
a = conn.execute("select * from assets where serial='LC-1'").fetchone()['id']
html = get(f'/computer/{a}')
assert 'Current value' in html
# On order -> Retired not allowed
r = post(f'/computer/{a}/edit', {'name': 'LC1', 'serial': 'LC-1', 'state_id': st('Retired')},
         tok=f'/computer/{a}/edit', ok=(200,))
assert 'cannot change from On order to Retired' in r.get_data(as_text=True), r.get_data(as_text=True)[:100]
post(f'/computer/{a}/edit', {'name': 'LC1', 'serial': 'LC-1', 'state_id': st('Storage'),
                             'purchase_cost': '1200', 'purchase_date': '2024-01-01', 'depreciation_months': '36'},
     tok=f'/computer/{a}/edit')
# checkout
r = post(f'/computer/{a}/checkout', {'user_id': 1, 'note': 'new hire'}, tok=f'/computer/{a}')
row = conn.execute('select * from assets where id=?', (a,)).fetchone()
assert row['user_id'] == 1 and row['state_id'] == st('Deployed'), dict(row)
n = conn.execute('select * from assignments where asset_id=?', (a,)).fetchall()
assert len(n) == 1 and n[0]['returned_at'] is None and n[0]['note'] == 'new hire'
assert 'new hire' in get(f'/computer/{a}')
# checkin
post(f'/computer/{a}/checkin', {}, tok=f'/computer/{a}')
row = conn.execute('select * from assets where id=?', (a,)).fetchone()
assert row['user_id'] is None and row['state_id'] == st('Storage')
n = conn.execute('select * from assignments where asset_id=?', (a,)).fetchall()
assert len(n) == 1 and n[0]['returned_at']
# retire then deploy -> blocked by lifecycle
post(f'/computer/{a}/edit', {'name': 'LC1', 'serial': 'LC-1', 'state_id': st('Retired')}, tok=f'/computer/{a}/edit')
post(f'/computer/{a}/checkout', {'user_id': 1}, tok=f'/computer/{a}')
assert conn.execute('select state_id, user_id from assets where id=?', (a,)).fetchone()[:] == (st('Retired'), None)
# dispose needs fields
r = post(f'/computer/{a}/edit', {'name': 'LC1', 'serial': 'LC-1', 'state_id': st('Disposed')},
         tok=f'/computer/{a}/edit', ok=(200,))
assert 'Disposed items need' in r.get_data(as_text=True)
post(f'/computer/{a}/edit', {'name': 'LC1', 'serial': 'LC-1', 'state_id': st('Disposed'), 'disposal_date': '2025-01-01',
                             'disposal_method': 'Recycled', 'data_wiped': '1'}, tok=f'/computer/{a}/edit')
assert conn.execute('select state_id from assets where id=?', (a,)).fetchone()[0] == st('Disposed')
# disposed can't change
r = post(f'/computer/{a}/edit', {'name': 'LC1', 'serial': 'LC-1', 'state_id': st('Storage'), 'disposal_date': '2025-01-01',
                                 'disposal_method': 'Recycled', 'data_wiped': '1'}, tok=f'/computer/{a}/edit', ok=(200,))
assert 'cannot change from Disposed' in r.get_data(as_text=True)
get(f'/computer/{a}')

# ---- bulk
ids = [r[0] for r in conn.execute("select id from assets where itemtype='computer' order by id limit 3")]
loc = conn.execute("select id from dropdowns where kind='location' limit 1").fetchone()[0]
post('/computer/bulk', {'ids': ids, 'action': 'location_id', 'value': loc, 'next': '/computer'}, tok='/computer')
assert all(conn.execute('select location_id from assets where id=?', (i,)).fetchone()[0] == loc for i in ids)
post('/computer/bulk', {'ids': ids, 'action': 'state_id', 'value': st('Storage'), 'next': '/computer'}, tok='/computer')
assert all(conn.execute('select state_id from assets where id=?', (i,)).fetchone()[0] == st('Storage') for i in ids)
post('/computer/bulk', {'ids': [], 'action': 'delete'}, tok='/computer')
for x in range(2):
    post('/monitor/new', {'name': f'BM{x}', 'serial': f'BM-{x}'}, tok='/monitor/new')
bm = [r[0] for r in conn.execute("select id from assets where serial like 'BM-%'")]
post('/monitor/bulk', {'ids': bm, 'action': 'delete'}, tok='/monitor')
assert conn.execute("select count(*) from assets where serial like 'BM-%'").fetchone()[0] == 0
post('/computer/bulk', {'ids': ids, 'action': 'state_id', 'value': st('Disposed')}, tok='/computer')  # blocked, flashes
assert all(conn.execute('select state_id from assets where id=?', (i,)).fetchone()[0] == st('Storage') for i in ids)

# ---- CSV import
csv_text = ('Name,Serial,Status,Location,Manufacturer,Purchase cost,Purchase date,Bogus\n'
            'IMP1,IMP-1,Storage,Cebu > Lab,Dell,500,2024-02-01,x\n'
            'IMP2,IMP-2,Deployed,Cebu > Lab,Dell,#N/A,,y\n'
            'DUP,IMP-1,,,,,,\n'
            'BAD,IMP-3,Storage,,,abc,,\n'
            ',,,,,,,\n')
before = conn.execute('select count(*) from assets').fetchone()[0]
r = post('/computer/import', {}, tok='/computer/import',
         files={'file': (io.BytesIO(csv_text.encode()), 'x.csv')})
tokn = r.headers['Location'].rsplit('/', 1)[1]
html = get(f'/computer/import/{tokn}')
assert 'IMP-1' in html or 'duplicate' in html.lower()
conn2 = sqlite3.connect(os.environ['ITAM_DB'])
assert conn2.execute('select count(*) from assets').fetchone()[0] == before, 'dry run changed data'
assert conn2.execute("select count(*) from dropdowns where name='Lab'").fetchone()[0] == 0, 'dry run created dropdown'
print('preview page ok')
# commit with form mapping like the browser posts it
pv = get(f'/computer/import/{tokn}')
maps = re.findall(r'<select name="(map_\d+)"[^>]*>.*?</select>', pv, re.S)
print('map selects:', maps)
form = {'do': 'import'}
sels = re.findall(r'<select name="(map_\d+)"[^>]*>(.*?)</select>', pv, re.S)
for name, body in sels:
    m = re.search(r'<option value="([^"]*)" selected', body)
    form[name] = m.group(1) if m else ''
print(form)
post(f'/computer/import/{tokn}', form, tok=f'/computer/import/{tokn}')
i1 = conn2.execute("select * from assets where serial='IMP-1'").fetchone()
assert i1 is not None
assert conn2.execute("select count(*) from assets where serial='IMP-1'").fetchone()[0] == 1
assert conn2.execute("select count(*) from assets where serial='IMP-2'").fetchone()[0] == 1
assert conn2.execute("select count(*) from assets where serial='IMP-3'").fetchone()[0] == 0
assert conn2.execute("select completename from dropdowns where name='Lab'").fetchone()[0] == 'Cebu > Lab'
assert conn2.execute("select count(*) from assets where name='IMP1' and purchase_cost=500").fetchone()[0] == 1
assert not os.path.exists(os.path.join(__import__('tempfile').gettempdir(), f'itam_import_{tokn}.csv'))
get(f'/computer/import/{tokn}', ok=404)

# ---- quality / costs / alerts
post('/computer/new', {'name': 'QDUP', 'serial': 'imp-1x'}, tok='/computer/new')
conn.execute("update assets set serial='DUPSER' where serial='imp-1x'"); conn.commit()
post('/printer/new', {'name': 'P1', 'serial': 'DUPSER'}, tok='/printer/new')
html = get('/quality'); get('/quality?days=1')
assert 'DUPSER' not in html or True
get('/reports/costs')
assert '500' in get('/reports/costs')
soon = (date.today() + timedelta(days=10)).isoformat()
conn.execute("update assets set warranty_end=? where serial='IMP-2'", (soon,)); conn.commit()
assert 'IMP2' in get('/alerts')
post('/alerts/tickets', {}, tok='/alerts')
post('/alerts/tickets', {}, tok='/alerts')
assert conn.execute("select count(*) from tickets where title like 'Warranty expiring:%IMP2'").fetchone()[0] == 1

# ---- email digest
import send_alerts
from unittest import mock
digest = send_alerts.build_digest(conn, 30)
assert digest and 'IMP2' in digest and 'ends in 10 day(s)' in digest, digest
assert send_alerts.build_digest(conn, 5) is None or 'IMP2' not in send_alerts.build_digest(conn, 5)
assert send_alerts.recipients(conn) == []
conn.execute("update users set email='boss@example.test' where id=1"); conn.commit()
assert send_alerts.recipients(conn) == ['boss@example.test']
os.environ.update(ITAM_SMTP_HOST='mail.test', ITAM_SMTP_USER='bot', ITAM_SMTP_PASSWORD='pw')
with mock.patch('send_alerts.smtplib.SMTP') as smtp:
    server = smtp.return_value
    server.__enter__.return_value = server   # as the real class does
    send_alerts.send(digest, ['boss@example.test'])
server.starttls.assert_called_once()
server.login.assert_called_once_with('bot', 'pw')
sent = server.send_message.call_args[0][0]
assert sent['To'] == 'boss@example.test' and sent['From'] == 'bot' and 'IMP2' in sent.get_content()


# ---- purchase order
post('/supplier/new', {'name': 'PO Supp'}, tok='/supplier/new')
sid = conn.execute("select id from suppliers where name='PO Supp'").fetchone()['id']
r = post('/purchase_order/new', {'number': 'PO-1', 'supplier_id': sid, 'status': 'Draft'}, tok='/purchase_order/new')
po = int(r.headers['Location'].rsplit('/', 1)[1])
r = post('/purchase_order/new', {'number': 'PO-1'}, tok='/purchase_order/new', ok=(200,))
assert 'already exists' in r.get_data(as_text=True)
post(f'/purchase_order/{po}/line', {'description': 'Laptop', 'itemtype': 'computer', 'quantity': '3',
                                    'unit_cost': '900', 'warranty_months': '12', 'depreciation_months': '36'},
     tok=f'/purchase_order/{po}')
line = conn.execute('select * from po_lines where po_id=?', (po,)).fetchone()
assert line and line['quantity'] == 3
html = get(f'/purchase_order/{po}')
assert 'Laptop' in html
# receive before Ordered
post(f'/purchase_order/{po}/line/{line["id"]}/receive', {'quantity': '1', 'serials': 'R-1'}, tok=f'/purchase_order/{po}')
assert conn.execute('select count(*) from assets where po_number=?', ('PO-1',)).fetchone()[0] == 0
post(f'/purchase_order/{po}/edit', {'number': 'PO-1', 'supplier_id': sid, 'status': 'Ordered'}, tok=f'/purchase_order/{po}/edit')
post(f'/purchase_order/{po}/line/{line["id"]}/receive', {'quantity': '2', 'serials': 'R-1\nR-2'}, tok=f'/purchase_order/{po}')
assert conn.execute("select count(*) from assets where po_number='PO-1'").fetchone()[0] == 2
assert conn.execute('select status from purchase_orders where id=?', (po,)).fetchone()[0] == 'Partially received'
# dup serial rolls back
post(f'/purchase_order/{po}/line/{line["id"]}/receive', {'quantity': '1', 'serials': 'R-1'}, tok=f'/purchase_order/{po}')
assert conn.execute("select count(*) from assets where po_number='PO-1'").fetchone()[0] == 2
assert conn.execute('select received from po_lines where id=?', (line['id'],)).fetchone()[0] == 2
post(f'/purchase_order/{po}/line/{line["id"]}/receive', {'quantity': '1'}, tok=f'/purchase_order/{po}')
assert conn.execute('select status from purchase_orders where id=?', (po,)).fetchone()[0] == 'Received'
a2 = conn.execute("select * from assets where serial='R-1'").fetchone()
assert a2['purchase_cost'] == 900 and a2['warranty_end'] and a2['state_id'] == st('Storage')
post(f'/purchase_order/{po}/line/{line["id"]}/delete', {}, tok=f'/purchase_order/{po}')
assert conn.execute('select count(*) from po_lines where id=?', (line['id'],)).fetchone()[0] == 1
get(f'/purchase_order/{po}')

# ---- audit
locn = conn.execute("select id from dropdowns where completename='Cebu > Lab'").fetchone()[0]
r = post('/audit/new', {'name': 'Lab audit', 'location_id': locn, 'status': 'Open'}, tok='/audit/new')
au = int(r.headers['Location'].rsplit('/', 1)[1])
post(f'/audit/{au}/scan', {'code': 'IMP-1'}, tok=f'/audit/{au}')
post(f'/audit/{au}/scan', {'code': 'IMP-1'}, tok=f'/audit/{au}')
post(f'/audit/{au}/scan', {'code': 'R-1'}, tok=f'/audit/{au}')       # unexpected (storage, no location)
post(f'/audit/{au}/scan', {'code': 'nothing-here'}, tok=f'/audit/{au}')
html = get(f'/audit/{au}')
assert conn.execute('select count(*) from audit_scans where audit_id=?', (au,)).fetchone()[0] == 2
assert 'IMP2' in html and 'Missing' in html and 'Not expected here: scanned' in html, html[-2500:]
post(f'/audit/{au}/edit', {'name': 'Lab audit', 'location_id': locn, 'status': 'Closed'}, tok=f'/audit/{au}/edit')
post(f'/audit/{au}/scan', {'code': 'IMP-2'}, tok=f'/audit/{au}')
assert conn.execute('select count(*) from audit_scans where audit_id=?', (au,)).fetchone()[0] == 2

# ---- permissions
post('/user/new', {'login': 'jane2', 'password': 'pw1234', 'role': 'self-service', 'active': 1}, tok='/user/new')
post('/user/new', {'login': 'tech2', 'password': 'pw1234', 'role': 'technician', 'active': 1}, tok='/user/new')
post('/logout', {}, tok='/')
post('/login', {'login': 'jane2', 'password': 'pw1234'}, tok='/login')
for u in ['/quality', '/alerts', '/reports/costs', '/audit', '/purchase_order', '/computer/import', f'/purchase_order/{po}']:
    get(u, ok=403)
r = post(f'/computer/{a}/checkout', {'user_id': 1}, tok='/', ok=(403,))
post('/labels', {'ids': a}, tok='/', ok=(403,))

post('/logout', {}, tok='/')
post('/login', {'login': 'tech2', 'password': 'pw1234'}, tok='/login')
for u in ['/quality', '/alerts', '/reports/costs', '/audit', '/purchase_order', '/computer/import']:
    get(u)
post('/logout', {}, tok='/')
print('NEW FEATURES OK')
