import os
import secrets
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

TEMP = tempfile.TemporaryDirectory()
os.environ['TIFFIN_DB'] = os.path.join(TEMP.name, 'test.db')
os.environ['SECRET_KEY'] = 'test-secret'
import app as webapp


class PlatformFlows(unittest.TestCase):
    def setUp(self):
        webapp.app.config['TESTING'] = True
        webapp.DB = os.path.join(TEMP.name, f'test-{self.id().split(".")[-1]}.db')
        webapp.seed()
        self.client = webapp.app.test_client()
        self.csrf_token = self.client.get('/api/me').json['csrfToken']

    def request(self, method, path, json=None):
        r = self.client.open(path, method=method, json=json,
                             headers={'X-CSRF-Token': self.csrf_token})
        if r.is_json and r.json.get('csrfToken'):
            self.csrf_token = r.json['csrfToken']
        return r

    def login(self, email='customer@example.com', password='customer123'):
        return self.request('POST', '/api/login', {'email': email, 'password': password})

    def delivery(self, **kw):
        target = date.today() + timedelta(days=2)
        c=webapp.sqlite3.connect(webapp.DB); slot = c.execute("SELECT id FROM slots WHERE meal='Breakfast' ORDER BY start LIMIT 1").fetchone()[0]; c.close()
        data = {'date': target.isoformat(), 'meal': 'Breakfast', 'slot_id': slot,
                'items': [{'id': 1, 'quantity': 1}], 'payment_method': 'COD',
                'idempotency_key': secrets.token_urlsafe(24),
                'name': 'Riya Patel', 'phone': '9876500002', 'pg_name': 'Maple Residency',
                'room': 'B-204', 'address': '42 College Road'}
        data.update(kw)
        return data

    def deliver_order(self, order_id):
        self.request('POST','/api/logout')
        self.login('admin@example.com','admin123')
        for status in ('Confirmed','Preparing','Ready for Pickup'):
            result=self.request('PATCH',f'/api/admin/orders/{order_id}',{'status':status})
            self.assertEqual(result.status_code,200,result.json)
        c=webapp.sqlite3.connect(webapp.DB)
        delivery_id=c.execute("SELECT id FROM users WHERE role='delivery'").fetchone()[0]
        c.close()
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{order_id}',{'delivery_id':delivery_id}).status_code,200)
        self.request('POST','/api/logout')
        self.login('delivery@example.com','delivery123')
        self.assertEqual(self.request('PATCH',f'/api/delivery/orders/{order_id}',{'action':'picked'}).status_code,200)
        self.assertEqual(self.request('PATCH',f'/api/delivery/orders/{order_id}',{'action':'delivered'}).status_code,200)
        self.request('POST','/api/logout')
        self.login()

    def test_customer_login_and_registration(self):
        r = self.login()
        self.assertEqual(r.status_code, 200)
        self.request('POST', '/api/logout')
        r = self.request('POST', '/api/register', {'name': 'Test Resident', 'email': 'new@example.com', 'phone': '1234567890', 'password': 'password123'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get('/api/me').json['user']['role'], 'customer')

    def test_menu_category_pages_load_directly_and_reject_unknown_categories(self):
        pages = {
            'breakfast': 'Breakfast', 'lunch': 'Lunch', 'dinner': 'Dinner',
            'healthy': 'Healthy Meals', 'salads': 'Salads', 'snacks': 'Snacks',
            'beverages': 'Beverages', 'combos': 'Special Combos'
        }
        self.assertEqual(self.client.get('/menu').status_code, 200)
        for slug, category in pages.items():
            with self.subTest(slug=slug):
                response = self.client.get(f'/menu/{slug}')
                self.assertEqual(response.status_code, 200)
                self.assertIn(f'data-menu-category="{category}"'.encode(), response.data)
                self.assertIn(f'<title>{category} menu | tiffin.saathi</title>'.encode(), response.data)
        self.assertEqual(self.client.get('/menu/not-a-category').status_code, 404)

    def test_catalogue_exposes_seeded_subcategories_without_unverified_protein_claims(self):
        items=self.client.get('/api/foods').json['items']
        breakfast={item['subcategory'] for item in items if item['category']=='Breakfast'}
        self.assertIn('South Indian Breakfast',breakfast)
        self.assertIn('Light Breakfast',breakfast)
        self.assertTrue(all(item['subcategory'] for item in items))
        self.assertFalse(any('protein-rich' in item['description'].lower() for item in items))
        self.assertNotIn('Protein Meal',{item['name'] for item in items})

    def test_favorites_require_customer_login_and_persist(self):
        self.assertEqual(self.client.get('/api/favorites').status_code, 401)
        self.login()
        self.assertEqual(self.client.get('/api/favorites').json['ids'], [])
        self.assertEqual(self.request('PUT','/api/favorites/1').status_code,200)
        self.assertEqual(self.client.get('/api/favorites').json['ids'],[1])
        self.assertEqual(self.request('DELETE','/api/favorites/1').status_code,200)
        self.assertEqual(self.client.get('/api/favorites').json['ids'],[])

    def test_admin_category_management_is_protected_and_validated(self):
        self.assertEqual(self.client.get('/api/admin/categories').status_code,401)
        self.login('admin@example.com','admin123')
        self.assertEqual(self.client.get('/api/admin/categories').status_code,200)
        created=self.request('POST','/api/admin/categories',{'name':'Regional Favourites'})
        self.assertEqual(created.status_code,201,created.json)
        duplicate=self.request('POST','/api/admin/categories',{'name':'Regional Favourites'})
        self.assertEqual(duplicate.status_code,409)
        self.assertEqual(self.request('DELETE',f"/api/admin/categories/{created.json['id']}").status_code,200)
        self.assertEqual(self.request('DELETE','/api/admin/categories/1').status_code,409)

    def test_runtime_migration_adds_subcategory_and_favorites_idempotently(self):
        c=webapp.sqlite3.connect(':memory:')
        c.executescript('CREATE TABLE users(id INTEGER PRIMARY KEY); CREATE TABLE foods(id INTEGER PRIMARY KEY);')
        webapp.apply_runtime_migrations(c)
        webapp.apply_runtime_migrations(c)
        self.assertIn('subcategory',{r[1] for r in c.execute('PRAGMA table_info(foods)')})
        self.assertIn('stock',{r[1] for r in c.execute('PRAGMA table_info(foods)')})
        self.assertTrue(c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='coupons'").fetchone())
        self.assertTrue(c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='notifications'").fetchone())
        self.assertTrue(c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='addresses'").fetchone())
        self.assertTrue(c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='reviews'").fetchone())
        self.assertTrue(c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='support_tickets'").fetchone())
        self.assertTrue(c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='meal_plans'").fetchone())
        self.assertTrue({'expires_at','customer_id'}.issubset({r[1] for r in c.execute('PRAGMA table_info(coupons)')}))
        self.assertTrue(c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='favorites'").fetchone())
        c.close()

    def test_write_requests_require_csrf_token(self):
        self.assertEqual(self.client.post('/api/logout').status_code, 403)

    def test_login_rate_limit_survives_within_the_database(self):
        key=webapp.login_identifier('email','customer@example.com')
        c=webapp.sqlite3.connect(webapp.DB)
        c.executemany('INSERT INTO login_attempts(identifier_hash,attempted_at) VALUES(?,?)',[(key,int(webapp.time.time()))]*10)
        c.commit();c.close()
        r=self.login()
        self.assertEqual(r.status_code,429)

    def test_database_backup_cli_creates_integrity_checked_file(self):
        backup_dir=os.path.join(TEMP.name,'backups',self.id().split('.')[-1])
        previous=os.environ.get('TIFFIN_BACKUP_DIR');os.environ['TIFFIN_BACKUP_DIR']=backup_dir
        try:
            result=webapp.app.test_cli_runner().invoke(args=['backup-db','--keep','2'])
            self.assertEqual(result.exit_code,0,result.output)
            files=[name for name in os.listdir(backup_dir) if name.endswith('.sqlite3')]
            self.assertEqual(len(files),1)
            c=webapp.sqlite3.connect(os.path.join(backup_dir,files[0]))
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            c.close()
        finally:
            if previous is None:os.environ.pop('TIFFIN_BACKUP_DIR',None)
            else:os.environ['TIFFIN_BACKUP_DIR']=previous

    def test_admin_can_set_safe_menu_image_sources(self):
        self.login('admin@example.com','admin123')
        safe = self.request('POST','/api/admin/foods',{
            'name':'Test Bowl','description':'Seasonal vegetables','price':120,
            'meal':'Lunch','category':'Lunch','available':True,
            'image':'/static/images/test-bowl.jpg','subcategory':'Rice Meals'
        })
        self.assertEqual(safe.status_code,200,safe.json)
        images = self.request('GET','/api/admin/foods').json['items']
        item=next(x for x in images if x['name']=='Test Bowl')
        self.assertEqual(item['image'],'/static/images/test-bowl.jpg')
        self.assertEqual(item['subcategory'],'Rice Meals')
        unsafe = self.request('POST','/api/admin/foods',{
            'name':'Unsafe Bowl','description':'','price':120,'meal':'Lunch',
            'category':'Lunch','image':'javascript:alert(1)'
        })
        self.assertEqual(unsafe.status_code,400)

    def test_production_seed_hides_demo_accounts_and_allows_admin_setup(self):
        previous_db, previous_mode = webapp.DB, webapp.PRODUCTION
        webapp.DB = os.path.join(TEMP.name, f'production-{self.id().split(".")[-1]}.db')
        webapp.PRODUCTION = True
        try:
            webapp.seed()
            c=webapp.sqlite3.connect(webapp.DB)
            self.assertEqual(c.execute('SELECT count(*) FROM users').fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT count(*) FROM foods').fetchone()[0], 22)
            c.close()
            client=webapp.app.test_client()
            self.assertFalse(client.get('/api/me').json['demoMode'])
            result=webapp.app.test_cli_runner().invoke(args=['create-admin','--email','owner@example.com','--name','Owner'],input='A-strong-password-123!\nA-strong-password-123!\n')
            self.assertEqual(result.exit_code,0,result.output)
            c=webapp.sqlite3.connect(webapp.DB)
            self.assertEqual(c.execute("SELECT role FROM users WHERE email='owner@example.com'").fetchone()[0], 'admin')
            c.close()
        finally:
            webapp.DB, webapp.PRODUCTION = previous_db, previous_mode

    def test_cod_order_is_scheduled_and_capacity_is_enforced(self):
        self.login()
        data = self.delivery()
        c = webapp.sqlite3.connect(webapp.DB)
        c.execute('UPDATE slots SET capacity=1,cutoff_minutes=0 WHERE id=?', (data['slot_id'],)); c.commit(); c.close()
        first = self.request('POST', '/api/orders', data)
        self.assertEqual(first.status_code, 201, first.json)
        self.assertEqual(first.json['order']['payment_status'], 'Pending')
        self.assertEqual(first.json['order']['delivery_date'], data['date'])
        self.assertEqual(first.json['order']['items'][0]['price'], 55)
        data['idempotency_key']=secrets.token_urlsafe(24)
        second = self.request('POST', '/api/orders', data)
        self.assertEqual(second.status_code, 409)

    def test_order_submission_is_idempotent_and_requires_a_request_key(self):
        self.login()
        c=webapp.sqlite3.connect(webapp.DB)
        c.execute('UPDATE foods SET stock=2 WHERE id=1')
        c.execute("INSERT INTO coupons(code,kind,amount,max_uses) VALUES('ONCE','fixed',5,1)")
        c.commit();c.close()
        body=self.delivery(coupon_code='ONCE')
        first=self.request('POST','/api/orders',body)
        replay=self.request('POST','/api/orders',body)
        self.assertEqual(first.status_code,201,first.json)
        self.assertEqual(replay.status_code,200,replay.json)
        self.assertTrue(replay.json['duplicate'])
        self.assertEqual(replay.json['order']['id'],first.json['order']['id'])
        c=webapp.sqlite3.connect(webapp.DB)
        self.assertEqual(c.execute('SELECT count(*) FROM orders').fetchone()[0],1)
        self.assertEqual(c.execute('SELECT stock FROM foods WHERE id=1').fetchone()[0],1)
        self.assertEqual(c.execute('SELECT count(*) FROM coupon_redemptions').fetchone()[0],1)
        c.close()
        body.pop('idempotency_key')
        missing=self.request('POST','/api/orders',body)
        self.assertEqual(missing.status_code,400)

    def test_concurrent_orders_cannot_overbook_one_delivery_slot(self):
        data=self.delivery()
        c=webapp.sqlite3.connect(webapp.DB)
        c.execute('UPDATE slots SET capacity=1,cutoff_minutes=0 WHERE id=?',(data['slot_id'],))
        c.execute('UPDATE foods SET stock=5 WHERE id=1')
        c.commit();c.close()

        def place_order(key):
            client=webapp.app.test_client()
            token=client.get('/api/me').json['csrfToken']
            login=client.post('/api/login',json={'email':'customer@example.com','password':'customer123'},
                              headers={'X-CSRF-Token':token})
            if login.status_code!=200:return login.status_code
            body={**data,'idempotency_key':key}
            return client.post('/api/orders',json=body,
                               headers={'X-CSRF-Token':login.json['csrfToken']}).status_code

        keys=[secrets.token_urlsafe(24),secrets.token_urlsafe(24)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses=list(pool.map(place_order,keys))
        self.assertCountEqual(statuses,[201,409])
        c=webapp.sqlite3.connect(webapp.DB)
        self.assertEqual(c.execute('SELECT count(*) FROM orders').fetchone()[0],1)
        self.assertEqual(c.execute('SELECT stock FROM foods WHERE id=1').fetchone()[0],4)
        c.close()

    def test_customer_and_admin_cancellation_restore_stock_and_test_payment_once(self):
        self.login()
        c=webapp.sqlite3.connect(webapp.DB)
        c.execute('UPDATE foods SET stock=3 WHERE id=1')
        c.execute("INSERT INTO coupons(code,kind,amount,max_uses) VALUES('CANCEL5','fixed',5,1)")
        c.commit();c.close()
        data=self.delivery(payment_method='TEST',coupon_code='CANCEL5')
        created=self.request('POST','/api/orders',data)
        self.assertEqual(created.status_code,201,created.json)
        order_id=created.json['order']['id']
        c=webapp.sqlite3.connect(webapp.DB)
        self.assertEqual(c.execute('SELECT stock FROM foods WHERE id=1').fetchone()[0],2)
        self.assertEqual(c.execute('SELECT count(*) FROM coupon_redemptions').fetchone()[0],1)
        c.close()
        self.assertEqual(self.request('POST',f'/api/orders/{order_id}/cancel').status_code,200)
        self.assertEqual(self.request('POST',f'/api/orders/{order_id}/cancel').status_code,409)
        order=self.client.get('/api/orders').json['orders'][0]
        self.assertEqual(order['status'],'Cancelled')
        self.assertEqual(order['payment_status'],'Refunded (Simulated)')
        c=webapp.sqlite3.connect(webapp.DB)
        self.assertEqual(c.execute('SELECT stock FROM foods WHERE id=1').fetchone()[0],3)
        self.assertEqual(c.execute('SELECT count(*) FROM coupon_redemptions').fetchone()[0],0)
        self.assertEqual(c.execute("SELECT status FROM payments WHERE order_id=?",(order_id,)).fetchone()[0],'Refunded (Simulated)')
        self.assertEqual(c.execute("SELECT count(*) FROM notifications WHERE order_id=? AND kind='order_cancelled'",(order_id,)).fetchone()[0],1)
        c.close()
        second=self.request('POST','/api/orders',self.delivery(payment_method='TEST',coupon_code='CANCEL5'))
        self.assertEqual(second.status_code,201,second.json)
        second_id=second.json['order']['id']
        self.request('POST','/api/logout')
        self.login('admin@example.com','admin123')
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{second_id}',{'status':'Confirmed'}).status_code,200)
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{second_id}',{'status':'Preparing'}).status_code,200)
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{second_id}',{'status':'Cancelled'}).status_code,200)
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{second_id}',{'status':'Cancelled'}).status_code,200)
        c=webapp.sqlite3.connect(webapp.DB)
        self.assertEqual(c.execute('SELECT stock FROM foods WHERE id=1').fetchone()[0],3)
        self.assertEqual(c.execute('SELECT count(*) FROM coupon_redemptions').fetchone()[0],0)
        self.assertEqual(c.execute('SELECT payment_status FROM orders WHERE id=?',(second_id,)).fetchone()[0],'Refunded (Simulated)')
        c.close()

    def test_admin_order_transitions_are_sequential_and_authorized(self):
        self.login()
        created=self.request('POST','/api/orders',self.delivery())
        order_id=created.json['order']['id']
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{order_id}',{'status':'Confirmed'}).status_code,403)
        self.request('POST','/api/logout')
        self.login('admin@example.com','admin123')
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{order_id}',{'status':'Preparing'}).status_code,409)
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{order_id}',{'status':'Confirmed'}).status_code,200)
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{order_id}',{'status':'Ready for Pickup'}).status_code,409)
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{order_id}',{'status':'Preparing'}).status_code,200)
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{order_id}',{'status':'Ready for Pickup'}).status_code,200)
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{order_id}',{'status':'Out for Delivery'}).status_code,409)
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{order_id}',{'status':'Cancelled'}).status_code,200)
        self.assertEqual(self.request('PATCH',f'/api/admin/orders/{order_id}',{'status':'Confirmed'}).status_code,409)

    def test_admin_dashboard_statistics_exclude_cancelled_orders_and_demo_payments(self):
        self.login()
        c=webapp.sqlite3.connect(webapp.DB)
        c.execute('UPDATE foods SET stock=5 WHERE id=1')
        c.commit();c.close()
        created=self.request('POST','/api/orders',self.delivery())
        self.assertEqual(created.status_code,201,created.json)
        summary_unauth=self.client.get('/api/admin/summary')
        self.assertEqual(summary_unauth.status_code,403)
        self.request('POST','/api/logout')
        self.login('admin@example.com','admin123')
        stats=self.client.get('/api/admin/summary').json['stats']
        self.assertEqual((stats['orders'],stats['today'],stats['scheduled'],stats['pending'],stats['completed']),(1,0,1,1,0))
        self.assertEqual((stats['customers'],stats['low_stock'],stats['sales'],stats['cod'],stats['test']),(1,1,70,0,0))
        self.assertEqual(self.request('PATCH',f"/api/admin/orders/{created.json['order']['id']}",{'status':'Cancelled'}).status_code,200)
        stats=self.client.get('/api/admin/summary').json['stats']
        self.assertEqual((stats['scheduled'],stats['pending'],stats['sales']),(0,0,0))

    def test_stock_is_checked_and_decremented_transactionally(self):
        self.login()
        c=webapp.sqlite3.connect(webapp.DB);c.execute('UPDATE foods SET stock=1 WHERE id=1');c.commit();c.close()
        doubled=self.delivery(items=[{'id':1,'quantity':1},{'id':1,'quantity':1}])
        self.assertEqual(self.request('POST','/api/orders',doubled).status_code,400)
        ordered=self.request('POST','/api/orders',self.delivery())
        self.assertEqual(ordered.status_code,201,ordered.json)
        c=webapp.sqlite3.connect(webapp.DB);self.assertEqual(c.execute('SELECT stock FROM foods WHERE id=1').fetchone()[0],0);c.close()
        item=next(x for x in self.client.get('/api/foods').json['items'] if x['id']==1)
        self.assertFalse(item['available'])
        self.assertTrue(item['out_of_stock'])
        exhausted=self.request('POST','/api/orders',self.delivery(date=(date.today()+timedelta(days=3)).isoformat()))
        self.assertEqual(exhausted.status_code,400)

    def test_coupon_quote_checkout_and_order_notifications(self):
        self.login()
        c=webapp.sqlite3.connect(webapp.DB);c.execute("INSERT INTO coupons(code,kind,amount,min_order,max_discount,max_uses) VALUES('WELCOME10','percent',10,0,20,2)");c.commit();c.close()
        cart=[{'id':1,'quantity':1}]
        quote=self.request('POST','/api/coupons/quote',{'code':'welcome10','items':cart})
        self.assertEqual(quote.status_code,200,quote.json)
        self.assertEqual((quote.json['subtotal'],quote.json['discount'],quote.json['total']),(55,5,65))
        ordered=self.request('POST','/api/orders',self.delivery(coupon_code='WELCOME10'))
        self.assertEqual(ordered.status_code,201,ordered.json)
        self.assertEqual(ordered.json['order']['discount'],5)
        updates=self.client.get('/api/notifications')
        self.assertEqual(updates.status_code,200)
        self.assertEqual(updates.json['notifications'][0]['kind'],'order_placed')
        nid=updates.json['notifications'][0]['id']
        self.assertEqual(self.request('POST',f'/api/notifications/{nid}/read').status_code,200)
        duplicate=self.request('POST','/api/coupons/quote',{'code':'WELCOME10','items':cart})
        self.assertEqual(duplicate.status_code,400)

    def test_saved_addresses_are_owned_and_default_is_unique(self):
        self.login()
        first=self.request('POST','/api/addresses',{'label':'Campus PG','pg_name':'Maple Residency','room':'B-204','floor':'2','address':'42 College Road','landmark':'Library','contact_phone':'9876500002'})
        second=self.request('POST','/api/addresses',{'label':'Weekend stay','pg_name':'Lake House','room':'12','address':'9 Lake Road','is_default':True})
        self.assertEqual((first.status_code,second.status_code),(201,201))
        saved=self.client.get('/api/addresses').json['addresses']
        self.assertTrue(next(a for a in saved if a['id']==second.json['id'])['is_default'])
        self.assertFalse(next(a for a in saved if a['id']==first.json['id'])['is_default'])
        foreign_id=first.json['id']
        self.request('POST','/api/logout')
        self.request('POST','/api/register',{'name':'Second Resident','email':'second@example.com','phone':'9999999999','password':'password123'})
        self.assertEqual(self.request('DELETE',f'/api/addresses/{foreign_id}').status_code,404)

    def test_checkout_uses_only_the_current_customers_saved_address(self):
        self.login()
        address=self.request('POST','/api/addresses',{'label':'Campus','pg_name':'Maple House','room':'C-9','floor':'3','address':'1 College Road','landmark':'Main gate','contact_phone':'9000000000'})
        placed=self.request('POST','/api/orders',self.delivery(address_id=address.json['id']))
        self.assertEqual(placed.status_code,201,placed.json)
        self.assertEqual(placed.json['order']['pg_name'],'Maple House')
        self.assertEqual(placed.json['order']['room'],'C-9')
        self.assertEqual(placed.json['order']['phone'],'9000000000')
        self.assertIn('Floor 3',placed.json['order']['address'])
        self.request('POST','/api/logout')
        self.request('POST','/api/register',{'name':'Other Resident','email':'other@example.com','phone':'9111111111','password':'password123'})
        rejected=self.request('POST','/api/orders',self.delivery(address_id=address.json['id']))
        self.assertEqual(rejected.status_code,400)

    def test_reviews_require_a_delivered_owned_order_and_admin_moderation(self):
        self.login()
        order=self.request('POST','/api/orders',self.delivery()).json['order']
        self.assertEqual(self.request('POST',f"/api/orders/{order['id']}/reviews",{'food_id':1,'rating':5,'body':'Good taste and filling.'}).status_code,403)
        self.deliver_order(order['id'])
        submitted=self.request('POST',f"/api/orders/{order['id']}/reviews",{'food_id':1,'rating':5,'body':'Good taste and filling.'})
        self.assertEqual(submitted.status_code,201,submitted.json)
        self.assertEqual(self.client.get('/api/foods/1/reviews').json['reviews'],[])
        self.request('POST','/api/logout')
        self.login('admin@example.com','admin123')
        review=self.client.get('/api/admin/reviews').json['reviews'][0]
        self.assertEqual(self.request('PATCH',f"/api/admin/reviews/{review['id']}",{'status':'Published'}).status_code,200)
        self.assertEqual(len(self.client.get('/api/foods/1/reviews').json['reviews']),1)
        meal=next(x for x in self.client.get('/api/foods').json['items'] if x['id']==1)
        self.assertEqual(meal['rating_count'],1)
        self.assertEqual(meal['sales_count'],1)
        self.assertTrue(meal['bestseller'])
        self.assertEqual(len(self.client.get('/api/reviews').json['reviews']),1)

    def test_support_requests_are_private_and_admin_can_reply(self):
        self.login()
        created=self.request('POST','/api/support',{'subject':'Delivery question','message':'Please confirm the hostel gate delivery.'})
        self.assertEqual(created.status_code,201,created.json)
        self.assertEqual(len(self.client.get('/api/support').json['tickets']),1)
        self.assertEqual(self.client.get('/api/admin/support').status_code,403)
        self.request('POST','/api/logout')
        self.login('admin@example.com','admin123')
        self.assertEqual(self.client.get('/api/admin/support').status_code,200)
        self.assertEqual(self.request('PATCH','/api/admin/support',{'id':created.json['id'],'status':'Resolved','admin_reply':'Your request is resolved.'}).status_code,200)
        self.request('POST','/api/logout')
        self.login()
        ticket=self.client.get('/api/support').json['tickets'][0]
        self.assertEqual(ticket['status'],'Resolved')
        self.assertEqual(ticket['admin_reply'],'Your request is resolved.')
        self.assertEqual(self.client.get('/api/notifications').json['notifications'][0]['kind'],'support_reply')

    def test_weekly_meal_plans_validate_items_and_are_private(self):
        self.login()
        start=date.today()+timedelta(days=3)
        selection={'date':start.isoformat(),'meal':'Breakfast','food_id':1,'quantity':2}
        created=self.request('POST','/api/meal-plans',{'name':'My week','start_date':start.isoformat(),'selections':[selection]})
        self.assertEqual(created.status_code,201,created.json)
        self.assertEqual(created.json['total_estimate'],110)
        self.assertEqual(self.client.get('/api/meal-plans').json['plans'][0]['selections'][0]['name'],'Poha')
        wrong_meal={**selection,'meal':'Dinner'}
        self.assertEqual(self.request('POST','/api/meal-plans',{'start_date':start.isoformat(),'selections':[wrong_meal]}).status_code,400)
        plan_id=created.json['id']
        self.request('POST','/api/logout')
        self.request('POST','/api/register',{'name':'Other Planner','email':'planner@example.com','phone':'9222222222','password':'password123'})
        self.assertEqual(self.request('DELETE',f'/api/meal-plans/{plan_id}').status_code,404)

    def test_admin_can_create_and_disable_coupon(self):
        self.login('admin@example.com','admin123')
        body={'code':'LUNCH5','kind':'fixed','amount':5,'min_order':50}
        created=self.request('POST','/api/admin/coupons',body)
        self.assertEqual(created.status_code,201,created.json)
        self.assertEqual(self.request('POST','/api/admin/coupons',body).status_code,409)
        self.assertEqual(self.request('PATCH',f"/api/admin/coupons/{created.json['id']}",{'active':False}).status_code,200)
        self.assertFalse(self.client.get('/api/admin/coupons').json['coupons'][0]['active'])

    def test_coupon_expiry_and_customer_restrictions_are_enforced(self):
        self.login()
        c=webapp.sqlite3.connect(webapp.DB)
        admin_id=c.execute("SELECT id FROM users WHERE email='admin@example.com'").fetchone()[0]
        c.execute("INSERT INTO coupons(code,kind,amount,expires_at) VALUES('PAST','fixed',10,?)",((date.today()-timedelta(days=1)).isoformat(),))
        c.execute("INSERT INTO coupons(code,kind,amount,customer_id) VALUES('PRIVATE','fixed',10,?)",(admin_id,))
        c.commit();c.close()
        items=[{'id':1,'quantity':1}]
        self.assertEqual(self.request('POST','/api/coupons/quote',{'code':'PAST','items':items}).status_code,400)
        self.assertEqual(self.request('POST','/api/coupons/quote',{'code':'PRIVATE','items':items}).status_code,400)

    def test_cutoff_and_payment_simulation(self):
        self.login()
        data = self.delivery(payment_method='TEST', test_outcome='success')
        c = webapp.sqlite3.connect(webapp.DB)
        c.execute('UPDATE slots SET cutoff_minutes=1440 WHERE id=?', (data['slot_id'],)); c.commit(); c.close()
        data['date'] = date.today().isoformat()
        self.assertEqual(self.request('POST', '/api/orders', data).status_code, 400)
        data['date'] = (date.today()+timedelta(days=2)).isoformat()
        c=webapp.sqlite3.connect(webapp.DB);c.execute('UPDATE slots SET cutoff_minutes=0 WHERE id=?',(data['slot_id'],));c.commit();c.close()
        success = self.request('POST', '/api/orders', data)
        self.assertEqual(success.status_code, 201, success.json)
        self.assertEqual(success.json['order']['payment_status'], 'Paid (Test)')
        data['test_outcome'] = 'failure'
        data['idempotency_key'] = secrets.token_urlsafe(24)
        failed = self.request('POST', '/api/orders', data)
        self.assertEqual(failed.status_code, 201, failed.json)
        self.assertEqual(failed.json['order']['payment_status'], 'Failed (Test)')
        self.assertEqual(failed.json['order']['status'], 'Rejected')

    def test_test_payments_are_disabled_in_production(self):
        self.login()
        previous=webapp.PRODUCTION
        webapp.PRODUCTION=True
        try:
            self.assertFalse(self.client.get('/api/config').json['test_payments_enabled'])
            denied=self.request('POST','/api/orders',self.delivery(payment_method='TEST',test_outcome='success'))
            self.assertEqual(denied.status_code,400)
            self.assertIn('disabled in production',denied.json['error'])
        finally:webapp.PRODUCTION=previous

    def test_role_controls_and_delivery_assignment(self):
        self.assertEqual(self.client.get('/api/admin/summary').status_code, 401)
        self.login()
        o = self.request('POST', '/api/orders', self.delivery()).json['order']
        self.assertEqual(self.client.get('/api/admin/summary').status_code, 403)
        self.request('POST', '/api/logout')
        self.login('admin@example.com','admin123')
        self.assertEqual(self.request('PATCH', f"/api/admin/orders/{o['id']}", {'status':'Ready for Pickup'}).status_code,409)
        self.assertEqual(self.request('PATCH', f"/api/admin/orders/{o['id']}", {'status':'Confirmed'}).status_code,200)
        self.assertEqual(self.request('PATCH', f"/api/admin/orders/{o['id']}", {'status':'Ready for Pickup'}).status_code,409)
        self.assertEqual(self.request('PATCH', f"/api/admin/orders/{o['id']}", {'status':'Preparing'}).status_code,200)
        self.assertEqual(self.request('PATCH', f"/api/admin/orders/{o['id']}", {'status':'Ready for Pickup'}).status_code,200)
        c=webapp.sqlite3.connect(webapp.DB);delivery_id=c.execute("SELECT id FROM users WHERE role='delivery'").fetchone()[0];c.close()
        self.request('PATCH', f"/api/admin/orders/{o['id']}", {'delivery_id':delivery_id})
        self.request('POST', '/api/logout')
        self.login('delivery@example.com','delivery123')
        route = self.client.get('/api/orders')
        self.assertEqual(route.status_code, 200, route.json)
        self.assertEqual([item['id'] for item in route.json['orders']], [o['id']])
        self.assertEqual(self.request('PATCH', f"/api/delivery/orders/{o['id']}", {'action':'delivered'}).status_code,409)
        self.assertEqual(self.request('PATCH', f"/api/delivery/orders/{o['id']}", {'action':'picked'}).status_code,200)
        self.assertEqual(self.request('PATCH', f"/api/delivery/orders/{o['id']}", {'action':'collected'}).status_code,409)
        self.assertEqual(self.request('PATCH', f"/api/delivery/orders/{o['id']}", {'action':'delivered'}).status_code,200)
        self.assertEqual(self.request('PATCH', f"/api/delivery/orders/{o['id']}", {'action':'collected'}).status_code,200)
        self.request('POST','/api/logout')
        self.login('admin@example.com','admin123')
        self.assertEqual(self.request('PATCH',f"/api/admin/orders/{o['id']}",{'status':'Cancelled'}).status_code,409)
        self.assertEqual(self.request('PATCH', f"/api/delivery/orders/{o['id']+999}", {'action':'picked'}).status_code,403)

    def test_live_delivery_location_is_private_validated_and_removed_on_delivery(self):
        self.login()
        order=self.request('POST','/api/orders',self.delivery()).json['order']
        self.request('POST','/api/logout')
        self.login('admin@example.com','admin123')
        for status in ('Confirmed','Preparing','Ready for Pickup'):
            self.assertEqual(self.request('PATCH',f"/api/admin/orders/{order['id']}",{'status':status}).status_code,200)
        c=webapp.sqlite3.connect(webapp.DB)
        delivery_id=c.execute("SELECT id FROM users WHERE role='delivery'").fetchone()[0]
        c.close()
        self.assertEqual(self.request('PATCH',f"/api/admin/orders/{order['id']}",{'delivery_id':delivery_id}).status_code,200)
        self.request('POST','/api/logout')
        self.login('delivery@example.com','delivery123')
        self.assertEqual(self.request('PUT',f"/api/delivery/orders/{order['id']}/location",{'latitude':19.076,'longitude':72.8777}).status_code,409)
        self.assertEqual(self.request('PATCH',f"/api/delivery/orders/{order['id']}",{'action':'picked'}).status_code,200)
        invalid=self.request('PUT',f"/api/delivery/orders/{order['id']}/location",{'latitude':91,'longitude':-73})
        self.assertEqual(invalid.status_code,400)
        self.assertEqual(self.request('PUT',f"/api/delivery/orders/{order['id']}/location",{'latitude':19.076,'longitude':72.8777,'accuracy_m':12}).status_code,200)
        self.request('POST','/api/logout')
        self.login()
        location=self.client.get(f"/api/orders/{order['id']}/location")
        self.assertEqual(location.status_code,200)
        self.assertTrue(location.json['available'])
        self.assertEqual(location.json['location']['latitude'],19.076)
        self.request('POST','/api/logout')
        self.login('delivery@example.com','delivery123')
        self.assertEqual(self.request('DELETE',f"/api/delivery/orders/{order['id']}/location").status_code,200)
        self.request('POST','/api/logout')
        self.login()
        self.assertFalse(self.client.get(f"/api/orders/{order['id']}/location").json['available'])
        self.request('POST','/api/logout')
        self.assertEqual(self.request('POST','/api/register',{'name':'Another Resident','email':'other@example.com','phone':'1234567890','password':'password123'}).status_code,200)
        self.assertEqual(self.client.get(f"/api/orders/{order['id']}/location").status_code,404)
        self.request('POST','/api/logout')
        self.login('delivery@example.com','delivery123')
        self.assertEqual(self.request('PATCH',f"/api/delivery/orders/{order['id']}",{'action':'delivered'}).status_code,200)
        self.request('POST','/api/logout')
        self.login()
        stopped=self.client.get(f"/api/orders/{order['id']}/location")
        self.assertEqual(stopped.status_code,200)
        self.assertFalse(stopped.json['available'])


if __name__ == '__main__':
    unittest.main()
