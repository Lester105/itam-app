import os, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import itam_app
from itam_app import app

app.config['TESTING'] = True
c = app.test_client()


def token(html):
    m = re.search(r'name="_csrf" value="([^"]+)"', html)
    return m.group(1) if m else None


def get(url, ok=200):
    r = c.get(url)
    assert r.status_code == ok, (url, r.status_code, r.data[:300])
    return r.get_data(as_text=True)


def post(url, data=None, tok=None, ok=(302,)):
    page = get(tok) if tok else None
    data = dict(data or {})
    data['_csrf'] = token(page) if page else data.get('_csrf')
    r = c.post(url, data=data)
    assert r.status_code in ok, (url, r.status_code, r.get_data(as_text=True)[:600])
    return r


# unauthenticated
assert c.get('/computer').status_code == 302
# CSRF
assert c.post('/login', data={'login': 'admin', 'password': 'admin'}).status_code == 400
r = post('/login', {'login': 'admin', 'password': 'wrong'}, tok='/login', ok=(200,))
assert 'Incorrect' in r.get_data(as_text=True)
# five misses lock that login; other logins (admin below) are not affected
for _ in range(5):
    post('/login', {'login': 'ghost', 'password': 'x'}, tok='/login', ok=(200,))
r = post('/login', {'login': 'ghost', 'password': 'x'}, tok='/login', ok=(429,))
assert 'Too many failed attempts' in r.get_data(as_text=True)

post('/login', {'login': 'admin', 'password': 'admin'}, tok='/login')

html = get('/')
assert 'Computers' in html and '967' in html, html[:500]

# every list page, both views, plus detail/edit/new pages
from entities import ENTITIES
for key in ENTITIES:
    get(f'/{key}')
    get(f'/{key}?view=detailed')
    get(f'/{key}/new')
    get(f'/{key}?export=csv')
get('/computer?page=2&sort=location_id&dir=desc')
get('/computer?q=8CC4453')
assert '8CC44530L6' in get('/computer?q=8CC44530L6')
get('/search?q=NAGDES')
assert 'NAGDES30L6' in get('/search?q=NAGDES30L6')

# detail with connected items & edit
import sqlite3
conn = sqlite3.connect(os.environ['ITAM_DB']); conn.row_factory = sqlite3.Row
cid = conn.execute("select id from assets where serial='8CC44530L6'").fetchone()['id']
html = get(f'/computer/{cid}')
assert 'Connected items' in html and 'Keyboard' in html and 'Naga &gt; Onsite &gt; 4F PRODUCTION' in html, html[:3000]
get(f'/computer/{cid}/edit')

# location filter (subtree)
loc = conn.execute("select id from dropdowns where kind='location' and name='4F PRODUCTION'").fetchone()['id']
html = get(f'/computer?location_id={loc}')
n4 = conn.execute("select count(*) from assets where itemtype='computer' and location_id in (select id from dropdowns where completename like 'Naga > Onsite > 4F PRODUCTION%')").fetchone()[0]
assert f'<span class="count">{n4}</span>' in html, (n4, html[:900])

# edit computer: change status + comment, check history
state = conn.execute("select id from dropdowns where kind='state' and name='Storage'").fetchone()['id']
form = {'name': 'NAGDES30L6', 'serial': '8CC44530L6', 'state_id': state, 'comment': 'moved to storage'}
post(f'/computer/{cid}/edit', form, tok=f'/computer/{cid}/edit')
html = get(f'/computer/{cid}')
assert 'moved to storage' in html and 'Status: ' in html and 'Storage' in html

# duplicate serial rejected
r = post('/computer/new', {'name': 'dup', 'serial': '8CC5122LY1'}, tok='/computer/new', ok=(200,))
assert 'already exists' in r.get_data(as_text=True)
# required
r = post('/computer/new', {'name': ''}, tok='/computer/new', ok=(200,))
assert 'Name is required' in r.get_data(as_text=True)

# new monitor connected to the computer
r = post('/monitor/new', {'name': 'Dell 24', 'serial': 'MON1', 'parent_id': cid}, tok=f'/monitor/new?parent_id={cid}')
assert '/monitor/' in r.headers['Location']

# tickets
r = post('/ticket/new', {'title': 'Cannot log in', 'content': 'Help', 'type': 1, 'urgency': 4, 'impact': 4,
                         'asset_id': cid, 'status': 1}, tok=f'/ticket/new?asset_id={cid}')
tid = int(r.headers['Location'].rsplit('/', 1)[1])
html = get(f'/ticket/{tid}')
assert 'Very high' in get(f'/ticket/{tid}') or 'High' in html
tk = conn.execute('select * from tickets where id=?', (tid,)).fetchone()
assert tk['priority'] == 4 and tk['status'] == 1 and tk['requester_id'] == 1, dict(tk)
post(f'/ticket/{tid}/followup', {'content': 'Resetting password', 'status': 2}, tok=f'/ticket/{tid}')
post(f'/ticket/{tid}/followup', {'content': 'Done', 'is_solution': 'on', 'status': 2}, tok=f'/ticket/{tid}')
tk = conn.execute('select * from tickets where id=?', (tid,)).fetchone()
assert tk['status'] == 4 and tk['date_solved'], dict(tk)
assert 'Cannot log in' in get(f'/computer/{cid}')
get('/ticket?status=open'); get('/ticket?status=4')
assert 'Cannot log in' in get('/ticket?status=4')

