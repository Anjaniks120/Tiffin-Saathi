import os, sqlite3, secrets, hashlib, hmac, time, json, math
from datetime import datetime, date, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo
import click
from flask import Flask, abort, g, jsonify, request, session, render_template
from werkzeug.middleware.proxy_fix import ProxyFix

ROOT = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get('TIFFIN_DB', os.path.join(ROOT, 'tiffin.db'))
TURSO_DATABASE_URL = os.environ.get('TURSO_DATABASE_URL', '').strip()
TURSO_AUTH_TOKEN = os.environ.get('TURSO_AUTH_TOKEN', '').strip()
if bool(TURSO_DATABASE_URL) != bool(TURSO_AUTH_TOKEN):
    raise RuntimeError('Set both TURSO_DATABASE_URL and TURSO_AUTH_TOKEN, or neither.')
REMOTE_DATABASE = bool(TURSO_DATABASE_URL and TURSO_AUTH_TOKEN)
if os.environ.get('VERCEL') and not REMOTE_DATABASE:
    raise RuntimeError('Vercel deployments require both TURSO_DATABASE_URL and TURSO_AUTH_TOKEN.')
TURSO_DRIVER = None
DB_ERRORS = (sqlite3.Error,)
DB_INTEGRITY_ERRORS = (sqlite3.IntegrityError,)
if REMOTE_DATABASE:
    try:
        import turso_serverless as TURSO_DRIVER
        from turso_serverless.dbapi import Error as TursoError, IntegrityError as TursoIntegrityError
    except ImportError as exc:
        raise RuntimeError('Turso credentials are configured but turso_serverless is not installed.') from exc
    DB_ERRORS = DB_ERRORS + (TursoError,)
    DB_INTEGRITY_ERRORS = DB_INTEGRITY_ERRORS + (TursoIntegrityError,)
APP_LOCATION = os.environ.get('APP_LOCATION', '').strip()
TZ = ZoneInfo('Asia/Kolkata')
PRODUCTION = (os.environ.get('TIFFIN_ENV', 'development').lower() == 'production'
              or bool(os.environ.get('VERCEL')) or REMOTE_DATABASE)
if PRODUCTION and not os.environ.get('SECRET_KEY'):
    raise RuntimeError('Set SECRET_KEY before starting in production.')
if PRODUCTION and len(os.environ['SECRET_KEY']) < 32:
    raise RuntimeError('Production SECRET_KEY must contain at least 32 characters.')
# Vercel serves files from public/ through its CDN. Using the same directory for
# Flask keeps /static URLs working during local development too.
app = Flask(__name__, static_folder=os.path.join(ROOT, 'public', 'static'), static_url_path='/static')
app.secret_key = os.environ.get('SECRET_KEY', 'local-dev-' + secrets.token_hex(16))
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_PATH='/',
                  SESSION_COOKIE_SECURE=PRODUCTION,
                  SESSION_COOKIE_NAME='__Host-tiffin_session' if PRODUCTION else 'tiffin_session',
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
                  SESSION_REFRESH_EACH_REQUEST=False, MAX_CONTENT_LENGTH=1024*1024)
try:
    TRUSTED_PROXY_HOPS = int(os.environ.get('TRUSTED_PROXY_HOPS', '0'))
except ValueError as exc:
    raise RuntimeError('TRUSTED_PROXY_HOPS must be an integer from 0 to 3.') from exc
if not 0 <= TRUSTED_PROXY_HOPS <= 3:
    raise RuntimeError('TRUSTED_PROXY_HOPS must be an integer from 0 to 3.')
if TRUSTED_PROXY_HOPS:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=TRUSTED_PROXY_HOPS, x_proto=TRUSTED_PROXY_HOPS)

@app.before_request
def protect_api_writes():
    if request.path.startswith('/api/') and request.method in ('POST','PUT','PATCH','DELETE'):
        expected=session.get('csrf_token','')
        supplied=request.headers.get('X-CSRF-Token','')
        if not expected or not supplied or not hmac.compare_digest(expected,supplied):
            return jsonify(error='Security token expired. Refresh the page and try again.'),403

@app.after_request
def security_headers(response):
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Referrer-Policy']='strict-origin-when-cross-origin'
    response.headers['Permissions-Policy']='camera=(), microphone=(), geolocation=(self)'
    response.headers['X-Permitted-Cross-Domain-Policies']='none'
    response.headers['Cross-Origin-Opener-Policy']='same-origin'
    response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; img-src 'self' https://images.unsplash.com https://upload.wikimedia.org data:; font-src 'self' https://fonts.gstatic.com; connect-src 'self'; frame-src https://www.openstreetmap.org; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    if request.path.startswith('/api/'): response.headers['Cache-Control']='no-store'
    if PRODUCTION: response.headers['Strict-Transport-Security']='max-age=31536000; includeSubDomains'
    return response

SCHEMA = '''
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL, phone TEXT DEFAULT '', password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('customer','admin','delivery')), created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS profiles(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, pg_name TEXT DEFAULT '', room TEXT DEFAULT '', address TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS meal_plans(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, name TEXT NOT NULL, start_date TEXT NOT NULL, weekly_json TEXT NOT NULL, total_estimate INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS meal_plans_user_idx ON meal_plans(user_id,updated_at);
CREATE TABLE IF NOT EXISTS addresses(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, label TEXT NOT NULL, pg_name TEXT NOT NULL, room TEXT NOT NULL, floor TEXT NOT NULL DEFAULT '', address TEXT NOT NULL, landmark TEXT NOT NULL DEFAULT '', contact_phone TEXT NOT NULL DEFAULT '', is_default INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS addresses_user_idx ON addresses(user_id,is_default,id);
CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS foods(id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL, price INTEGER NOT NULL, category_id INTEGER REFERENCES categories(id), meal TEXT NOT NULL, image TEXT NOT NULL, available INTEGER DEFAULT 1, prep_minutes INTEGER DEFAULT 20, vegetarian INTEGER DEFAULT 1, subcategory TEXT NOT NULL DEFAULT '', stock INTEGER DEFAULT NULL CHECK(stock IS NULL OR stock>=0));
CREATE TABLE IF NOT EXISTS slots(id INTEGER PRIMARY KEY, meal TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, capacity INTEGER NOT NULL DEFAULT 30, cutoff_minutes INTEGER NOT NULL DEFAULT 60, active INTEGER DEFAULT 1, UNIQUE(meal,start,end));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, user_id INTEGER NOT NULL REFERENCES users(id), status TEXT NOT NULL DEFAULT 'Pending', payment_method TEXT NOT NULL, payment_status TEXT NOT NULL, delivery_date TEXT NOT NULL, slot_id INTEGER NOT NULL REFERENCES slots(id), customer_name TEXT NOT NULL, phone TEXT NOT NULL, pg_name TEXT NOT NULL, room TEXT NOT NULL, address TEXT NOT NULL, subtotal INTEGER NOT NULL, delivery_fee INTEGER NOT NULL, total INTEGER NOT NULL, coupon_code TEXT NOT NULL DEFAULT '', discount INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS orders_schedule_idx ON orders(delivery_date,slot_id,status);
CREATE TABLE IF NOT EXISTS order_items(id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders(id) ON DELETE CASCADE, food_id INTEGER REFERENCES foods(id), food_name TEXT NOT NULL, price INTEGER NOT NULL, quantity INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders(id), method TEXT NOT NULL, status TEXT NOT NULL, amount INTEGER NOT NULL, reference TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS assignments(order_id INTEGER PRIMARY KEY REFERENCES orders(id) ON DELETE CASCADE, delivery_id INTEGER REFERENCES users(id), picked_at TEXT, delivered_at TEXT, cod_collected INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS delivery_locations(order_id INTEGER PRIMARY KEY REFERENCES assignments(order_id) ON DELETE CASCADE, latitude REAL NOT NULL CHECK(latitude BETWEEN -90 AND 90), longitude REAL NOT NULL CHECK(longitude BETWEEN -180 AND 180), accuracy_m REAL CHECK(accuracy_m IS NULL OR accuracy_m BETWEEN 0 AND 10000), updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS login_attempts(identifier_hash TEXT NOT NULL, attempted_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS login_attempts_lookup_idx ON login_attempts(identifier_hash,attempted_at);
CREATE TABLE IF NOT EXISTS favorites(user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, food_id INTEGER NOT NULL REFERENCES foods(id) ON DELETE CASCADE, created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(user_id,food_id));
CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, order_id INTEGER REFERENCES orders(id) ON DELETE CASCADE, kind TEXT NOT NULL, message TEXT NOT NULL, read_at TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS notifications_user_idx ON notifications(user_id,read_at,created_at);
CREATE TABLE IF NOT EXISTS coupons(id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('percent','fixed')), amount INTEGER NOT NULL, min_order INTEGER NOT NULL DEFAULT 0, max_discount INTEGER, max_uses INTEGER, expires_at TEXT, customer_id INTEGER REFERENCES users(id), active INTEGER NOT NULL DEFAULT 1, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS coupon_redemptions(id INTEGER PRIMARY KEY, coupon_id INTEGER NOT NULL REFERENCES coupons(id), user_id INTEGER NOT NULL REFERENCES users(id), order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id), discount INTEGER NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, food_id INTEGER NOT NULL REFERENCES foods(id) ON DELETE CASCADE, order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE, rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5), body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending','Published','Rejected')), created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(user_id,food_id,order_id));
CREATE INDEX IF NOT EXISTS reviews_food_status_idx ON reviews(food_id,status,created_at);
CREATE TABLE IF NOT EXISTS support_tickets(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, order_id INTEGER REFERENCES orders(id), subject TEXT NOT NULL, message TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Open' CHECK(status IN ('Open','In progress','Resolved','Closed')), admin_reply TEXT NOT NULL DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS support_tickets_user_idx ON support_tickets(user_id,created_at);
'''

