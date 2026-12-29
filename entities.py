"""
Registry of everything the app manages, modelled on GLPI's main menus:
Assets, Assistance, Management, Administration and Setup (dropdowns).

Every entity is described once here. The database tables, the generic
list/detail/form pages, CSV export, history log and global search are all
driven from these definitions.
"""

ROLES = ['self-service', 'technician', 'super-admin']
ROLE_LEVEL = {role: level for level, role in enumerate(ROLES, start=1)}

TICKET_TYPES = [(1, 'Incident'), (2, 'Request')]
TICKET_STATUSES = [
    (1, 'New'),
    (2, 'Processing (assigned)'),
    (3, 'Pending'),
    (4, 'Solved'),
    (5, 'Closed'),
]
LEVELS = [(1, 'Very low'), (2, 'Low'), (3, 'Medium'), (4, 'High'), (5, 'Very high')]
OPEN_STATUSES = (1, 2, 3)

DEFAULT_STATES = ['On order', 'Storage', 'Deployed', 'In Repair', 'Retired', 'Disposed']

# Allowed status changes for items. A status that is not listed here (a custom
# one added under Setup) is not restricted.
LIFECYCLE = {
    'On order': ['Storage', 'Deployed'],
    'Storage': ['Deployed', 'In Repair', 'Retired'],
    'Deployed': ['Storage', 'In Repair', 'Retired'],
    'In Repair': ['Storage', 'Deployed', 'Retired'],
    'Retired': ['Storage', 'Disposed'],
    'Disposed': [],
}
# Statuses that mean the item is no longer in service.
OUT_OF_SERVICE = ('Retired', 'Disposed')

DISPOSAL_METHODS = [(m, m) for m in ('Recycled', 'Sold', 'Donated', 'Destroyed')]
PO_STATUSES = [(s, s) for s in
               ('Draft', 'Ordered', 'Partially received', 'Received', 'Cancelled')]
AUDIT_STATUSES = [('Open', 'Open'), ('Closed', 'Closed')]


class Field:
    """
    type: text | textarea | date | number | choice | fk | password
    fk:   'users', 'groups', 'suppliers', 'software', 'computers', 'assets'
          or 'dd:<kind>' for a Setup dropdown.
    """

    def __init__(self, name, label, type='text', required=False, choices=None,
                 fk=None, default=None, unique=False, readonly=False,
                 staff_only=False):
        self.name = name
        self.label = label
        self.type = type
        self.required = required
        self.choices = choices
        self.fk = fk
        self.default = default
        self.unique = unique
        self.readonly = readonly      # shown, never editable (computed)
        self.staff_only = staff_only  # hidden from self-service users

    @property
    def sql_type(self):
        if self.type == 'fk':
            return 'INTEGER'
        if self.type == 'number':
            return 'NUMERIC'
        if self.type == 'choice' and self.choices and isinstance(self.choices[0][0], int):
            return 'INTEGER'
        return 'TEXT'


class Entity:
    def __init__(self, key, label, plural, table, group, sections, list_fields,
                 search_fields, min_role='technician', where=None,
                 filters=(), title_field='name', sort='t.name COLLATE NOCASE'):
        self.key = key
        self.label = label
        self.plural = plural
        self.table = table
        self.group = group
        self.sections = sections            # [(title, [Field, ...]), ...]
        self.list_fields = list_fields      # field names shown in the list
        self.search_fields = search_fields
        self.min_role = min_role
        self.where = where or {}            # fixed column values, e.g. itemtype
        self.filters = filters              # fk field names offered as filters
        self.title_field = title_field
        self.sort = sort
        self.fields = [f for _, fields in sections for f in fields]
        self.by_name = {f.name: f for f in self.fields}

    @property
    def editable_fields(self):
        return [f for f in self.fields if not f.readonly]


# --------------------------------------------------------------------------
# Foreign key targets: spec -> (table, label SQL with {a} alias, extra WHERE)
# --------------------------------------------------------------------------

_USER_LABEL = (
    "COALESCE(NULLIF(TRIM(COALESCE({a}.firstname,'') || ' ' || "
    "COALESCE({a}.realname,'')), ''), {a}.login)"
)