# other entities
post('/supplier/new', {'name': 'ACME'}, tok='/supplier/new')
sid = conn.execute("select id from suppliers where name='ACME'").fetchone()['id']
post('/software/new', {'name': 'Office'}, tok='/software/new')
sw = conn.execute("select id from software").fetchone()['id']
post('/license/new', {'name': 'Office 365', 'software_id': sw, 'seats': '10', 'supplier_id': sid,
                      'expire_date': '2099-01-01'}, tok='/license/new')
assert 'Office 365' in get(f'/software/{sw}')
post('/contract/new', {'name': 'Support', 'supplier_id': sid, 'cost': '1200.50', 'begin_date': '2024-01-01'}, tok='/contract/new')
r = post('/contract/new', {'name': 'Bad', 'begin_date': 'not-a-date'}, tok='/contract/new', ok=(200,))
assert 'valid date' in r.get_data(as_text=True)

# location tree editing
r = post('/location/new', {'name': 'Cebu'}, tok='/location/new')
cebu = int(r.headers['Location'].rsplit('/', 1)[1])
r = post('/location/new', {'name': 'HQ', 'parent_id': cebu}, tok='/location/new')
hq = int(r.headers['Location'].rsplit('/', 1)[1])
assert conn.execute('select completename from dropdowns where id=?', (hq,)).fetchone()[0] == 'Cebu > HQ'
post(f'/location/{cebu}/edit', {'name': 'Cebu City'}, tok=f'/location/{cebu}/edit')
assert conn.execute('select completename from dropdowns where id=?', (hq,)).fetchone()[0] == 'Cebu City > HQ'
post(f'/location/{cebu}/delete', {}, tok=f'/location/{cebu}')
assert conn.execute('select completename, parent_id from dropdowns where id=?', (hq,)).fetchone()[:] == ('HQ', None)

# users & roles
post('/user/new', {'login': 'jane', 'password': 'pw1234', 'role': 'self-service', 'active': 1}, tok='/user/new')
r = post('/user/new', {'login': 'jane', 'password': 'x'}, tok='/user/new', ok=(200,))
assert 'already in use' in r.get_data(as_text=True)
post('/user/new', {'login': 'tech', 'password': 'pw1234', 'role': 'technician', 'active': 1}, tok='/user/new')
post('/logout', {}, tok='/')

# self-service
post('/login', {'login': 'jane', 'password': 'pw1234'}, tok='/login')
get('/'); get('/ticket'); get('/ticket/new')
for url in ['/computer', '/user', '/location', '/supplier', '/computer/new', f'/computer/{cid}/edit']:
    get(url, ok=403)
get(f'/ticket/{tid}', ok=404)   # not hers
r = post('/ticket/new', {'title': 'My issue', 'content': 'details', 'urgency': 2, 'impact': 2,
                         'status': 5, 'assignee_id': 1}, tok='/ticket/new')
mine = int(r.headers['Location'].rsplit('/', 1)[1])
tk = conn.execute('select * from tickets where id=?', (mine,)).fetchone()
assert tk['status'] == 1 and tk['assignee_id'] is None and tk['requester_id'] != 1, dict(tk)
html = get('/ticket'); assert 'My issue' in html and 'Cannot log in' not in html
post(f'/ticket/{mine}/followup', {'content': 'Any update?'}, tok=f'/ticket/{mine}')
get(f'/ticket/{mine}/edit', ok=403)
assert 'My issue' not in get('/search?q=Cannot')
post('/logout', {}, tok='/')

# technician cannot touch admin areas
post('/login', {'login': 'tech', 'password': 'pw1234'}, tok='/login')
get('/computer'); get(f'/computer/{cid}/edit'); get('/user', ok=403); get('/location', ok=403)
post('/logout', {}, tok='/')

# admin: change password, delete
post('/login', {'login': 'admin', 'password': 'admin'}, tok='/login')
post('/account', {'current': 'admin', 'new': 'newpass'}, tok='/account')
post('/logout', {}, tok='/')
post('/login', {'login': 'admin', 'password': 'newpass'}, tok='/login')
post(f'/computer/{cid}/delete', {}, tok=f'/computer/{cid}')
assert conn.execute('select count(*) from assets where parent_id=?', (cid,)).fetchone()[0] == 0
get(f'/computer/{cid}', ok=404)
assert conn.execute('select asset_id from tickets where id=?', (tid,)).fetchone()[0] is None
r = post('/user/1/delete', {}, tok='/user/1')
assert conn.execute('select count(*) from users where id=1').fetchone()[0] == 1
print('ALL OK')