def apply_runtime_migrations(conn):
    food_columns={row[1] for row in conn.execute('PRAGMA table_info(foods)')}
    if 'subcategory' not in food_columns:
        conn.execute("ALTER TABLE foods ADD COLUMN subcategory TEXT NOT NULL DEFAULT ''")
    if 'stock' not in food_columns:
        conn.execute('ALTER TABLE foods ADD COLUMN stock INTEGER DEFAULT NULL')
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='orders'").fetchone():
        order_columns={row[1] for row in conn.execute('PRAGMA table_info(orders)')}
        if 'coupon_code' not in order_columns: conn.execute("ALTER TABLE orders ADD COLUMN coupon_code TEXT NOT NULL DEFAULT ''")
        if 'discount' not in order_columns: conn.execute('ALTER TABLE orders ADD COLUMN discount INTEGER NOT NULL DEFAULT 0')
    conn.execute('CREATE TABLE IF NOT EXISTS favorites(user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, food_id INTEGER NOT NULL REFERENCES foods(id) ON DELETE CASCADE, created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(user_id,food_id))')
    conn.execute('CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, order_id INTEGER REFERENCES orders(id) ON DELETE CASCADE, kind TEXT NOT NULL, message TEXT NOT NULL, read_at TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)')
    conn.execute('CREATE INDEX IF NOT EXISTS notifications_user_idx ON notifications(user_id,read_at,created_at)')
    conn.execute('CREATE TABLE IF NOT EXISTS addresses(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, label TEXT NOT NULL, pg_name TEXT NOT NULL, room TEXT NOT NULL, floor TEXT NOT NULL DEFAULT \'\', address TEXT NOT NULL, landmark TEXT NOT NULL DEFAULT \'\', contact_phone TEXT NOT NULL DEFAULT \'\', is_default INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP)')
    conn.execute('CREATE INDEX IF NOT EXISTS addresses_user_idx ON addresses(user_id,is_default,id)')
    conn.execute("CREATE TABLE IF NOT EXISTS meal_plans(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, name TEXT NOT NULL, start_date TEXT NOT NULL, weekly_json TEXT NOT NULL, total_estimate INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    conn.execute('CREATE INDEX IF NOT EXISTS meal_plans_user_idx ON meal_plans(user_id,updated_at)')
    conn.execute("CREATE TABLE IF NOT EXISTS coupons(id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('percent','fixed')), amount INTEGER NOT NULL, min_order INTEGER NOT NULL DEFAULT 0, max_discount INTEGER, max_uses INTEGER, expires_at TEXT, customer_id INTEGER REFERENCES users(id), active INTEGER NOT NULL DEFAULT 1, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    coupon_columns={row[1] for row in conn.execute('PRAGMA table_info(coupons)')}
    if 'expires_at' not in coupon_columns:conn.execute('ALTER TABLE coupons ADD COLUMN expires_at TEXT')
    if 'customer_id' not in coupon_columns:conn.execute('ALTER TABLE coupons ADD COLUMN customer_id INTEGER REFERENCES users(id)')
    conn.execute('CREATE TABLE IF NOT EXISTS coupon_redemptions(id INTEGER PRIMARY KEY, coupon_id INTEGER NOT NULL REFERENCES coupons(id), user_id INTEGER NOT NULL REFERENCES users(id), order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id), discount INTEGER NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP)')
    conn.execute("CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, food_id INTEGER NOT NULL REFERENCES foods(id) ON DELETE CASCADE, order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE, rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5), body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending','Published','Rejected')), created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(user_id,food_id,order_id))")
    conn.execute('CREATE INDEX IF NOT EXISTS reviews_food_status_idx ON reviews(food_id,status,created_at)')
    conn.execute("CREATE TABLE IF NOT EXISTS support_tickets(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, order_id INTEGER REFERENCES orders(id), subject TEXT NOT NULL, message TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Open' CHECK(status IN ('Open','In progress','Resolved','Closed')), admin_reply TEXT NOT NULL DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    conn.execute('CREATE INDEX IF NOT EXISTS support_tickets_user_idx ON support_tickets(user_id,created_at)')
    conn.execute('CREATE TABLE IF NOT EXISTS delivery_locations(order_id INTEGER PRIMARY KEY REFERENCES assignments(order_id) ON DELETE CASCADE, latitude REAL NOT NULL CHECK(latitude BETWEEN -90 AND 90), longitude REAL NOT NULL CHECK(longitude BETWEEN -180 AND 180), accuracy_m REAL CHECK(accuracy_m IS NULL OR accuracy_m BETWEEN 0 AND 10000), updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')

def connect_database():
    """Open one request-scoped DB-API connection for local SQLite or Turso."""
    if REMOTE_DATABASE:
        conn = TURSO_DRIVER.connect(TURSO_DATABASE_URL, auth_token=TURSO_AUTH_TOKEN)
        # The driver's own Row supports both numeric/name lookup and keys(),
        # which this app uses for row[0], row['name'] and dict(row).
        conn.row_factory = TURSO_DRIVER.Row
        # Foreign keys are connection-scoped in SQLite-compatible engines.
        conn.execute('PRAGMA foreign_keys=ON')
        enabled = conn.execute('PRAGMA foreign_keys').fetchone()[0]
        if enabled != 1:
            conn.close()
            raise RuntimeError('The configured Turso database does not enable foreign-key enforcement.')
        # Turso's remote SQL endpoint rejects PRAGMA busy_timeout. Keep this
        # connection-local SQLite setting only on the local adapter below.
        return conn
    conn = sqlite3.connect(DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    # SQLite supports this per-connection setting; never send it to Turso.
    conn.execute('PRAGMA busy_timeout=10000')
    return conn

def db():
    if 'db' not in g:
        g.db = connect_database()
    return g.db

@app.teardown_appcontext
def close_db(_=None):
    conn = g.pop('db', None)
    if conn: conn.close()

def pw_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 240000).hex()
    return salt + '$' + digest

def pw_ok(password, stored):
    salt, digest = stored.split('$', 1)
    return hmac.compare_digest(pw_hash(password, salt).split('$', 1)[1], digest)

def login_identifier(kind, value):
    key=app.secret_key.encode() if isinstance(app.secret_key,str) else app.secret_key
    return hmac.new(key, f'{kind}:{value}'.encode(), hashlib.sha256).hexdigest()

def seed():
    if REMOTE_DATABASE:
        raise RuntimeError('Demo seeding and schema migration are disabled for remote Turso databases.')
    os.makedirs(os.path.dirname(os.path.abspath(DB)), exist_ok=True)
    conn = sqlite3.connect(DB)
    conn.execute('PRAGMA busy_timeout=10000')
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA synchronous=FULL')
    conn.executescript(SCHEMA)
    apply_runtime_migrations(conn)
    if conn.execute('SELECT count(*) FROM users').fetchone()[0] == 0:
        if not PRODUCTION:
            users = [('Aarav Sharma','admin@example.com','9876500001','admin123','admin'),('Riya Patel','customer@example.com','9876500002','customer123','customer'),('Kabir Singh','delivery@example.com','9876500003','delivery123','delivery')]
            for n,e,p,pw,r in users:
                cur=conn.execute('INSERT INTO users(name,email,phone,password_hash,role) VALUES(?,?,?,?,?)',(n,e,p,pw_hash(pw),r))
                if r=='customer': conn.execute('INSERT INTO profiles(user_id,pg_name,room,address) VALUES(?,?,?,?)',(cur.lastrowid,'Maple Residency','B-204','42 College Road, Pune'))
        if conn.execute('SELECT count(*) FROM categories').fetchone()[0] == 0:
            cats=['Breakfast','Lunch','Dinner','Healthy Meals','Salads','Snacks','Beverages','Special Combos']
            ids={n:conn.execute('INSERT INTO categories(name) VALUES(?)',(n,)).lastrowid for n in cats}
            foods=[('Poha','Flattened rice, peanuts, curry leaves & lime',55,'Breakfast','Breakfast','#e8b85a'),('Idli Sambar','Soft idlis with homestyle sambar',65,'Breakfast','Breakfast','#e6d6ac'),('Aloo Paratha','Whole wheat paratha, curd & pickle',75,'Breakfast','Breakfast','#de9653'),('Veg Sandwich','Toasted garden vegetable sandwich',69,'Breakfast','Snacks','#83a873'),('Masala Dosa','Crisp dosa with potato masala',89,'Breakfast','Breakfast','#d9a453'),('Veg Thali','Dal, seasonal sabzi, rice, roti & salad',139,'Lunch','Special Combos','#d77b4c'),('Dal Rice','Comforting dal tadka with steamed rice',99,'Lunch','Lunch','#dda452'),('Paneer Thali','Paneer curry, dal, rice, roti & salad',169,'Lunch','Special Combos','#bd7852'),('Rajma Chawal','Slow-cooked rajma with rice',109,'Lunch','Lunch','#bb7050'),('Chapati Sabzi','Two rotis with fresh seasonal sabzi',95,'Lunch','Lunch','#d29a5b'),('Roti Sabzi','Three rotis with homestyle curry',119,'Dinner','Dinner','#bd8053'),('Paneer Rice Bowl','Paneer tikka, rice & mint yogurt',149,'Dinner','Healthy Meals','#bd7351'),('Veg Pulao','Basmati rice with garden vegetables',109,'Dinner','Dinner','#c9a05b'),('Dal Khichdi','Moong dal khichdi with ghee tadka',99,'Dinner','Dinner','#d7a85e'),('Garden Salad','Crisp greens, cucumber & lemon dressing',89,'All Day','Salads','#78a276'),('Fruit Salad','Seasonal fruit with a hint of mint',79,'All Day','Salads','#d88c63'),('Sprouts Salad','Sprouted beans with crunchy vegetables and lemon dressing',85,'All Day','Healthy Meals','#8ba866'),('Paneer & Greens Bowl','Paneer, dal, rice and greens',159,'Lunch','Healthy Meals','#a88c62'),('Veg Bowl','Balanced grains, greens and roasted veg',129,'All Day','Healthy Meals','#9b9b67'),('Masala Chai','Freshly brewed ginger masala chai',25,'All Day','Beverages','#b67d4f'),('Samosa Pair','Two flaky potato samosas with chutney',39,'All Day','Snacks','#d39b50'),('Hostel Combo','Thali, salad and a drink',179,'Lunch','Special Combos','#c78052')]
            for n,desc,price,meal,cat,color in foods:
                conn.execute('INSERT INTO foods(name,description,price,category_id,meal,image) VALUES(?,?,?,?,?,?)',(n,desc,price,ids[cat],meal,color))
            for meal, starts in [('Breakfast',['07:00','07:30','08:00','08:30']),('Lunch',['12:00','12:30','13:00','13:30']),('Dinner',['19:00','19:30','20:00','20:30'])]:
                for st in starts:
                    h,m=map(int,st.split(':')); end=f'{(h+(m+30)//60)%24:02d}:{(m+30)%60:02d}'
                    conn.execute('INSERT INTO slots(meal,start,end) VALUES(?,?,?)',(meal,st,end))
        for k,v in [('advance_days','14'),('delivery_fee','15'),('cancel_cutoff_minutes','120')]: conn.execute('INSERT OR IGNORE INTO settings VALUES(?,?)',(k,v))
    subcategories={'Poha':'Light Breakfast','Idli Sambar':'South Indian Breakfast','Aloo Paratha':'North Indian Breakfast','Veg Sandwich':'Quick Bites','Masala Dosa':'South Indian Breakfast','Veg Thali':'Indian Thali','Dal Rice':'Rice Meals','Paneer Thali':'Indian Thali','Rajma Chawal':'Rice Meals','Chapati Sabzi':'North Indian Meals','Roti Sabzi':'Regular Dinner','Paneer Rice Bowl':'Rice Bowls','Veg Pulao':'Rice Meals','Dal Khichdi':'Light Dinner','Garden Salad':'Fresh Salads','Fruit Salad':'Fruit Salads','Sprouts Salad':'Sprout Salads','Paneer & Greens Bowl':'Balanced Bowls','Veg Bowl':'Balanced Bowls','Masala Chai':'Tea & Coffee','Samosa Pair':'Evening Snacks','Hostel Combo':'Meal Combos'}
    for food_name, subcategory in subcategories.items():
        conn.execute('UPDATE foods SET subcategory=? WHERE name=? AND (subcategory IS NULL OR subcategory=\'\')',(subcategory,food_name))
    conn.execute("UPDATE foods SET name='Paneer & Greens Bowl' WHERE name='Protein Meal'")
    conn.execute("UPDATE foods SET description='Sprouted beans with crunchy vegetables and lemon dressing' WHERE name='Sprouts Salad' AND description LIKE 'Protein-rich%'")
    conn.commit(); conn.close()

def current_user():
    if 'user_id' not in session: return None
    return db().execute('SELECT id,name,email,phone,role FROM users WHERE id=?',(session['user_id'],)).fetchone()

def auth(role=None):
    def deco(fn):
        @wraps(fn)
        def wrapped(*args,**kwargs):
            u=current_user()
            if not u: return jsonify(error='Please sign in to continue.'),401
            if role and u['role']!=role: return jsonify(error='You do not have access to this action.'),403
            g.user=u
            return fn(*args,**kwargs)
        return wrapped
    return deco

def json_body(): return request.get_json(silent=True) or {}
def err(msg,status=400): return jsonify(error=msg),status
def money(n): return int(n)
def coupon_discount(conn, code, user_id, subtotal):
    code=str(code or '').strip().upper()
    if not code:return '',0
    coupon=conn.execute('SELECT * FROM coupons WHERE code=? AND active=1',(code,)).fetchone()
    if not coupon:raise ValueError('That coupon is invalid or inactive.')
    if coupon['expires_at'] and datetime.now(TZ).date().isoformat()>coupon['expires_at']:raise ValueError('That coupon has expired.')
    if coupon['customer_id'] is not None and coupon['customer_id']!=user_id:raise ValueError('That coupon is not available for your account.')
    if subtotal<coupon['min_order']:raise ValueError(f"Add at least ₹{coupon['min_order']} of food to use {code}.")
    if coupon['max_uses'] is not None and conn.execute('SELECT count(*) FROM coupon_redemptions WHERE coupon_id=?',(coupon['id'],)).fetchone()[0]>=coupon['max_uses']:raise ValueError('That coupon has reached its use limit.')
    if conn.execute('SELECT 1 FROM coupon_redemptions WHERE coupon_id=? AND user_id=?',(coupon['id'],user_id)).fetchone():raise ValueError('You have already used that coupon.')
    discount=(subtotal*coupon['amount']//100 if coupon['kind']=='percent' else coupon['amount'])
    if coupon['max_discount'] is not None:discount=min(discount,coupon['max_discount'])
    return code,min(subtotal,max(0,discount))

def order_dict(row):
    d=dict(row); d['items']=[dict(x) for x in db().execute('SELECT food_id,food_name name,price,quantity FROM order_items WHERE order_id=?',(d['id'],))]
    d['slot']=db().execute('SELECT meal,start,end FROM slots WHERE id=?',(d['slot_id'],)).fetchone()
    d['slot']=dict(d['slot']) if d['slot'] else None
    return d

def release_order_resources(conn, order_id):
    for item in conn.execute('SELECT food_id,quantity FROM order_items WHERE order_id=?',(order_id,)):
        if item['food_id'] is not None:conn.execute('UPDATE foods SET stock=stock+? WHERE id=? AND stock IS NOT NULL',(item['quantity'],item['food_id']))
    conn.execute('DELETE FROM coupon_redemptions WHERE order_id=?',(order_id,))

ADMIN_ORDER_TRANSITIONS = {
    'Pending': 'Confirmed',
    'Confirmed': 'Preparing',
    'Preparing': 'Ready for Pickup',
}
ADMIN_CANCELLABLE_STATUSES = {'Pending', 'Confirmed', 'Preparing', 'Ready for Pickup'}

def cancel_order_in_transaction(conn, order, notify_user_id):
    """Cancel one un-dispatched order while its caller holds a write transaction."""
    if order['status'] not in ADMIN_CANCELLABLE_STATUSES:
        raise ValueError('Only orders that have not left for delivery can be cancelled.')
    updated=conn.execute("UPDATE orders SET status='Cancelled' WHERE id=? AND status=?",(order['id'],order['status']))
    if updated.rowcount!=1:
        raise ValueError('The order status changed. Refresh and try again.')
    release_order_resources(conn,order['id'])
    if order['payment_status']=='Paid (Test)':
        conn.execute("UPDATE orders SET payment_status='Refunded (Simulated)' WHERE id=?",(order['id'],))
        conn.execute("UPDATE payments SET status='Refunded (Simulated)' WHERE order_id=?",(order['id'],))
    conn.execute('INSERT INTO notifications(user_id,order_id,kind,message) VALUES(?,?,?,?)',
                 (notify_user_id,order['id'],'order_cancelled',f'Order {order["code"]} was cancelled.'))

def idempotent_order_code(user_id, key):
    secret=app.secret_key.encode() if isinstance(app.secret_key,str) else app.secret_key
    digest=hmac.new(secret,f'order:{user_id}:{key}'.encode(),hashlib.sha256).hexdigest()[:20].upper()
    return 'TF-'+digest

@app.get('/')
def home(): return render_template('index.html', app_location=APP_LOCATION, menu_page=False, menu_category='')

def category_slug(name):
    slug='-'.join(part for part in ''.join(ch.lower() if ch.isalnum() else ' ' for ch in name).split())
    return {'healthy-meals':'healthy','special-combos':'combos'}.get(slug,slug)

@app.get('/menu')
@app.get('/menu/<slug>')
def menu_page(slug=None):
    category_name=''
    if slug:
        rows=db().execute('SELECT name FROM categories ORDER BY id').fetchall()
        category_name=next((row['name'] for row in rows if category_slug(row['name'])==slug), '')
        if not category_name: abort(404)
    return render_template('index.html',app_location=APP_LOCATION,menu_page=True,menu_category=category_name)

@app.get('/healthz')
def healthz():
    try: db().execute('SELECT 1').fetchone()
    except DB_ERRORS: return jsonify(status='unhealthy'),503
    return jsonify(status='ok')

@app.cli.command('backup-db')
@click.option('--keep', default=14, type=click.IntRange(1,90), show_default=True,
              help='Number of newest backups to retain.')
def backup_db(keep):
    """Create an integrity-checked, consistent SQLite backup."""
    if REMOTE_DATABASE:
        raise click.ClickException('backup-db is for local SQLite files; use Turso managed backups for a remote database.')
    backup_dir=os.path.abspath(os.environ.get('TIFFIN_BACKUP_DIR',os.path.join(os.path.dirname(DB),'backups')))
    os.makedirs(backup_dir,exist_ok=True)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    name=f'tiffin-{stamp}-{secrets.token_hex(3)}.sqlite3'
    target=os.path.join(backup_dir,name); temporary=target+'.tmp'
    source=None; destination=None
    try:
        source=sqlite3.connect(DB,timeout=30)
        destination=sqlite3.connect(temporary,timeout=30)
        source.backup(destination,pages=256,sleep=0.05)
        check=destination.execute('PRAGMA integrity_check').fetchone()[0]
        if check!='ok':raise click.ClickException(f'Backup integrity check failed: {check}')
        destination.close();destination=None;source.close();source=None
        os.replace(temporary,target)
        backups=sorted((os.path.join(backup_dir,n) for n in os.listdir(backup_dir)
                        if n.startswith('tiffin-') and n.endswith('.sqlite3') and os.path.isfile(os.path.join(backup_dir,n))),reverse=True)
        for old in backups[keep:]:os.remove(old)
        click.echo(f'Backup created and verified: {target}')
    except (OSError,) + DB_ERRORS as exc:
        raise click.ClickException(f'Could not create database backup: {exc}') from exc
    finally:
        if destination:destination.close()
        if source:source.close()
        if os.path.exists(temporary):os.remove(temporary)

@app.cli.command('create-admin')
@click.option('--email', prompt=True)
@click.option('--name', prompt='Admin name')
def create_admin(email, name):
    """Create a production admin account without shipping demo credentials."""
    password=click.prompt('Password', hide_input=True, confirmation_prompt=True)
    if len(password)<12: raise click.ClickException('Use a password with at least 12 characters.')
    email=email.lower().strip()
    c=connect_database()
    try:
        c.execute('INSERT INTO users(name,email,password_hash,role) VALUES(?,?,?,\'admin\')',(name.strip(),email,pw_hash(password)))
        c.commit()
    except DB_INTEGRITY_ERRORS as e:
        raise click.ClickException('That email already has an account.') from e
    finally:c.close()
    click.echo(f'Admin account created for {email}.')

@app.get('/api/me')
def me():
    if not session.get('csrf_token'): session['csrf_token']=secrets.token_urlsafe(32)
    u=current_user()
    if not u:return jsonify(user=None,csrfToken=session['csrf_token'],demoMode=not PRODUCTION)
    d=dict(u); p=db().execute('SELECT * FROM profiles WHERE user_id=?',(u['id'],)).fetchone(); d['profile']=dict(p) if p else {}
    return jsonify(user=d,csrfToken=session['csrf_token'],demoMode=not PRODUCTION)

@app.get('/api/config')
def public_config():
    c=db()
    return jsonify(delivery_fee=int(c.execute("SELECT value FROM settings WHERE key='delivery_fee'").fetchone()['value']),
                   advance_days=int(c.execute("SELECT value FROM settings WHERE key='advance_days'").fetchone()['value']),
                   test_payments_enabled=not PRODUCTION)

@app.post('/api/register')
def register():
    b=json_body(); name=str(b.get('name','')).strip(); email=str(b.get('email','')).lower().strip(); password=str(b.get('password',''))
    if len(name)<2 or '@' not in email or len(password)<8:return err('Enter your name, a valid email and a password of at least 8 characters.')
    c=db()
    try:
        cur=c.execute('INSERT INTO users(name,email,phone,password_hash,role) VALUES(?,?,?,?,\'customer\')',(name,email,str(b.get('phone','')),pw_hash(password)))
        c.execute('INSERT INTO profiles(user_id,pg_name,room,address) VALUES(?,?,?,?)',(cur.lastrowid,'','',''))
        c.commit(); session.clear(); session.permanent=True; session['user_id']=cur.lastrowid; session['csrf_token']=secrets.token_urlsafe(32)
    except DB_INTEGRITY_ERRORS:return err('An account with that email already exists.',409)
    return jsonify(ok=True,csrfToken=session['csrf_token'])

@app.post('/api/login')
def login():
    b=json_body(); email=str(b.get('email','')).lower().strip(); c=db(); now=int(time.time()); window=now-900
    email_key=login_identifier('email',email); ip_key=login_identifier('ip',request.remote_addr or 'unknown')
    c.execute('DELETE FROM login_attempts WHERE attempted_at<?',(now-86400,))
    email_attempts=c.execute('SELECT count(*) FROM login_attempts WHERE identifier_hash=? AND attempted_at>?',(email_key,window)).fetchone()[0]
    ip_attempts=c.execute('SELECT count(*) FROM login_attempts WHERE identifier_hash=? AND attempted_at>?',(ip_key,window)).fetchone()[0]
    if email_attempts>=10 or ip_attempts>=60:
        c.commit();return err('Too many sign-in attempts. Please wait 15 minutes and try again.',429)
    u=c.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
    if not u or not pw_ok(str(b.get('password','')),u['password_hash']):
        c.executemany('INSERT INTO login_attempts(identifier_hash,attempted_at) VALUES(?,?)',[(email_key,now),(ip_key,now)])
        c.commit();return err('Email or password is incorrect.',401)
    c.execute('DELETE FROM login_attempts WHERE identifier_hash IN (?,?)',(email_key,ip_key));c.commit()
    session.clear(); session.permanent=True; session['user_id']=u['id']; session['csrf_token']=secrets.token_urlsafe(32); return jsonify(ok=True,csrfToken=session['csrf_token'])

@app.post('/api/logout')
def logout():
    session.clear(); session['csrf_token']=secrets.token_urlsafe(32)
    return jsonify(ok=True,csrfToken=session['csrf_token'])

@app.get('/api/foods')
def foods():
    items=[]
    for row in db().execute("SELECT f.*,CASE WHEN f.available=1 AND (f.stock IS NULL OR f.stock>0) THEN 1 ELSE 0 END AS available_for_order,CASE WHEN f.available=1 AND f.stock=0 THEN 1 ELSE 0 END AS out_of_stock,c.name category,(SELECT count(*) FROM reviews r WHERE r.food_id=f.id AND r.status='Published') AS rating_count,(SELECT round(avg(r.rating),1) FROM reviews r WHERE r.food_id=f.id AND r.status='Published') AS rating_average,(SELECT coalesce(sum(oi.quantity),0) FROM order_items oi JOIN orders o ON o.id=oi.order_id WHERE oi.food_id=f.id AND o.status='Delivered') AS sales_count FROM foods f JOIN categories c ON c.id=f.category_id ORDER BY f.id"):
        item=dict(row);item['available']=item.pop('available_for_order');items.append(item)
    best=max((row['sales_count'] for row in items),default=0)
    for item in items:item['bestseller']=bool(best and item['sales_count']==best)
    return jsonify(items=items,categories=[x['name'] for x in db().execute('SELECT name FROM categories ORDER BY id')])

@app.get('/api/reviews')
def recent_reviews():
    rows=db().execute("SELECT r.rating,r.body,r.created_at,f.name food_name,CASE WHEN instr(u.name,' ')>0 THEN substr(u.name,1,instr(u.name,' ')-1) ELSE u.name END customer_name FROM reviews r JOIN users u ON u.id=r.user_id JOIN foods f ON f.id=r.food_id WHERE r.status='Published' ORDER BY r.created_at DESC LIMIT 6")
    return jsonify(reviews=[dict(row) for row in rows])

@app.post('/api/coupons/quote')
@auth('customer')
def coupon_quote():
    b=json_body(); rows=b.get('items',[])
    if not isinstance(rows,list) or not rows:return err('Add menu items before applying a coupon.')
    c=db(); subtotal=0
    try:
        for item in rows:
            fid=int(item['id']); qty=int(item['quantity'])
            if not 1<=qty<=20:raise ValueError('Quantity must be between 1 and 20.')
            food=c.execute('SELECT price,available,stock FROM foods WHERE id=?',(fid,)).fetchone()
            if not food or not food['available']:raise ValueError('A selected item is no longer available.')
            if food['stock'] is not None and food['stock']<qty:raise ValueError('There is not enough stock for a selected item.')
            subtotal+=food['price']*qty
        code,discount=coupon_discount(c,b.get('code'),g.user['id'],subtotal)
    except (ValueError,TypeError,KeyError) as exc:return err(str(exc))
    fee=int(c.execute("SELECT value FROM settings WHERE key='delivery_fee'").fetchone()['value'])
    return jsonify(code=code,subtotal=subtotal,discount=discount,delivery_fee=fee,total=subtotal-discount+fee)

@app.get('/api/favorites')
@auth('customer')
def list_favorites():
    return jsonify(ids=[row['food_id'] for row in db().execute('SELECT food_id FROM favorites WHERE user_id=? ORDER BY created_at DESC',(g.user['id'],))])

@app.get('/api/foods/<int:food_id>/reviews')
def food_reviews(food_id):
    c=db()
    if not c.execute('SELECT id FROM foods WHERE id=?',(food_id,)).fetchone():return err('Menu item not found.',404)
    rows=c.execute("SELECT r.id,r.rating,r.body,r.created_at,CASE WHEN instr(u.name,' ')>0 THEN substr(u.name,1,instr(u.name,' ')-1) ELSE u.name END customer_name FROM reviews r JOIN users u ON u.id=r.user_id WHERE r.food_id=? AND r.status='Published' ORDER BY r.created_at DESC LIMIT 30",(food_id,))
    return jsonify(reviews=[dict(row) for row in rows])

@app.post('/api/orders/<int:oid>/reviews')
@auth('customer')
def add_review(oid):
    b=json_body()
    try:food_id=int(b.get('food_id'));rating=int(b.get('rating'))
    except (TypeError,ValueError):return err('Choose a menu item and a rating from 1 to 5.')
    body=str(b.get('body','')).strip()
    if not 1<=rating<=5 or not 3<=len(body)<=800:return err('Reviews need a 1–5 rating and a comment of 3–800 characters.')
    c=db();order=c.execute("SELECT id FROM orders WHERE id=? AND user_id=? AND status='Delivered'",(oid,g.user['id'])).fetchone()
    if not order:return err('Reviews are available only for your delivered orders.',403)
    item=c.execute('SELECT 1 FROM order_items WHERE order_id=? AND food_id=?',(oid,food_id)).fetchone()
    if not item:return err('That item was not part of this order.',403)
    try:
        cur=c.execute('INSERT INTO reviews(user_id,food_id,order_id,rating,body) VALUES(?,?,?,?,?)',(g.user['id'],food_id,oid,rating,body));c.commit()
    except DB_INTEGRITY_ERRORS:return err('You have already reviewed this item from that order.',409)
    return jsonify(id=cur.lastrowid,status='Pending'),201

@app.put('/api/favorites/<int:food_id>')
@auth('customer')
def add_favorite(food_id):
    c=db()
    if not c.execute('SELECT id FROM foods WHERE id=? AND available=1',(food_id,)).fetchone():return err('This meal is not available to save.',404)
    c.execute('INSERT OR IGNORE INTO favorites(user_id,food_id) VALUES(?,?)',(g.user['id'],food_id));c.commit();return jsonify(ok=True)

@app.delete('/api/favorites/<int:food_id>')
@auth('customer')
def remove_favorite(food_id):
    db().execute('DELETE FROM favorites WHERE user_id=? AND food_id=?',(g.user['id'],food_id));db().commit();return jsonify(ok=True)

@app.get('/api/slots')
def slots():
    d=request.args.get('date',''); meal=request.args.get('meal','')
    try: day=date.fromisoformat(d)
    except ValueError:return err('Choose a valid delivery date.')
    now=datetime.now(TZ); today=now.date(); advance=int(db().execute("SELECT value FROM settings WHERE key='advance_days'").fetchone()['value'])
    if day<today or day>today+timedelta(days=advance):return jsonify(slots=[])
    results=[]
    for s in db().execute('SELECT * FROM slots WHERE meal=? AND active=1 ORDER BY start',(meal,)):
        start=datetime.combine(day,datetime.strptime(s['start'],'%H:%M').time(),TZ)
        if start <= now+timedelta(minutes=s['cutoff_minutes']): continue
        used=db().execute("SELECT count(*) n FROM orders WHERE slot_id=? AND delivery_date=? AND status NOT IN ('Cancelled','Rejected')",(s['id'],d)).fetchone()['n']
        results.append({**dict(s),'remaining':max(0,s['capacity']-used),'full':used>=s['capacity']})
    return jsonify(slots=results)

@app.post('/api/orders')
@auth('customer')
def create_order():
    b=json_body(); c=db()
    try:
        request_key=b.get('idempotency_key')
        if not isinstance(request_key,str) or not 16<=len(request_key)<=128 or not request_key.replace('-','').replace('_','').isalnum():
            return err('Refresh checkout and try placing the order again with a valid request key.')
        code=idempotent_order_code(g.user['id'],request_key)
        c.execute('BEGIN IMMEDIATE')
        existing=c.execute('SELECT * FROM orders WHERE code=?',(code,)).fetchone()
        if existing:
            if existing['user_id']!=g.user['id']:
                c.rollback();return err('This checkout request key has already been used.',409)
            c.commit()
            return jsonify(order=order_dict(existing),payment_message=('Test payment approved. No money was charged.' if existing['payment_status']=='Paid (Test)' else ('Test payment declined. No money was charged.' if existing['payment_status']=='Failed (Test)' else 'Pay cash on delivery.')),duplicate=True),200
        day=date.fromisoformat(str(b.get('date',''))); slot_id=int(b.get('slot_id')); rows=b.get('items',[])
        if not isinstance(rows,list) or not rows or len(rows)>40:return err('Add between 1 and 40 menu items.')
        s=c.execute('SELECT * FROM slots WHERE id=? AND active=1',(slot_id,)).fetchone()
        if not s:return err('That delivery slot is no longer available.')
        now=datetime.now(TZ); start=datetime.combine(day,datetime.strptime(s['start'],'%H:%M').time(),TZ)
        advance=int(c.execute("SELECT value FROM settings WHERE key='advance_days'").fetchone()['value'])
        if day<now.date() or day>now.date()+timedelta(days=advance):return err('That delivery date is outside the booking window.')
        if start<=now+timedelta(minutes=s['cutoff_minutes']):return err('The booking cut-off for that slot has passed.')
        if b.get('meal')!=s['meal']:return err('The selected slot does not match this meal.')
        used=c.execute("SELECT count(*) n FROM orders WHERE slot_id=? AND delivery_date=? AND status NOT IN ('Cancelled','Rejected')",(slot_id,day.isoformat())).fetchone()['n']
        if used>=s['capacity']:c.rollback();return err('That slot just filled up. Please choose another.',409)
        subtotal=0; checked=[]; quantities={}
        for it in rows:
            fid=int(it['id']); qty=int(it['quantity'])
            if qty<1 or qty>20:raise ValueError('Quantity must be between 1 and 20.')
            quantities[fid]=quantities.get(fid,0)+qty
        for fid,qty in quantities.items():
            if qty>20:raise ValueError('Quantity must be between 1 and 20.')
            f=c.execute('SELECT id,name,price,available,meal,stock FROM foods WHERE id=?',(fid,)).fetchone()
            if not f or not f['available']:raise ValueError('A selected item is no longer available.')
            if f['meal'] not in (s['meal'],'All Day'):raise ValueError(f"{f['name']} is not available for {s['meal']}.")
            if f['stock'] is not None and f['stock']<qty:raise ValueError(f"Only {f['stock']} serving(s) of {f['name']} remain.")
            subtotal+=f['price']*qty; checked.append((f,qty))
        profile=c.execute('SELECT * FROM profiles WHERE user_id=?',(g.user['id'],)).fetchone()
        name=str(b.get('name',g.user['name'])).strip(); phone=str(b.get('phone',g.user['phone'])).strip(); pg=str(b.get('pg_name',(profile['pg_name'] if profile else ''))).strip(); room=str(b.get('room',(profile['room'] if profile else ''))).strip(); address=str(b.get('address',(profile['address'] if profile else ''))).strip()
        if b.get('address_id'):
            try:address_id=int(b['address_id'])
            except (TypeError,ValueError):raise ValueError('Choose a saved address or enter delivery details.')
            saved=c.execute('SELECT * FROM addresses WHERE id=? AND user_id=?',(address_id,g.user['id'])).fetchone()
            if not saved:raise ValueError('That saved address does not belong to your account.')
            pg=saved['pg_name'];room=saved['room'];address=', '.join(value for value in (saved['address'],('Near '+saved['landmark']) if saved['landmark'] else '',('Floor '+saved['floor']) if saved['floor'] else '') if value)
            phone=saved['contact_phone'] or phone
        if not all((name,phone,pg,room,address)):raise ValueError('Complete your name, phone, accommodation, room and delivery address.')
        method=b.get('payment_method'); outcome=b.get('test_outcome','success')
        if method not in ('COD','TEST'):raise ValueError('Select COD or test mode payment.')
        if method=='TEST' and PRODUCTION:raise ValueError('Test payments are disabled in production. Configure a real payment provider before enabling prepaid checkout.')
        if method=='TEST' and outcome not in ('success','failure'):raise ValueError('Choose a test payment outcome.')
        coupon_code,discount=coupon_discount(c,b.get('coupon_code'),g.user['id'],subtotal)
        fee=int(c.execute("SELECT value FROM settings WHERE key='delivery_fee'").fetchone()['value']); total=subtotal-discount+fee
        pstatus='Pending' if method=='COD' else ('Paid (Test)' if outcome=='success' else 'Failed (Test)')
        status='Pending' if method=='COD' or outcome=='success' else 'Rejected'
        cur=c.execute('INSERT INTO orders(code,user_id,status,payment_method,payment_status,delivery_date,slot_id,customer_name,phone,pg_name,room,address,subtotal,delivery_fee,total,coupon_code,discount) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(code,g.user['id'],status,method,pstatus,day.isoformat(),slot_id,name,phone,pg,room,address,subtotal,fee,total,coupon_code,discount))
        oid=cur.lastrowid
        for f,q in checked:
            c.execute('INSERT INTO order_items(order_id,food_id,food_name,price,quantity) VALUES(?,?,?,?,?)',(oid,f['id'],f['name'],f['price'],q))
            if status!='Rejected' and f['stock'] is not None:c.execute('UPDATE foods SET stock=stock-? WHERE id=? AND stock>=?',(q,f['id'],q))
        c.execute('INSERT INTO payments(order_id,method,status,amount,reference) VALUES(?,?,?,?,?)',(oid,method,pstatus,total,'TEST-'+secrets.token_hex(4).upper() if method=='TEST' else 'COD'))
        c.execute('INSERT INTO assignments(order_id) VALUES(?)',(oid,))
        if coupon_code and status!='Rejected':
            coupon_id=c.execute('SELECT id FROM coupons WHERE code=?',(coupon_code,)).fetchone()['id']
            c.execute('INSERT INTO coupon_redemptions(coupon_id,user_id,order_id,discount) VALUES(?,?,?,?)',(coupon_id,g.user['id'],oid,discount))
        c.execute('INSERT INTO notifications(user_id,order_id,kind,message) VALUES(?,?,?,?)',(g.user['id'],oid,'order_placed',f'Order {code} was placed for {day.isoformat()} {s["meal"].lower()}.'))
        c.commit()
        return jsonify(order=order_dict(c.execute('SELECT * FROM orders WHERE id=?',(oid,)).fetchone()),payment_message=('Test payment approved. No money was charged.' if pstatus=='Paid (Test)' else ('Test payment declined. No money was charged.' if method=='TEST' else 'Pay cash on delivery.'))),201
    except (ValueError,TypeError,KeyError) as e:
        try:c.rollback()
        except:pass
        return err(str(e))
    except DB_ERRORS:
        c.rollback(); return err('We could not place your order. Please try again.',500)

@app.get('/api/orders')
@auth()
def my_orders():
    sql='SELECT o.*,s.meal slot_meal,s.start slot_start,s.end slot_end,a.delivery_id FROM orders o JOIN slots s ON s.id=o.slot_id LEFT JOIN assignments a ON a.order_id=o.id'
    if g.user['role']=='customer': rows=db().execute(sql+' WHERE o.user_id=? ORDER BY o.created_at DESC',(g.user['id'],))
    elif g.user['role']=='delivery': rows=db().execute(sql+' WHERE a.delivery_id=? ORDER BY o.delivery_date,o.slot_id',(g.user['id'],))
    else: rows=db().execute(sql+' ORDER BY o.delivery_date DESC,o.created_at DESC')
    return jsonify(orders=[order_dict(r) for r in rows])

@app.get('/api/orders/<int:oid>/location')
@auth('customer')
def customer_order_location(oid):
    c=db()
    order=c.execute('SELECT status FROM orders WHERE id=? AND user_id=?',(oid,g.user['id'])).fetchone()
    if not order:return err('Order not found.',404)
    if order['status']!='Out for Delivery':return jsonify(available=False,status=order['status'])
    location=c.execute('SELECT latitude,longitude,accuracy_m,updated_at FROM delivery_locations WHERE order_id=?',(oid,)).fetchone()
    if not location:return jsonify(available=False,status=order['status'])
    return jsonify(available=True,status=order['status'],location=dict(location))

@app.put('/api/delivery/orders/<int:oid>/location')
@auth('delivery')
def update_delivery_location(oid):
    b=json_body()
    try:
        latitude=b.get('latitude');longitude=b.get('longitude');accuracy=b.get('accuracy_m')
        if isinstance(latitude,bool) or isinstance(longitude,bool) or not isinstance(latitude,(int,float)) or not isinstance(longitude,(int,float)):
            raise ValueError
        latitude=float(latitude);longitude=float(longitude)
        if not math.isfinite(latitude) or not math.isfinite(longitude) or not -90<=latitude<=90 or not -180<=longitude<=180:raise ValueError
        if accuracy is not None:
            if isinstance(accuracy,bool) or not isinstance(accuracy,(int,float)):raise ValueError
            accuracy=float(accuracy)
            if not math.isfinite(accuracy) or not 0<=accuracy<=10000:raise ValueError
    except (TypeError,ValueError):return err('Send valid latitude and longitude coordinates.',400)
    c=db()
    assignment=c.execute('SELECT a.delivery_id,o.status FROM assignments a JOIN orders o ON o.id=a.order_id WHERE a.order_id=?',(oid,)).fetchone()
    if not assignment or assignment['delivery_id']!=g.user['id']:return err('This order is not assigned to your route.',403)
    if assignment['status']!='Out for Delivery':return err('Location sharing is available only while an order is out for delivery.',409)
    c.execute('''INSERT INTO delivery_locations(order_id,latitude,longitude,accuracy_m,updated_at)
                 VALUES(?,?,?,?,CURRENT_TIMESTAMP)
                 ON CONFLICT(order_id) DO UPDATE SET latitude=excluded.latitude,longitude=excluded.longitude,
                 accuracy_m=excluded.accuracy_m,updated_at=CURRENT_TIMESTAMP''',(oid,latitude,longitude,accuracy))
    updated=c.execute('SELECT updated_at FROM delivery_locations WHERE order_id=?',(oid,)).fetchone()['updated_at']
    c.commit()
    return jsonify(ok=True,updated_at=updated)

@app.delete('/api/delivery/orders/<int:oid>/location')
@auth('delivery')
def stop_delivery_location(oid):
    c=db()
    assignment=c.execute('SELECT delivery_id FROM assignments WHERE order_id=?',(oid,)).fetchone()
    if not assignment or assignment['delivery_id']!=g.user['id']:return err('This order is not assigned to your route.',403)
    c.execute('DELETE FROM delivery_locations WHERE order_id=?',(oid,));c.commit()
    return jsonify(ok=True)

@app.get('/api/notifications')
@auth('customer')
def my_notifications():
    rows=db().execute('SELECT id,order_id,kind,message,read_at,created_at FROM notifications WHERE user_id=? ORDER BY created_at DESC,id DESC LIMIT 50',(g.user['id'],))
    return jsonify(notifications=[dict(row) for row in rows])

@app.post('/api/notifications/<int:nid>/read')
@auth('customer')
def read_notification(nid):
    c=db();cur=c.execute('UPDATE notifications SET read_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?',(nid,g.user['id']))
    if not cur.rowcount:return err('Notification not found.',404)
    c.commit();return jsonify(ok=True)

@app.post('/api/orders/<int:oid>/cancel')
@auth('customer')
def cancel(oid):
    c=db()
    try:
        c.execute('BEGIN IMMEDIATE')
        o=c.execute('SELECT * FROM orders WHERE id=? AND user_id=?',(oid,g.user['id'])).fetchone()
        if not o:c.rollback();return err('Order not found.',404)
        if o['status'] not in ('Pending','Confirmed'):
            c.rollback();return err('Only pending or confirmed orders can be cancelled by the customer.',409)
        slot=c.execute('SELECT * FROM slots WHERE id=?',(o['slot_id'],)).fetchone()
        start=datetime.combine(date.fromisoformat(o['delivery_date']),datetime.strptime(slot['start'],'%H:%M').time(),TZ)
        cut=int(c.execute("SELECT value FROM settings WHERE key='cancel_cutoff_minutes'").fetchone()['value'])
        if start<=datetime.now(TZ)+timedelta(minutes=cut):
            c.rollback();return err('The cancellation cut-off has passed.',409)
        cancel_order_in_transaction(c,o,g.user['id'])
        c.commit();return jsonify(ok=True)
    except ValueError as exc:
        c.rollback();return err(str(exc),409)
    except DB_ERRORS:
        c.rollback();return err('We could not cancel this order. Please refresh and try again.',500)

@app.put('/api/profile')
@auth('customer')
def profile():
    b=json_body(); c=db(); c.execute('UPDATE users SET name=?,phone=? WHERE id=?',(str(b.get('name','')).strip(),str(b.get('phone','')).strip(),g.user['id']))
    c.execute('UPDATE profiles SET pg_name=?,room=?,address=? WHERE user_id=?',(str(b.get('pg_name','')).strip(),str(b.get('room','')).strip(),str(b.get('address','')).strip(),g.user['id']));c.commit();return jsonify(ok=True)

@app.route('/api/addresses',methods=['GET','POST'])
@auth('customer')
def customer_addresses():
    c=db();uid=g.user['id']
    if request.method=='GET':
        profile=c.execute('SELECT * FROM profiles WHERE user_id=?',(uid,)).fetchone()
        if not c.execute('SELECT 1 FROM addresses WHERE user_id=?',(uid,)).fetchone() and profile and all((profile['pg_name'],profile['room'],profile['address'])):
            c.execute('INSERT INTO addresses(user_id,label,pg_name,room,address,contact_phone,is_default) VALUES(?,?,?,?,?,?,1)',(uid,'Primary',profile['pg_name'],profile['room'],profile['address'],g.user['phone']));c.commit()
        return jsonify(addresses=[dict(row) for row in c.execute('SELECT * FROM addresses WHERE user_id=? ORDER BY is_default DESC,id',(uid,))])
    b=json_body();data={key:str(b.get(key,'')).strip() for key in ('label','pg_name','room','floor','address','landmark','contact_phone')}
    if not data['label'] or len(data['label'])>40 or not all(data[key] for key in ('pg_name','room','address')):return err('Add a label, accommodation, room and full address.')
    if any(len(data[key])>200 for key in data):return err('Address fields must be under 200 characters.')
    make_default=bool(b.get('is_default')) or not c.execute('SELECT 1 FROM addresses WHERE user_id=?',(uid,)).fetchone()
    c.execute('BEGIN IMMEDIATE')
    if make_default:c.execute('UPDATE addresses SET is_default=0 WHERE user_id=?',(uid,))
    cur=c.execute('INSERT INTO addresses(user_id,label,pg_name,room,floor,address,landmark,contact_phone,is_default) VALUES(?,?,?,?,?,?,?,?,?)',(uid,data['label'],data['pg_name'],data['room'],data['floor'],data['address'],data['landmark'],data['contact_phone'],int(make_default)))
    c.commit();return jsonify(id=cur.lastrowid,is_default=make_default),201

@app.patch('/api/addresses/<int:address_id>')
@auth('customer')
def set_default_address(address_id):
    c=db();c.execute('BEGIN IMMEDIATE')
    if not c.execute('SELECT 1 FROM addresses WHERE id=? AND user_id=?',(address_id,g.user['id'])).fetchone():c.rollback();return err('Address not found.',404)
    c.execute('UPDATE addresses SET is_default=0 WHERE user_id=?',(g.user['id'],));c.execute('UPDATE addresses SET is_default=1 WHERE id=? AND user_id=?',(address_id,g.user['id']));c.commit();return jsonify(ok=True)

@app.delete('/api/addresses/<int:address_id>')
@auth('customer')
def delete_address(address_id):
    c=db();cur=c.execute('DELETE FROM addresses WHERE id=? AND user_id=?',(address_id,g.user['id']))
    if not cur.rowcount:return err('Address not found.',404)
    if not c.execute('SELECT 1 FROM addresses WHERE user_id=? AND is_default=1',(g.user['id'],)).fetchone():
        c.execute('UPDATE addresses SET is_default=1 WHERE id=(SELECT id FROM addresses WHERE user_id=? ORDER BY id LIMIT 1)',(g.user['id'],))
    c.commit();return jsonify(ok=True)

@app.route('/api/support',methods=['GET','POST'])
@auth('customer')
def customer_support():
    c=db();uid=g.user['id']
    if request.method=='GET':return jsonify(tickets=[dict(row) for row in c.execute('SELECT id,order_id,subject,message,status,admin_reply,created_at,updated_at FROM support_tickets WHERE user_id=? ORDER BY created_at DESC',(uid,))])
    b=json_body();subject=str(b.get('subject','')).strip();message=str(b.get('message','')).strip();order_id=b.get('order_id')
    if not 4<=len(subject)<=120 or not 10<=len(message)<=2000:return err('Add a subject (4–120 characters) and message (10–2,000 characters).')
    if order_id:
        try:order_id=int(order_id)
        except (ValueError,TypeError):return err('Choose a valid order.')
        if not c.execute('SELECT 1 FROM orders WHERE id=? AND user_id=?',(order_id,uid)).fetchone():return err('Order not found.',404)
    cur=c.execute('INSERT INTO support_tickets(user_id,order_id,subject,message) VALUES(?,?,?,?)',(uid,order_id,subject,message));c.commit();return jsonify(id=cur.lastrowid,status='Open'),201

@app.route('/api/meal-plans',methods=['GET','POST'])
@auth('customer')
def meal_plans():
    c=db();uid=g.user['id']
    if request.method=='GET':
        return jsonify(plans=[{**dict(row),'selections':json.loads(row['weekly_json'])} for row in c.execute('SELECT * FROM meal_plans WHERE user_id=? ORDER BY updated_at DESC',(uid,))])
    b=json_body();name=str(b.get('name','')).strip() or 'My meal week';rows=b.get('selections',[])
    if len(name)>80:return err('Plan names must be 80 characters or fewer.')
    try:start=date.fromisoformat(str(b.get('start_date','')))
    except ValueError:return err('Choose a valid week start date.')
    if start<datetime.now(TZ).date() or start>datetime.now(TZ).date()+timedelta(days=30):return err('Choose a week starting within the next 30 days.')
    if not isinstance(rows,list) or len(rows)>21:return err('A weekly plan can contain up to 21 meal selections.')
    choices=[];seen=set();total=0
    try:
        for row in rows:
            day=date.fromisoformat(str(row['date']));meal_name=str(row['meal']);food_id=int(row['food_id']);qty=int(row.get('quantity',1))
            if day<start or day>start+timedelta(days=6) or meal_name not in ('Breakfast','Lunch','Dinner'):raise ValueError('Selections must be for breakfast, lunch or dinner within the chosen week.')
            if not 1<=qty<=10:raise ValueError('Plan quantities must be between 1 and 10.')
            key=(day.isoformat(),meal_name)
            if key in seen:raise ValueError('Choose at most one meal for each day and meal period.')
            seen.add(key)
            food=c.execute('SELECT id,name,price,meal,available,stock FROM foods WHERE id=?',(food_id,)).fetchone()
            if not food or not food['available'] or (food['stock'] is not None and food['stock']<1):raise ValueError('A selected meal is no longer available.')
            if food['meal'] not in (meal_name,'All Day'):raise ValueError(f"{food['name']} is not available for {meal_name.lower()}.")
            choices.append({'date':key[0],'meal':meal_name,'food_id':food_id,'name':food['name'],'price':food['price'],'quantity':qty});total+=food['price']*qty
    except (ValueError,TypeError,KeyError) as exc:return err(str(exc))
    cur=c.execute('INSERT INTO meal_plans(user_id,name,start_date,weekly_json,total_estimate) VALUES(?,?,?,?,?)',(uid,name,start.isoformat(),json.dumps(choices),total));c.commit()
    return jsonify(id=cur.lastrowid,name=name,start_date=start.isoformat(),selections=choices,total_estimate=total),201

@app.delete('/api/meal-plans/<int:plan_id>')
@auth('customer')
def delete_meal_plan(plan_id):
    c=db();cur=c.execute('DELETE FROM meal_plans WHERE id=? AND user_id=?',(plan_id,g.user['id']))
    if not cur.rowcount:return err('Meal plan not found.',404)
    c.commit();return jsonify(ok=True)

@app.get('/api/admin/summary')
@auth('admin')
def summary():
    c=db(); today=datetime.now(TZ).date().isoformat()
    stats={'orders':c.execute('SELECT count(*) FROM orders').fetchone()[0],
           'today':c.execute("SELECT count(*) FROM orders WHERE delivery_date=? AND status NOT IN ('Cancelled','Rejected')",(today,)).fetchone()[0],
           'scheduled':c.execute("SELECT count(*) FROM orders WHERE delivery_date>? AND status NOT IN ('Cancelled','Rejected','Delivered')",(today,)).fetchone()[0],
           'pending':c.execute("SELECT count(*) FROM orders WHERE status IN ('Pending','Confirmed','Preparing','Ready for Pickup','Out for Delivery')").fetchone()[0],
           'completed':c.execute("SELECT count(*) FROM orders WHERE status='Delivered'").fetchone()[0],
           'customers':c.execute("SELECT count(*) FROM users WHERE role='customer'").fetchone()[0],
           'low_stock':c.execute('SELECT count(*) FROM foods WHERE available=1 AND stock IS NOT NULL AND stock BETWEEN 0 AND 5').fetchone()[0],
           'sales':c.execute("SELECT coalesce(sum(total),0) FROM orders WHERE payment_method='COD' AND status NOT IN ('Cancelled','Rejected')").fetchone()[0],
           'cod':c.execute("SELECT coalesce(sum(total),0) FROM orders WHERE payment_method='COD' AND payment_status='Collected (COD)'").fetchone()[0],
           'test':c.execute("SELECT count(*) FROM payments WHERE method='TEST'").fetchone()[0]}
    return jsonify(stats=stats,settings={r['key']:r['value'] for r in c.execute('SELECT * FROM settings')})

@app.patch('/api/admin/orders/<int:oid>')
@auth('admin')
def admin_order(oid):
    b=json_body(); status=b.get('status'); c=db()
    try:
        c.execute('BEGIN IMMEDIATE')
        o=c.execute('SELECT * FROM orders WHERE id=?',(oid,)).fetchone()
        if not o:c.rollback();return err('Order not found.',404)
        if status is not None and status!=o['status']:
            if status=='Cancelled':
                cancel_order_in_transaction(c,o,o['user_id'])
            elif ADMIN_ORDER_TRANSITIONS.get(o['status'])==status:
                c.execute('UPDATE orders SET status=? WHERE id=? AND status=?',(status,oid,o['status']))
                c.execute('INSERT INTO notifications(user_id,order_id,kind,message) VALUES(?,?,?,?)',(o['user_id'],oid,'order_status',f'Order {o["code"]} is now {status.lower()}.'))
            else:
                c.rollback();return err('That order status transition is not allowed.',409)
        if 'delivery_id' in b:
            did=b['delivery_id'] or None
            if did is not None:
                try:did=int(did)
                except (TypeError,ValueError):c.rollback();return err('Select a valid delivery partner.')
                if o['status'] not in ('Pending','Confirmed','Preparing','Ready for Pickup') or status=='Cancelled':
                    c.rollback();return err('A delivery partner can only be assigned before dispatch.',409)
                if not c.execute("SELECT id FROM users WHERE id=? AND role='delivery'",(did,)).fetchone():
                    c.rollback();return err('Select a valid delivery partner.')
            c.execute('UPDATE assignments SET delivery_id=? WHERE order_id=?',(did,oid))
        c.commit();return jsonify(ok=True)
    except ValueError as exc:
        c.rollback();return err(str(exc),409)
    except DB_ERRORS:
        c.rollback();return err('We could not update this order. Please refresh and try again.',500)

@app.route('/api/admin/foods',methods=['GET','POST'])
@auth('admin')
def admin_foods():
    c=db()
    if request.method=='GET':return jsonify(items=[dict(r) for r in c.execute('SELECT f.*,c.name category FROM foods f JOIN categories c ON c.id=f.category_id ORDER BY f.id')],categories=[dict(r) for r in c.execute('SELECT * FROM categories')])
    b=json_body();name=str(b.get('name','')).strip()
    try: price=int(b.get('price',0))
    except (TypeError,ValueError): return err('Enter a valid price.')
    meal=b.get('meal','Lunch');cat=b.get('category','Lunch');image=str(b.get('image','')).strip()
    subcategory=str(b.get('subcategory','')).strip()
    try: stock=None if b.get('stock') in (None,'') else int(b.get('stock'))
    except (ValueError,TypeError):return err('Enter a whole serving count or leave stock unlimited.')
    if stock is not None and stock<0:return err('Stock cannot be negative.')
    if not name or price<1 or meal not in ('Breakfast','Lunch','Dinner','All Day'):return err('Enter a name, valid meal and price.')
    if len(name)>100 or len(str(b.get('description','')))>500 or len(subcategory)>60:return err('Keep the name under 100 characters, description under 500 characters and subcategory under 60 characters.')
    if image and not (image.startswith('/static/images/') or image.startswith('https://images.unsplash.com/')):return err('Use a local /static/images/ path or an HTTPS Unsplash image URL.')
    catrow=c.execute('SELECT id FROM categories WHERE name=?',(cat,)).fetchone()
    if not catrow:return err('Select a valid category.')
    fid=b.get('id')
    if fid:
        existing=c.execute('SELECT image FROM foods WHERE id=?',(fid,)).fetchone()
        if not existing:return err('Menu item not found.',404)
        if not image:image=existing['image']
        c.execute('UPDATE foods SET name=?,description=?,price=?,category_id=?,meal=?,image=?,available=?,subcategory=?,stock=? WHERE id=?',(name,str(b.get('description','')),price,catrow['id'],meal,image,int(bool(b.get('available',True))),subcategory,stock,fid))
    else:c.execute('INSERT INTO foods(name,description,price,category_id,meal,image,available,subcategory,stock) VALUES(?,?,?,?,?,?,1,?,?)',(name,str(b.get('description','')),price,catrow['id'],meal,image or '#dd9768',subcategory,stock))
    c.commit();return jsonify(ok=True)

@app.delete('/api/admin/foods/<int:fid>')
@auth('admin')
def delete_food(fid):db().execute('UPDATE foods SET available=0 WHERE id=?',(fid,));db().commit();return jsonify(ok=True)

@app.put('/api/admin/settings')
@auth('admin')
def settings():
    b=json_body(); allowed={'advance_days':(1,30),'delivery_fee':(0,500),'cancel_cutoff_minutes':(0,1440)}; c=db()
    for k,(lo,hi) in allowed.items():
        if k in b:
            try:v=int(b[k])
            except: return err(f'Invalid {k}.')
            if not lo<=v<=hi:return err(f'{k} must be between {lo} and {hi}.')
            c.execute('UPDATE settings SET value=? WHERE key=?',(str(v),k))
    c.commit();return jsonify(ok=True)

@app.put('/api/admin/slots')
@auth('admin')
def update_slots():
    rows=json_body().get('slots',[]); c=db()
    if not isinstance(rows,list):return err('Invalid slot settings.')
    for row in rows:
        try:
            sid=int(row['id']); capacity=int(row['capacity']); cutoff=int(row['cutoff_minutes']); active=int(bool(row['active']))
        except (ValueError,TypeError,KeyError):return err('Enter valid slot capacity and cut-off values.')
        if not 1<=capacity<=500 or not 0<=cutoff<=1440:return err('Slot capacity must be 1–500 and cut-off 0–1440 minutes.')
        c.execute('UPDATE slots SET capacity=?,cutoff_minutes=?,active=? WHERE id=?',(capacity,cutoff,active,sid))
    c.commit();return jsonify(ok=True)

@app.get('/api/admin/slots')
@auth('admin')
def list_admin_slots():
    return jsonify(slots=[dict(r) for r in db().execute('SELECT * FROM slots ORDER BY CASE meal WHEN \'Breakfast\' THEN 1 WHEN \'Lunch\' THEN 2 ELSE 3 END,start')])

@app.get('/api/admin/users')
@auth('admin')
def users():return jsonify(users=[dict(r) for r in db().execute('SELECT u.id,u.name,u.email,u.phone,u.role,p.pg_name,p.room,p.address FROM users u LEFT JOIN profiles p ON p.user_id=u.id ORDER BY u.role,u.name')])

@app.route('/api/admin/coupons',methods=['GET','POST'])
@auth('admin')
def admin_coupons():
    c=db()
    if request.method=='GET':return jsonify(coupons=[dict(r) for r in c.execute('SELECT c.*,(SELECT count(*) FROM coupon_redemptions r WHERE r.coupon_id=c.id) uses,u.email customer_email FROM coupons c LEFT JOIN users u ON u.id=c.customer_id ORDER BY c.created_at DESC')])
    b=json_body();code=str(b.get('code','')).strip().upper();kind=b.get('kind')
    try:
        amount=int(b.get('amount'));minimum=int(b.get('min_order',0));cap=None if b.get('max_discount') in (None,'') else int(b['max_discount']);uses=None if b.get('max_uses') in (None,'') else int(b['max_uses'])
    except (TypeError,ValueError):return err('Enter whole numbers for coupon amounts and limits.')
    expires=str(b.get('expires_at','')).strip() or None
    if expires:
        try:date.fromisoformat(expires)
        except ValueError:return err('Choose a valid coupon expiry date.')
        if expires<datetime.now(TZ).date().isoformat():return err('Coupon expiry cannot be in the past.')
    customer_email=str(b.get('customer_email','')).strip().lower();customer=None
    if customer_email:
        customer=c.execute("SELECT id FROM users WHERE email=? AND role='customer'",(customer_email,)).fetchone()
        if not customer:return err('Enter the email of an existing customer account.')
    if not code or len(code)>32 or not code.replace('-','').replace('_','').isalnum():return err('Use a short coupon code with letters, numbers, hyphens or underscores.')
    if kind not in ('percent','fixed') or amount<1 or minimum<0 or (kind=='percent' and amount>100) or (cap is not None and cap<1) or (uses is not None and uses<1):return err('Coupon values or limits are invalid.')
    try:
        cur=c.execute('INSERT INTO coupons(code,kind,amount,min_order,max_discount,max_uses,expires_at,customer_id) VALUES(?,?,?,?,?,?,?,?)',(code,kind,amount,minimum,cap,uses,expires,customer['id'] if customer else None));c.commit()
    except DB_INTEGRITY_ERRORS:return err('That coupon code already exists.',409)
    return jsonify(id=cur.lastrowid,code=code),201

@app.get('/api/admin/reviews')
@auth('admin')
def admin_reviews():
    return jsonify(reviews=[dict(row) for row in db().execute('SELECT r.*,u.name customer_name,f.name food_name FROM reviews r JOIN users u ON u.id=r.user_id JOIN foods f ON f.id=r.food_id ORDER BY CASE r.status WHEN \'Pending\' THEN 0 ELSE 1 END,r.created_at DESC')])

@app.patch('/api/admin/reviews/<int:review_id>')
@auth('admin')
def moderate_review(review_id):
    status=json_body().get('status')
    if status not in ('Published','Rejected'):return err('Choose Published or Rejected.')
    c=db();cur=c.execute('UPDATE reviews SET status=? WHERE id=?',(status,review_id))
    if not cur.rowcount:return err('Review not found.',404)
    c.commit();return jsonify(ok=True)

@app.route('/api/admin/support',methods=['GET','PATCH'])
@auth('admin')
def admin_support():
    c=db()
    if request.method=='GET':return jsonify(tickets=[dict(row) for row in c.execute('SELECT t.*,u.name customer_name,u.email customer_email FROM support_tickets t JOIN users u ON u.id=t.user_id ORDER BY CASE t.status WHEN \'Open\' THEN 0 WHEN \'In progress\' THEN 1 ELSE 2 END,t.created_at')])
    b=json_body();ticket_id=b.get('id');status=b.get('status');reply=str(b.get('admin_reply','')).strip()
    if status not in ('Open','In progress','Resolved','Closed') or len(reply)>2000:return err('Choose a valid support status and keep the reply under 2,000 characters.')
    cur=c.execute('UPDATE support_tickets SET status=?,admin_reply=?,updated_at=CURRENT_TIMESTAMP WHERE id=?',(status,reply,ticket_id))
    if not cur.rowcount:return err('Support request not found.',404)
    ticket=c.execute('SELECT user_id FROM support_tickets WHERE id=?',(ticket_id,)).fetchone()
    c.execute('INSERT INTO notifications(user_id,kind,message) VALUES(?,?,?)',(ticket['user_id'],'support_reply',f'Your support request “{status.lower()}” was updated.'))
    c.commit();return jsonify(ok=True)

@app.patch('/api/admin/coupons/<int:cid>')
@auth('admin')
def disable_coupon(cid):
    c=db();cur=c.execute('UPDATE coupons SET active=0 WHERE id=?',(cid,))
    if not cur.rowcount:return err('Coupon not found.',404)
    c.commit();return jsonify(ok=True)

@app.route('/api/admin/categories',methods=['GET','POST'])
@auth('admin')
def admin_categories():
    c=db()
    if request.method=='GET':return jsonify(categories=[dict(row) for row in c.execute('SELECT c.id,c.name,count(f.id) product_count FROM categories c LEFT JOIN foods f ON f.category_id=c.id GROUP BY c.id ORDER BY c.id')])
    name=str(json_body().get('name','')).strip()
    if len(name)<2 or len(name)>40:return err('Category names must be between 2 and 40 characters.')
    try:
        cur=c.execute('INSERT INTO categories(name) VALUES(?)',(name,));c.commit()
    except DB_INTEGRITY_ERRORS:return err('That category already exists.',409)
    return jsonify(id=cur.lastrowid,name=name),201

@app.delete('/api/admin/categories/<int:category_id>')
@auth('admin')
def delete_category(category_id):
    c=db()
    if not c.execute('SELECT id FROM categories WHERE id=?',(category_id,)).fetchone():return err('Category not found.',404)
    if c.execute('SELECT 1 FROM foods WHERE category_id=? LIMIT 1',(category_id,)).fetchone():return err('Move or remove the category’s products before deleting it.',409)
    c.execute('DELETE FROM categories WHERE id=?',(category_id,));c.commit();return jsonify(ok=True)

@app.patch('/api/delivery/orders/<int:oid>')
@auth('delivery')
def delivery_update(oid):
    c=db()
    try:
        c.execute('BEGIN IMMEDIATE')
        a=c.execute('SELECT * FROM assignments WHERE order_id=? AND delivery_id=?',(oid,g.user['id'])).fetchone()
        if not a:c.rollback();return err('This order is not assigned to you.',403)
        b=json_body(); action=b.get('action'); order=c.execute('SELECT status,payment_method,payment_status,user_id,code FROM orders WHERE id=?',(oid,)).fetchone()
        if not order:c.rollback();return err('Order not found.',404)
        if action=='picked':
            if order['status']!='Ready for Pickup':c.rollback();return err('The kitchen must mark this order ready before pickup.',409)
            changed=c.execute("UPDATE orders SET status='Out for Delivery' WHERE id=? AND status='Ready for Pickup'",(oid,))
            if changed.rowcount!=1:c.rollback();return err('The order status changed. Refresh and try again.',409)
            c.execute('UPDATE assignments SET picked_at=CURRENT_TIMESTAMP WHERE order_id=?',(oid,))
            c.execute('INSERT INTO notifications(user_id,order_id,kind,message) VALUES(?,?,?,?)',(order['user_id'],oid,'order_status',f'Order {order["code"]} is on its way.'))
        elif action=='delivered':
            if order['status']!='Out for Delivery':c.rollback();return err('Mark the order picked up before delivery.',409)
            changed=c.execute("UPDATE orders SET status='Delivered' WHERE id=? AND status='Out for Delivery'",(oid,))
            if changed.rowcount!=1:c.rollback();return err('The order status changed. Refresh and try again.',409)
            c.execute('UPDATE assignments SET delivered_at=CURRENT_TIMESTAMP WHERE order_id=?',(oid,))
            c.execute('DELETE FROM delivery_locations WHERE order_id=?',(oid,))
            c.execute('INSERT INTO notifications(user_id,order_id,kind,message) VALUES(?,?,?,?)',(order['user_id'],oid,'order_status',f'Order {order["code"]} was delivered.'))
        elif action=='collected':
            if order['payment_method']!='COD':c.rollback();return err('This order does not require cash collection.',409)
            if order['status']!='Delivered':c.rollback();return err('Cash can be collected after the order is delivered.',409)
            if order['payment_status']=='Collected (COD)':c.rollback();return err('Cash is already marked as collected.',409)
            changed=c.execute("UPDATE orders SET payment_status='Collected (COD)' WHERE id=? AND payment_method='COD' AND status='Delivered' AND payment_status='Pending'",(oid,))
            if changed.rowcount!=1:c.rollback();return err('Cash has already been collected or the order changed.',409)
            c.execute('UPDATE assignments SET cod_collected=1 WHERE order_id=?',(oid,))
            c.execute("UPDATE payments SET status='Collected (COD)' WHERE order_id=?",(oid,))
        else:
            c.rollback();return err('Choose a valid delivery action.')
        c.commit();return jsonify(ok=True)
    except DB_ERRORS:
        c.rollback();return err('We could not update this delivery. Please refresh and try again.',500)

if not REMOTE_DATABASE:
    seed()  # Local SQLite development bootstrap; remote schema/data is provisioned explicitly.

if __name__=='__main__':
    app.run(host=os.environ.get('HOST','127.0.0.1'),port=int(os.environ.get('PORT','5000')),debug=not PRODUCTION)