def fk_target(spec):
    if spec.startswith('dd:'):
        kind = spec[3:]
        label = '{a}.completename' if kind in HIERARCHICAL_KINDS else '{a}.name'
        return 'dropdowns', label, "{a}.kind = '%s'" % kind
    return {
        'users': ('users', _USER_LABEL, None),
        'groups': ('usergroups', '{a}.name', None),
        'suppliers': ('suppliers', '{a}.name', None),
        'software': ('software', '{a}.name', None),
        'computers': ('assets', '{a}.name', "{a}.itemtype = 'computer'"),
        'assets': ('assets', "{a}.name || ' (' || {a}.itemtype || ')'", None),
    }[spec]


HIERARCHICAL_KINDS = ('location',)


# --------------------------------------------------------------------------
# Assets
# --------------------------------------------------------------------------

def _asset_fields():
    f = Field
    return {
        'name': f('name', 'Name', required=True),
        'serial': f('serial', 'Serial number'),
        'otherserial': f('otherserial', 'Inventory number'),
        'state_id': f('state_id', 'Status', 'fk', fk='dd:state'),
        'manufacturer_id': f('manufacturer_id', 'Manufacturer', 'fk', fk='dd:manufacturer'),
        'model_id': f('model_id', 'Model', 'fk', fk='dd:model'),
        'location_id': f('location_id', 'Location', 'fk', fk='dd:location'),
        'user_id': f('user_id', 'User', 'fk', fk='users'),
        'group_id': f('group_id', 'Group', 'fk', fk='groups'),
        'parent_id': f('parent_id', 'Connected to', 'fk', fk='computers'),
        'mac': f('mac', 'MAC address'),
        'ip': f('ip', 'IP address'),
        'supplier_id': f('supplier_id', 'Supplier', 'fk', fk='suppliers'),
        'po_number': f('po_number', 'PO number'),
        'purchase_date': f('purchase_date', 'Purchase date', 'date'),
        'purchase_cost': f('purchase_cost', 'Purchase cost', 'number'),
        'depreciation_months': f('depreciation_months', 'Depreciation period (months)', 'number'),
        'disposal_date': f('disposal_date', 'Disposal date', 'date'),
        'disposal_method': f('disposal_method', 'Disposal method', 'choice',
                             choices=DISPOSAL_METHODS),
        'data_wiped': f('data_wiped', 'Data wiped', 'choice',
                        choices=[(1, 'Yes'), (0, 'No')]),
        'warranty_start': f('warranty_start', 'Warranty start', 'date'),
        'warranty_end': f('warranty_end', 'Warranty end', 'date'),
        'date_deployed': f('date_deployed', 'Date deployed', 'date'),
        'date_returned': f('date_returned', 'Date returned', 'date'),
        'image': f('image', 'Deployment image'),
        'qeid': f('qeid', 'QEID'),
        'pein': f('pein', 'PEIN'),
        'comment': f('comment', 'Comments', 'textarea'),
    }


ASSET_TYPES = [
    # key, label, plural, has network fields, connectable to a computer
    ('computer', 'Computer', 'Computers', True, False),
    ('monitor', 'Monitor', 'Monitors', False, True),
    ('network', 'Network device', 'Network devices', True, False),
    ('printer', 'Printer', 'Printers', True, False),
    ('phone', 'Phone', 'Phones', True, False),
    ('peripheral', 'Peripheral', 'Peripherals', False, True),
]


def _asset_entity(key, label, plural, network, connectable):
    fields = _asset_fields()

    def pick(*names):
        return [fields[n] for n in names]

    assignment = ['location_id', 'user_id', 'group_id']
    if connectable:
        assignment.append('parent_id')

    sections = [
        ('Identity', pick('name', 'serial', 'otherserial', 'state_id',
                          'manufacturer_id', 'model_id')),
        ('Assignment', pick(*assignment)),
    ]
    if network:
        sections.append(('Network', pick('mac', 'ip')))
    sections += [
        ('Procurement', pick('supplier_id', 'po_number', 'purchase_date', 'purchase_cost',
                             'depreciation_months', 'warranty_start', 'warranty_end')),
        ('Lifecycle', pick('date_deployed', 'date_returned')),
        ('Disposal', pick('disposal_date', 'disposal_method', 'data_wiped')),
    ]
    if key == 'computer':
        sections.append(('Deployment', pick('image', 'qeid', 'pein')))
    sections.append(('Notes', pick('comment')))

    list_fields = ['name', 'serial', 'model_id' if key == 'computer' else 'manufacturer_id',
                   'user_id', 'location_id', 'state_id']
    if connectable:
        list_fields.insert(4, 'parent_id')

    return Entity(
        key, label, plural, 'assets', 'Assets', sections, list_fields,
        ['name', 'serial', 'otherserial', 'mac', 'ip'],
        where={'itemtype': key}, filters=('state_id', 'location_id'),
    )


# --------------------------------------------------------------------------
# Everything else
# --------------------------------------------------------------------------

def _build():
    f = Field
    entities = [_asset_entity(*t) for t in ASSET_TYPES]

    entities.append(Entity(
        'ticket', 'Ticket', 'Tickets', 'tickets', 'Assistance',
        [
            ('Ticket', [
                f('title', 'Title', required=True),
                f('content', 'Description', 'textarea', required=True),
            ]),
            ('Classification', [
                f('type', 'Type', 'choice', choices=TICKET_TYPES, default=1),
                f('category_id', 'Category', 'fk', fk='dd:ticket_category'),
                f('urgency', 'Urgency', 'choice', choices=LEVELS, default=3),
                f('impact', 'Impact', 'choice', choices=LEVELS, default=3),
                f('priority', 'Priority', 'choice', choices=LEVELS, readonly=True),
                f('asset_id', 'Linked item', 'fk', fk='assets'),
            ]),
            ('Assignment', [
                f('status', 'Status', 'choice', choices=TICKET_STATUSES, default=1,
                  staff_only=True),
                f('requester_id', 'Requester', 'fk', fk='users', staff_only=True),
                f('assignee_id', 'Assigned to', 'fk', fk='users', staff_only=True),
                f('due_date', 'Due date', 'date', staff_only=True),
                f('date_solved', 'Solved on', 'date', readonly=True),
            ]),
        ],
        ['title', 'status', 'priority', 'requester_id', 'assignee_id', 'date_added'],
        ['title', 'content'],
        min_role='self-service', title_field='title',
        filters=('assignee_id',), sort='t.id DESC',
    ))

    entities.append(Entity(
        'software', 'Software', 'Software', 'software', 'Management',
        [('Software', [
            f('name', 'Name', required=True),
            f('manufacturer_id', 'Publisher', 'fk', fk='dd:manufacturer'),
            f('comment', 'Comments', 'textarea'),
        ])],
        ['name', 'manufacturer_id'], ['name'],
    ))
    entities.append(Entity(
        'license', 'License', 'Licenses', 'licenses', 'Management',
        [('License', [
            f('name', 'Name', required=True),
            f('software_id', 'Software', 'fk', fk='software', required=True),
            f('license_key', 'License key'),
            f('seats', 'Seats', 'number'),
            f('supplier_id', 'Supplier', 'fk', fk='suppliers'),
            f('purchase_date', 'Purchase date', 'date'),
            f('expire_date', 'Expiration date', 'date'),
            f('comment', 'Comments', 'textarea'),
        ])],
        ['name', 'software_id', 'seats', 'expire_date'], ['name', 'license_key'],
        filters=('software_id',),
    ))
    entities.append(Entity(
        'contract', 'Contract', 'Contracts', 'contracts', 'Management',
        [('Contract', [
            f('name', 'Name', required=True),
            f('number', 'Contract number'),
            f('supplier_id', 'Supplier', 'fk', fk='suppliers'),
            f('begin_date', 'Start date', 'date'),
            f('end_date', 'End date', 'date'),
            f('cost', 'Cost', 'number'),
            f('comment', 'Comments', 'textarea'),
        ])],
        ['name', 'number', 'supplier_id', 'begin_date', 'end_date'], ['name', 'number'],
    ))
    entities.append(Entity(
        'purchase_order', 'Purchase order', 'Purchase orders', 'purchase_orders', 'Management',
        [('Order', [
            f('number', 'Order number', required=True, unique=True),
            f('supplier_id', 'Supplier', 'fk', fk='suppliers'),
            f('order_date', 'Order date', 'date'),
            f('expected_date', 'Expected delivery', 'date'),
            f('status', 'Status', 'choice', choices=PO_STATUSES, default='Draft'),
            f('comment', 'Comments', 'textarea'),
        ])],
        ['number', 'supplier_id', 'order_date', 'expected_date', 'status'],
        ['number', 'comment'], title_field='number', sort='t.id DESC',
    ))
    entities.append(Entity(
        'audit', 'Audit', 'Audits', 'audits', 'Tools',
        [('Audit', [
            f('name', 'Name', required=True),
            f('location_id', 'Location', 'fk', fk='dd:location', required=True),
            f('status', 'Status', 'choice', choices=AUDIT_STATUSES, default='Open'),
            f('comment', 'Comments', 'textarea'),
        ])],
        ['name', 'location_id', 'status', 'date_added'], ['name'], sort='t.id DESC',
    ))
    entities.append(Entity(
        'supplier', 'Supplier', 'Suppliers', 'suppliers', 'Management',
        [('Supplier', [
            f('name', 'Name', required=True),
            f('contact', 'Contact person'),
            f('email', 'Email'),
            f('phone', 'Phone'),
            f('website', 'Website'),
            f('address', 'Address', 'textarea'),
            f('comment', 'Comments', 'textarea'),
        ])],
        ['name', 'contact', 'email', 'phone'], ['name', 'contact', 'email'],
    ))

    entities.append(Entity(
        'user', 'User', 'Users', 'users', 'Administration',
        [('User', [
            f('login', 'Login', required=True, unique=True),
            f('password', 'Password', 'password', required=True),
            f('realname', 'Last name'),
            f('firstname', 'First name'),
            f('email', 'Email'),
            f('phone', 'Phone'),
            f('role', 'Profile', 'choice', choices=[(r, r) for r in ROLES],
              default='self-service'),
            f('group_id', 'Group', 'fk', fk='groups'),
            f('active', 'Active', 'choice', choices=[(1, 'Yes'), (0, 'No')], default=1),
        ])],
        ['login', 'realname', 'firstname', 'email', 'role', 'active'],
        ['login', 'realname', 'firstname', 'email'],
        min_role='super-admin', title_field='login', sort='t.login COLLATE NOCASE',
    ))
    entities.append(Entity(
        'group', 'Group', 'Groups', 'usergroups', 'Administration',
        [('Group', [f('name', 'Name', required=True), f('comment', 'Comments', 'textarea')])],
        ['name', 'comment'], ['name'], min_role='super-admin',
    ))

    for kind, label, plural in [
        ('location', 'Location', 'Locations'),
        ('state', 'Status of items', 'Statuses of items'),
        ('manufacturer', 'Manufacturer', 'Manufacturers'),
        ('model', 'Model', 'Models'),
        ('ticket_category', 'Ticket category', 'Ticket categories'),
    ]:
        fields = [f('name', 'Name', required=True)]
        if kind in HIERARCHICAL_KINDS:
            fields.append(f('parent_id', 'Parent', 'fk', fk='dd:' + kind))
        fields.append(f('comment', 'Comments', 'textarea'))
        entities.append(Entity(
            kind, label, plural, 'dropdowns', 'Setup', [(label, fields)],
            ['completename' if kind in HIERARCHICAL_KINDS else 'name', 'comment'],
            ['name', 'comment'], min_role='super-admin', where={'kind': kind},
            sort='t.completename COLLATE NOCASE' if kind in HIERARCHICAL_KINDS
            else 't.name COLLATE NOCASE',
        ))
    return entities


ENTITIES = {e.key: e for e in _build()}
GROUPS = ['Assets', 'Assistance', 'Management', 'Tools', 'Administration', 'Setup']

# Columns that exist on a table but are not form fields.
EXTRA_COLUMNS = {
    'assets': [('itemtype', 'TEXT NOT NULL')],
    'dropdowns': [('kind', 'TEXT NOT NULL'), ('completename', 'TEXT')],
}

# Labels for list columns that are not form fields.
LIST_LABELS = {'completename': 'Complete name', 'date_added': 'Opened on'}
