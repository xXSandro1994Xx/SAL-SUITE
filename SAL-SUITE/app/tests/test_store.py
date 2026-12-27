import hashlib
import hmac
import os
import re
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from unittest.mock import patch

os.environ['DATABASE_URL'] = 'sqlite://'

import main
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        main.Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        with self.Session() as db:
            self.admin = main.User(username='admin-test', password_hash='x', role='admin')
            self.employee = main.User(username='shop-test', password_hash='x', role='edit', allowed_views='work,shop')
            self.other = main.User(username='other-test', password_hash='x', role='edit', allowed_views='work')
            self.shop = main.Shop(name='Test Shop', support_channel='Technik01')
            db.add_all([self.admin, self.employee, self.other, self.shop])
            db.commit()
            self.admin_token = main.create_session_token(self.admin)
            self.employee_token = main.create_session_token(self.employee)
            self.other_token = main.create_session_token(self.other)
            self.shop_id = self.shop.id

        def get_test_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()
        main.app.dependency_overrides[main.get_db] = get_test_db
        self.client = TestClient(main.app)
        self.login(self.admin_token)

    def tearDown(self):
        self.client.close()
        main.app.dependency_overrides.clear()
        self.engine.dispose()

    def login(self, token):
        self.client.cookies.set('ret_user', token)
        self.csrf = hmac.new(main.SECRET_SALT.encode(), ('store:' + token).encode(), hashlib.sha256).hexdigest()

    def post(self, url, data):
        return self.client.post(url, data={'csrf_token': self.csrf, **data}, follow_redirects=False)

    def create_front_and_product(self):
        self.assertEqual(self.post('/store/manage/demo', {}).status_code, 303)
        self.assertEqual(self.post('/store/manage/demo', {}).status_code, 303)
        self.assertEqual(self.post('/store/manage/front', {'shop_id': self.shop_id, 'title': 'Mein Shop', 'slug': 'mein-shop', 'theme': 'modern'}).status_code, 303)
        self.assertEqual(self.client.get('/shop/mein-shop').status_code, 404)
        with self.Session() as db:
            fronts = main.Base.metadata.tables['store_fronts']
            products = main.Base.metadata.tables['store_products']
            front_id = db.execute(select(fronts.c.id)).scalar_one()
            product_ids = db.execute(select(products.c.id)).scalars().all()
            self.assertEqual(len(product_ids), 8)
        self.assertEqual(self.post(f'/store/manage/front/{front_id}', {'title': 'Mein Shop', 'theme': 'dark', 'active': '1', 'product_ids': [str(product_ids[0])]}).status_code, 303)
        return front_id, product_ids

    def test_permissions_and_csrf(self):
        self.client.cookies.clear()
        self.assertEqual(self.client.post('/store/manage/demo', data={'csrf_token': 'x'}).status_code, 403)
        self.login(self.other_token)
        self.assertEqual(self.post('/store/manage/demo', {}).status_code, 403)
        self.login(self.employee_token)
        self.assertEqual(self.client.post('/store/manage/demo', data={'csrf_token': 'wrong'}).status_code, 403)
        self.assertEqual(self.post('/store/manage/demo', {}).status_code, 303)
        with patch.object(main, 'render_layout', side_effect=lambda user, db, tab, content, **kwargs: content):
            self.assertIn('Shop-Verwaltung', self.client.get('/?tab=shop').text)

    def test_shop_activation_control_and_centered_menu(self):
        front_id, ids = self.create_front_and_product()
        with patch.object(main, 'render_layout', side_effect=lambda user, db, tab, content, **kwargs: content):
            page = self.client.get('/?tab=shop').text
        self.assertRegex(page, r'<input type="checkbox" name="active" value="1" checked>')
        self.assertIn('justify-content:center', page)
        self.assertEqual(self.post(f'/store/manage/front/{front_id}', {'title': 'Mein Shop', 'theme': 'dark', 'product_ids': [str(ids[0])]}).status_code, 303)
        self.assertEqual(self.client.get('/shop/mein-shop').status_code, 404)
        with patch.object(main, 'render_layout', side_effect=lambda user, db, tab, content, **kwargs: content):
            page = self.client.get('/?tab=shop').text
        self.assertRegex(page, r'<input type="checkbox" name="active" value="1"\s*>')
        self.assertEqual(self.post(f'/store/manage/front/{front_id}', {'title': 'Mein Shop', 'theme': 'dark', 'active': '1', 'product_ids': [str(ids[0])]}).status_code, 303)
        self.assertEqual(self.client.get('/shop/mein-shop').status_code, 200)

    def test_product_image_management_and_public_listing_scope(self):
        import io
        from PIL import Image
        front_id, ids = self.create_front_and_product()
        buffer = io.BytesIO()
        Image.new('RGB', (2, 2), 'red').save(buffer, format='PNG')
        png = buffer.getvalue()
        path = f'/store/manage/product/{ids[0]}/image'
        public = f'/shop/mein-shop/product/{ids[0]}/image'
        self.login(self.other_token)
        self.assertEqual(self.client.post(path, data={'csrf_token': self.csrf}, files={'image': ('x.png', png, 'image/png')}).status_code, 403)
        self.login(self.employee_token)
        self.assertEqual(self.client.post(path, data={'csrf_token': 'wrong'}, files={'image': ('x.png', png, 'image/png')}).status_code, 403)
        self.assertEqual(self.client.post(path, data={'csrf_token': self.csrf}, files={'image': ('x.png', b'not png', 'image/png')}).status_code, 400)
        self.assertEqual(self.client.post(path, data={'csrf_token': self.csrf}, files={'image': ('x.png', png, 'image/png')}, follow_redirects=False).status_code, 303)
        self.assertEqual(self.client.get(public).content, png)
        self.assertIn(public, self.client.get('/shop/mein-shop').text)
        self.assertEqual(self.client.post(f'/store/manage/product/{ids[1]}/image', data={'csrf_token': self.csrf}, files={'image': ('x.png', png, 'image/png')}, follow_redirects=False).status_code, 303)
        self.assertEqual(self.client.get(f'/shop/mein-shop/product/{ids[1]}/image').status_code, 404)
        self.assertEqual(self.client.get('/shop/missing/product/1/image').status_code, 404)
        self.assertEqual(self.post(f'/store/manage/front/{front_id}', {'title': 'Mein Shop', 'theme': 'dark', 'active': '1'}).status_code, 303)
        self.assertEqual(self.client.get(public).status_code, 404)
        self.assertEqual(self.post(path + '/delete', {}).status_code, 303)
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_create_store_select_products_theme_and_inquiry(self):
        front_id, ids = self.create_front_and_product()
        page = self.client.get('/shop/mein-shop')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Mein Shop', page.text)
        self.assertIn('#a855f7', page.text)
        self.assertIn('unverbindliche Anfrage', page.text)
        payload = {'name': 'Kunde', 'email': 'kunde@example.test', 'message': 'Bitte melden', 'items': [{'id': ids[0], 'quantity': 2}]}
        response = self.client.post('/shop/mein-shop/inquiry', json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertRegex(response.json()['reference'], r'^[A-F0-9]{16}$')
        with self.Session() as db:
            products = main.Base.metadata.tables['store_products']
            inquiries = main.Base.metadata.tables['store_inquiries']
            self.assertEqual(db.execute(select(products.c.stock).where(products.c.id == ids[0])).scalar_one(), 3)
            self.assertEqual(db.execute(select(inquiries.c.total)).scalar_one(), Decimal('598.00'))
        self.login(self.employee_token)
        with patch.object(main, 'render_layout', side_effect=lambda user, db, tab, content, **kwargs: content):
            html = self.client.get('/?tab=shop&store_section=inquiries').text
            self.assertIn('kunde@example.test', html)
            self.assertIn('DEMO-', html)

    def test_unlisted_stock_and_input_validation(self):
        _, ids = self.create_front_and_product()
        def send(product_id, quantity):
            return self.client.post('/shop/mein-shop/inquiry', json={'name': 'A', 'email': 'a@example.test', 'items': [{'id': product_id, 'quantity': quantity}]})
        self.assertEqual(send(ids[1], 1).status_code, 409)
        self.assertEqual(send(ids[0], 4).status_code, 409)
        self.assertEqual(send(ids[0], True).status_code, 400)
        self.assertEqual(self.client.post('/shop/mein-shop/inquiry', content=b'x' * 32769).status_code, 413)
        self.assertEqual(self.post('/store/manage/product', {'sku': 'bad', 'name': 'Bad', 'category_id': 1, 'price': '-2', 'stock': '1'}).status_code, 400)
        with self.Session() as db:
            self.assertEqual(db.execute(select(main.Base.metadata.tables['store_inquiries'])).all(), [])

    def test_two_shops_use_one_stock(self):
        _, ids = self.create_front_and_product()
        with self.Session() as db:
            second = main.Shop(name='Zweiter Shop')
            db.add(second)
            db.commit()
            second_id = second.id
        self.assertEqual(self.post('/store/manage/front', {'shop_id': second_id, 'title': 'Zweiter', 'slug': 'zweiter', 'theme': 'nature'}).status_code, 303)
        with self.Session() as db:
            fronts = main.Base.metadata.tables['store_fronts']
            front2 = db.execute(select(fronts.c.id).where(fronts.c.slug == 'zweiter')).scalar_one()
        self.assertEqual(self.post(f'/store/manage/front/{front2}', {'title': 'Zweiter', 'theme': 'nature', 'active': '1', 'product_ids': [str(ids[0])]}).status_code, 303)
        with self.Session() as db:
            products = main.Base.metadata.tables['store_products']
            item = db.execute(select(products).where(products.c.id == ids[0])).mappings().one()
            self.assertEqual(self.post(f'/store/manage/product/{ids[0]}', {'sku': item['sku'], 'name': item['name'], 'category_id': item['category_id'], 'description': item['description'], 'price': '10', 'stock': '0', 'active': '1'}).status_code, 303)
        self.assertIn('Derzeit nicht verfügbar', self.client.get('/shop/mein-shop').text)
        self.assertIn('Derzeit nicht verfügbar', self.client.get('/shop/zweiter').text)

    def test_per_shop_quantity_limits(self):
        front1, ids = self.create_front_and_product()
        self.assertEqual(self.post('/store/manage/front', {'new_shop_name': 'Zweite Firma', 'title': 'Zweiter', 'slug': 'zweiter', 'theme': 'nature'}).status_code, 303)
        with self.Session() as db:
            fronts = main.Base.metadata.tables['store_fronts']
            front2 = db.execute(select(fronts.c.id).where(fronts.c.slug == 'zweiter')).scalar_one()
        def save(front, title, theme, limit=None):
            data = {'title': title, 'theme': theme, 'active': '1', 'product_ids': [str(ids[0])]}
            if limit is not None:
                data[f'limit_{ids[0]}'] = limit
            return self.post(f'/store/manage/front/{front}', data)
        self.assertEqual(save(front1, 'Mein Shop', 'dark', '1').status_code, 303)
        self.assertEqual(save(front2, 'Zweiter', 'nature', '2').status_code, 303)
        self.assertIn('Auf Anfrage verfügbar: 1 Stück', self.client.get('/shop/mein-shop').text)
        self.assertIn('Auf Anfrage verfügbar: 2 Stück', self.client.get('/shop/zweiter').text)
        def send(slug, quantity):
            return self.client.post(f'/shop/{slug}/inquiry', json={'name': 'A', 'email': 'a@example.test', 'items': [{'id': ids[0], 'quantity': quantity}]})
        self.assertEqual(send('mein-shop', 2).status_code, 409)
        self.assertEqual(send('zweiter', 2).status_code, 201)
        self.assertEqual(save(front1, 'Mein Shop', 'dark').status_code, 303)
        self.assertEqual(send('mein-shop', 2).status_code, 409)
        self.assertEqual(save(front1, 'Mein Shop', 'dark', '-1').status_code, 400)
        self.assertEqual(save(front1, 'Mein Shop', 'dark', '1000001').status_code, 400)
        self.assertEqual(save(front1, 'Mein Shop', 'dark', '0').status_code, 303)
        self.assertIn('Derzeit nicht verfügbar', self.client.get('/shop/mein-shop').text)
        self.assertEqual(send('mein-shop', 1).status_code, 409)
        self.assertEqual(save(front1, 'Mein Shop', 'dark', '').status_code, 303)
        self.assertEqual(send('mein-shop', 3).status_code, 201)
        self.assertEqual(save(front1, 'Mein Shop', 'dark', '8').status_code, 303)
        self.assertIn('Auf Anfrage verfügbar: 3 Stück', self.client.get('/shop/mein-shop').text)
        self.assertEqual(send('mein-shop', 4).status_code, 409)
        self.assertEqual(self.post(f'/store/manage/front/{front1}', {'title': 'Mein Shop', 'theme': 'dark', 'active': '1'}).status_code, 303)
        self.assertEqual(save(front1, 'Mein Shop', 'dark').status_code, 303)
        self.assertIn('Auf Anfrage verfügbar: 3 Stück', self.client.get('/shop/mein-shop').text)

    def test_example_shops_are_inactive_idempotent_and_use_separate_themes(self):
        self.login(self.other_token)
        self.assertEqual(self.post('/store/manage/example-fronts', {}).status_code, 403)
        self.login(self.admin_token)
        self.assertEqual(self.post('/store/manage/example-fronts', {}).status_code, 303)
        self.assertEqual(self.post('/store/manage/example-fronts', {}).status_code, 303)
        with self.Session() as db:
            fronts = main.Base.metadata.tables['store_fronts']
            rows = db.execute(select(fronts).order_by(fronts.c.slug)).mappings().all()
            self.assertEqual([(r['slug'], r['theme'], r['active']) for r in rows], [('SAL Suite', 'hardware', False), ('software-billiger', 'software', False)])
            self.assertEqual(db.get(main.Shop, rows[0]['shop_id']).name, 'GPC GmbH (PC Billiger)')
            self.assertEqual(db.get(main.Shop, rows[1]['shop_id']).name, 'FBS Allgäu GmbH (Software Billiger)')
            ids = [r['id'] for r in rows]
        self.assertEqual(self.client.get('/shop/SAL Suite').status_code, 404)
        self.assertEqual(self.post('/store/manage/demo', {}).status_code, 303)
        with self.Session() as db:
            products = main.Base.metadata.tables['store_products']
            product_id = db.execute(select(products.c.id)).scalars().first()
        for front_id, title, theme in zip(ids, ('PC Billiger', 'Software Billiger'), ('hardware', 'software')):
            self.assertEqual(self.post(f'/store/manage/front/{front_id}', {'title': title, 'theme': theme, 'active': '1', 'product_ids': [str(product_id)]}).status_code, 303)
        pc = self.client.get('/shop/SAL Suite').text
        software = self.client.get('/shop/software-billiger').text
        self.assertIn('#d31335', pc)
        self.assertIn('#ef6900', software)
        self.assertIn('Software für deinen Alltag.', software)
        self.assertIn('data-category-filter=', pc)
        self.assertIn('Art.-Nr.', pc)
        self.assertIn('unverbindliche Anfrage', software)
        self.assertEqual(self.post('/store/manage/example-fronts', {}).status_code, 303)
        self.assertEqual(self.client.get('/shop/SAL Suite').status_code, 200)

    def test_example_slug_conflict_does_not_create_partial_shops(self):
        self.assertEqual(self.post('/store/manage/front', {'shop_id': self.shop_id, 'title': 'Anderer', 'slug': 'software-billiger', 'theme': 'modern'}).status_code, 303)
        self.assertEqual(self.post('/store/manage/example-fronts', {}).status_code, 409)
        with self.Session() as db:
            fronts = main.Base.metadata.tables['store_fronts']
            self.assertEqual(len(db.execute(select(fronts)).all()), 1)
            self.assertIsNone(db.query(main.Shop).filter_by(name='GPC GmbH (PC Billiger)').first())

    def test_internal_order_stock_cancellation_and_shipping(self):
        _, ids = self.create_front_and_product()
        self.assertEqual(self.post('/store/manage/front', {'new_shop_name': 'Zweite Firma', 'title': 'Zweiter', 'slug': 'zweiter', 'theme': 'nature'}).status_code, 303)
        with self.Session() as db:
            fronts = main.Base.metadata.tables['store_fronts']
            front2 = db.execute(select(fronts.c.id).where(fronts.c.slug == 'zweiter')).scalar_one()
        self.assertEqual(self.post(f'/store/manage/front/{front2}', {'title': 'Zweiter', 'theme': 'nature', 'active': '1', 'product_ids': [str(ids[0])]}).status_code, 303)
        payload = {'name': 'Kunde', 'email': 'kunde@example.test', 'items': [{'id': ids[0], 'quantity': 2}]}
        self.assertEqual(self.client.post('/shop/mein-shop/inquiry', json=payload).status_code, 201)
        with self.Session() as db:
            inquiries = main.Base.metadata.tables['store_inquiries']
            inquiry_id = db.execute(select(inquiries.c.id)).scalar_one()
            products = main.Base.metadata.tables['store_products']
            self.assertEqual(db.execute(select(products.c.stock).where(products.c.id == ids[0])).scalar_one(), 3)
        self.login(self.other_token)
        self.assertEqual(self.post(f'/store/manage/inquiry/{inquiry_id}/accept', {}).status_code, 403)
        self.login(self.employee_token)
        self.assertEqual(self.post(f'/store/manage/inquiry/{inquiry_id}/accept', {}).status_code, 303)
        self.assertEqual(self.post(f'/store/manage/inquiry/{inquiry_id}/accept', {}).status_code, 409)
        self.assertIn('Auf Anfrage verfügbar: 1 Stück', self.client.get('/shop/zweiter').text)
        with self.Session() as db:
            orders = main.Base.metadata.tables['store_orders']
            order_id = db.execute(select(orders.c.id)).scalar_one()
            self.assertEqual(db.execute(select(products.c.stock).where(products.c.id == ids[0])).scalar_one(), 1)
            item = db.execute(select(products).where(products.c.id == ids[0])).mappings().one()
        stale = {'sku': item['sku'], 'name': item['name'], 'category_id': item['category_id'], 'description': item['description'], 'price': str(item['price']), 'stock': '3', 'expected_stock': '3', 'active': '1'}
        self.assertEqual(self.post(f'/store/manage/product/{ids[0]}', stale).status_code, 409)
        self.assertEqual(self.post(f'/store/manage/order/{order_id}', {'action': 'cancel'}).status_code, 303)
        self.assertEqual(self.post(f'/store/manage/order/{order_id}', {'action': 'cancel'}).status_code, 409)
        self.assertIn('Auf Anfrage verfügbar: 3 Stück', self.client.get('/shop/zweiter').text)
        with self.Session() as db:
            self.assertEqual(db.execute(select(products.c.stock).where(products.c.id == ids[0])).scalar_one(), 3)
        self.assertEqual(self.client.post('/shop/mein-shop/inquiry', json=payload).status_code, 201)
        with self.Session() as db:
            inquiry2 = db.execute(select(inquiries.c.id).order_by(inquiries.c.id.desc())).scalars().first()
        self.assertEqual(self.post(f'/store/manage/inquiry/{inquiry2}/accept', {}).status_code, 303)
        with self.Session() as db:
            order2 = db.execute(select(orders.c.id).order_by(orders.c.id.desc())).scalars().first()
        self.assertEqual(self.post(f'/store/manage/order/{order2}', {'action': 'process'}).status_code, 303)
        self.assertEqual(self.post(f'/store/manage/order/{order2}', {'action': 'cancel'}).status_code, 409)
        self.assertEqual(self.post(f'/store/manage/order/{order2}', {'action': 'ship'}).status_code, 303)
        self.assertEqual(self.post(f'/store/manage/order/{order2}', {'action': 'cancel'}).status_code, 409)
        with self.Session() as db:
            self.assertEqual(db.execute(select(products.c.stock).where(products.c.id == ids[0])).scalar_one(), 1)

    def test_competing_orders_cannot_sell_the_same_stock(self):
        with tempfile.TemporaryDirectory() as directory:
            self.engine.dispose()
            database = os.path.join(directory, 'stock.db')
            self.engine = create_engine('sqlite://', creator=lambda: sqlite3.connect(database, timeout=10, check_same_thread=False))
            main.Base.metadata.create_all(self.engine)
            self.Session = sessionmaker(bind=self.engine)
            with self.Session() as db:
                admin = main.User(username='admin-test', password_hash='x', role='admin')
                shop = main.Shop(name='Test Shop', support_channel='Technik01')
                db.add_all([admin, shop])
                db.commit()
                self.shop_id = shop.id
                token = main.create_session_token(admin)
            self.login(token)
            def get_test_db():
                db = self.Session()
                try:
                    yield db
                finally:
                    db.close()
            main.app.dependency_overrides[main.get_db] = get_test_db
            _, ids = self.create_front_and_product()
            payload = {'name': 'Kunde', 'email': 'kunde@example.test', 'items': [{'id': ids[0], 'quantity': 2}]}
            for _ in range(2):
                self.assertEqual(self.client.post('/shop/mein-shop/inquiry', json=payload).status_code, 201)
            with self.Session() as db:
                inquiries = main.Base.metadata.tables['store_inquiries']
                inquiry_ids = db.execute(select(inquiries.c.id).order_by(inquiries.c.id)).scalars().all()
            barrier = threading.Barrier(2)
            def accept(inquiry_id):
                barrier.wait(timeout=10)
                return self.post(f'/store/manage/inquiry/{inquiry_id}/accept', {}).status_code
            with ThreadPoolExecutor(max_workers=2) as executor:
                statuses = list(executor.map(accept, inquiry_ids))
            self.assertEqual(sorted(statuses), [303, 409])
            with self.Session() as db:
                products = main.Base.metadata.tables['store_products']
                self.assertEqual(db.execute(select(products.c.stock).where(products.c.id == ids[0])).scalar_one(), 1)
                self.assertEqual(len(db.execute(select(main.Base.metadata.tables['store_orders'])).all()), 1)
            self.engine.dispose()

    def test_order_acceptance_respects_changed_shop_limit(self):
        front, ids = self.create_front_and_product()
        payload = {'name': 'Kunde', 'email': 'kunde@example.test', 'items': [{'id': ids[0], 'quantity': 2}]}
        self.assertEqual(self.client.post('/shop/mein-shop/inquiry', json=payload).status_code, 201)
        with self.Session() as db:
            inquiries = main.Base.metadata.tables['store_inquiries']
            inquiry_id = db.execute(select(inquiries.c.id)).scalar_one()
        self.assertEqual(self.post(f'/store/manage/front/{front}', {'title': 'Mein Shop', 'theme': 'dark', 'active': '1', 'product_ids': [str(ids[0])], f'limit_{ids[0]}': '1'}).status_code, 303)
        self.assertEqual(self.post(f'/store/manage/inquiry/{inquiry_id}/accept', {}).status_code, 409)
        with self.Session() as db:
            products = main.Base.metadata.tables['store_products']
            self.assertEqual(db.execute(select(products.c.stock).where(products.c.id == ids[0])).scalar_one(), 3)
            self.assertEqual(db.execute(select(inquiries.c.status)).scalar_one(), 'open')

    def test_order_acceptance_rolls_back_all_items_if_stock_insufficient(self):
        front, ids = self.create_front_and_product()
        self.assertEqual(self.post(f'/store/manage/front/{front}', {'title': 'Mein Shop', 'theme': 'dark', 'active': '1', 'product_ids': [str(ids[0]), str(ids[1])]}).status_code, 303)
        payload = {'name': 'Kunde', 'email': 'kunde@example.test', 'items': [{'id': ids[0], 'quantity': 2}, {'id': ids[1], 'quantity': 2}]}
        self.assertEqual(self.client.post('/shop/mein-shop/inquiry', json=payload).status_code, 201)
        with self.Session() as db:
            products = main.Base.metadata.tables['store_products']
            inquiries = main.Base.metadata.tables['store_inquiries']
            inquiry_id = db.execute(select(inquiries.c.id)).scalar_one()
            db.execute(products.update().where(products.c.id == ids[1]).values(stock=1))
            db.commit()
        self.assertEqual(self.post(f'/store/manage/inquiry/{inquiry_id}/accept', {}).status_code, 409)
        with self.Session() as db:
            self.assertEqual(db.execute(select(products.c.stock).where(products.c.id == ids[0])).scalar_one(), 3)
            self.assertEqual(db.execute(select(inquiries.c.status)).scalar_one(), 'open')
            self.assertEqual(db.execute(select(main.Base.metadata.tables['store_orders'])).all(), [])

    def test_customer_account_checkout_and_admin_order_workflow(self):
        _, ids = self.create_front_and_product()
        csrf = hmac.new(main.SECRET_SALT.encode(), b'store-customer-csrf:', hashlib.sha256).hexdigest()
        response = self.client.post('/shop/mein-shop/konto', data={'csrf_token': csrf, 'action': 'register', 'name': 'Shopkunde', 'email': 'checkout@example.test', 'address': 'Musterstraße 1', 'password': 'EinSehrSicheresPasswort!'}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.client.cookies.delete('store_customer')
        login_response = self.client.post('/shop/mein-shop/konto', data={'csrf_token': csrf, 'action': 'login', 'email': 'checkout@example.test', 'password': 'EinSehrSicheresPasswort!'}, follow_redirects=False)
        self.assertEqual(login_response.status_code, 303)
        account_cookie = self.client.cookies.get('store_customer')
        self.assertTrue(account_cookie)
        self.assertEqual(self.post('/store/manage/payment-config', {'bank_name': 'Testbank', 'account_holder': 'SAL Test', 'iban': 'DE001234', 'bic': 'TESTDEFF', 'paypal_mode': 'sandbox'}).status_code, 303)
        checkout = self.client.post('/shop/mein-shop/checkout', json={'payment_method': 'bank', 'items': [{'id': ids[0], 'quantity': 2}]})
        self.assertEqual(checkout.status_code, 201, checkout.text)
        self.assertEqual(checkout.json()['transfer']['amount'], '598.00')
        self.assertTrue(checkout.json()['reference'])
        with self.Session() as db:
            products = main.Base.metadata.tables['store_products']
            orders = main.Base.metadata.tables['store_checkout_orders']
            self.assertEqual(db.execute(select(products.c.stock).where(products.c.id == ids[0])).scalar_one(), 1)
            self.assertEqual(db.execute(select(orders.c.payment_method)).scalar_one(), 'bank')
        customer_csrf = hmac.new(main.SECRET_SALT.encode(), ('store-customer-csrf:' + account_cookie).encode(), hashlib.sha256).hexdigest()
        profile = self.client.post('/shop/mein-shop/konto', data={'csrf_token': customer_csrf, 'action': 'profile', 'name': 'Shopkunde Aktualisiert', 'address': 'Musterstraße 2'}, follow_redirects=False)
        self.assertEqual(profile.status_code, 303)
        account = self.client.get('/shop/mein-shop/konto')
        self.assertIn('Shopkunde Aktualisiert', account.text)
        self.assertIn('Meine Bestellungen', account.text)
        with self.Session() as db:
            order_id = db.execute(select(main.Base.metadata.tables['store_checkout_orders'].c.id)).scalar_one()
        self.assertEqual(self.post(f'/store/manage/checkout/{order_id}', {'action': 'paid'}).status_code, 303)
        self.assertEqual(self.post(f'/store/manage/checkout/{order_id}', {'action': 'save', 'invoice_no': 'RE-2026-99', 'create_configuration': '1'}).status_code, 303)
        with self.Session() as db:
            orders = main.Base.metadata.tables['store_checkout_orders']
            row = db.execute(select(orders.c.invoice_no, orders.c.configuration_created).where(orders.c.id == order_id)).one()
            self.assertEqual(row.invoice_no, 'RE-2026-99')
            self.assertTrue(row.configuration_created)
        self.assertEqual(self.post(f'/store/manage/checkout/{order_id}', {'action': 'save', 'invoice_no': 'RE-2026-99', 'create_configuration': '1'}).status_code, 409)
        self.assertEqual(self.post(f'/store/manage/checkout/{order_id}', {'action': 'process'}).status_code, 303)
        self.assertEqual(self.post(f'/store/manage/checkout/{order_id}', {'action': 'cancel'}).status_code, 409)
        printed = self.post(f'/store/manage/checkout/{order_id}', {'action': 'printed'})
        self.assertEqual(printed.status_code, 303)
        self.assertEqual(self.client.get(f'/store/manage/checkout/{order_id}/print').status_code, 200)
        second = self.client.post('/shop/mein-shop/checkout', json={'payment_method': 'bank', 'items': [{'id': ids[0], 'quantity': 1}]})
        self.assertEqual(second.status_code, 201)
        with self.Session() as db:
            second_order_id = db.execute(select(main.Base.metadata.tables['store_checkout_orders'].c.id).order_by(main.Base.metadata.tables['store_checkout_orders'].c.id.desc())).scalars().first()
        self.assertEqual(self.post(f'/store/manage/checkout/{second_order_id}', {'action': 'cancel'}).status_code, 303)
        with self.Session() as db:
            products = main.Base.metadata.tables['store_products']
            self.assertEqual(db.execute(select(products.c.stock).where(products.c.id == ids[0])).scalar_one(), 1)

    def test_paypal_checkout_is_disabled_by_default(self):
        _, ids = self.create_front_and_product()
        self.assertEqual(self.client.post('/shop/mein-shop/checkout', json={'payment_method': 'paypal', 'items': [{'id': ids[0], 'quantity': 1}]}).status_code, 401)
        csrf = hmac.new(main.SECRET_SALT.encode(), b'store-customer-csrf:', hashlib.sha256).hexdigest()
        self.client.post('/shop/mein-shop/konto', data={'csrf_token': csrf, 'action': 'register', 'name': 'Kunde', 'email': 'paypal@example.test', 'address': 'Testadresse 1', 'password': 'EinSehrSicheresPasswort!'}, follow_redirects=False)
        response = self.client.post('/shop/mein-shop/checkout', json={'payment_method': 'paypal', 'items': [{'id': ids[0], 'quantity': 1}]})
        self.assertEqual(response.status_code, 400)
        self.assertIn('nicht aktiviert', response.json()['detail'])

    def test_customer_navigation_privacy_logo_and_test_account(self):
        import io
        from PIL import Image
        front, ids = self.create_front_and_product()
        buffer = io.BytesIO()
        Image.new('RGB', (1, 1)).save(buffer, format='PNG')
        png = buffer.getvalue()
        upload = lambda: self.client.post(f'/store/manage/front/{front}/logo', data={'csrf_token': self.csrf}, files={'image': ('logo.png', png, 'image/png')}, follow_redirects=False)
        self.login(self.employee_token)
        self.assertEqual(upload().status_code, 403)
        with patch.object(main, 'render_layout', side_effect=lambda user, db, tab, content, **kwargs: content):
            self.assertEqual(self.client.get('/?tab=shop&store_section=customers').status_code, 403)
            self.assertNotIn('Logo hochladen', self.client.get('/?tab=shop').text)
        self.login(self.admin_token)
        bad_csrf = self.client.post(f'/store/manage/front/{front}/logo', data={'csrf_token': 'wrong'}, files={'image': ('logo.png', png, 'image/png')})
        self.assertEqual(bad_csrf.status_code, 403)
        invalid = self.client.post(f'/store/manage/front/{front}/logo', data={'csrf_token': self.csrf}, files={'image': ('logo.png', b'\x89PNG\r\n\x1a\ninvalid', 'image/png')})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(upload().status_code, 303)
        self.assertEqual(self.client.get('/shop/mein-shop/logo').content, png)
        page = self.client.get('/shop/mein-shop?checkout=1').text
        self.assertIn('/shop/mein-shop/logo', page)
        self.assertIn('id="cart-count"', page)
        self.assertIn('id="cart-total"', page)
        self.assertIn('next=checkout', page)
        account_page = self.client.get('/shop/mein-shop/konto?next=checkout').text
        self.assertIn('name="next_step" value="checkout"', account_page)
        test_customer = self.post('/store/manage/test-customer', {})
        self.assertEqual(test_customer.status_code, 200)
        self.assertEqual(test_customer.headers['cache-control'], 'no-store')
        email = re.search(r'testkunde-[0-9a-f]+@example\.test', test_customer.text).group()
        password = re.search(r'Passwort: <strong>([^<]+)', test_customer.text).group(1)
        csrf = hmac.new(main.SECRET_SALT.encode(), b'store-customer-csrf:', hashlib.sha256).hexdigest()
        login = self.client.post('/shop/mein-shop/konto', data={'csrf_token': csrf, 'action': 'login', 'email': email, 'password': password, 'next_step': 'checkout'}, follow_redirects=False)
        self.assertEqual(login.headers['location'], '/shop/mein-shop?checkout=1')
        self.client.cookies.delete('store_customer')
        unsafe = self.client.post('/shop/mein-shop/konto', data={'csrf_token': csrf, 'action': 'login', 'email': email, 'password': password, 'next_step': 'https://example.test'}, follow_redirects=False)
        self.assertEqual(unsafe.headers['location'], '/shop/mein-shop/konto')
        with patch.object(main, 'render_layout', side_effect=lambda user, db, tab, content, **kwargs: content):
            self.assertIn(email, self.client.get('/?tab=shop&store_section=customers').text)
            self.assertIn('Shop-Untermenü', self.client.get('/?tab=shop&store_section=payments').text)
        self.assertEqual(self.post(f'/store/manage/front/{front}/logo/delete', {}).status_code, 303)
        self.assertEqual(self.client.get('/shop/mein-shop/logo').status_code, 404)

    def test_registration_checkout_and_customer_order_isolation(self):
        _, ids = self.create_front_and_product()
        self.assertEqual(self.post('/store/manage/payment-config', {'account_holder': 'Test GmbH', 'iban': 'DE001234', 'paypal_mode': 'sandbox'}).status_code, 303)
        csrf = hmac.new(main.SECRET_SALT.encode(), b'store-customer-csrf:', hashlib.sha256).hexdigest()
        registration = self.client.post('/shop/mein-shop/konto', data={'csrf_token': csrf, 'action': 'register', 'name': 'Erster Kunde', 'email': 'first@example.test', 'address': 'Testweg 1', 'password': 'EinSehrSicheresPasswort!', 'next_step': 'checkout'}, follow_redirects=False)
        self.assertEqual(registration.headers['location'], '/shop/mein-shop?checkout=1')
        order = self.client.post('/shop/mein-shop/checkout', json={'items': [{'id': ids[0], 'quantity': 1}]})
        self.assertEqual(order.status_code, 201)
        reference = order.json()['reference']
        account = self.client.get('/shop/mein-shop/konto').text
        self.assertIn(reference, account)
        self.assertIn('DEMO-', account)
        self.assertIn('DE001234', account)
        with patch.object(main, 'render_layout', side_effect=lambda user, db, tab, content, **kwargs: content):
            customers = self.client.get('/?tab=shop&store_section=customers').text
            self.assertIn(reference, customers)
            self.assertIn('DEMO-', customers)
        self.client.cookies.delete('store_customer')
        second = self.client.post('/shop/mein-shop/konto', data={'csrf_token': csrf, 'action': 'register', 'name': 'Zweiter Kunde', 'email': 'second@example.test', 'address': 'Testweg 2', 'password': 'EinSehrSicheresPasswort!'}, follow_redirects=False)
        self.assertEqual(second.status_code, 303)
        self.assertNotIn(reference, self.client.get('/shop/mein-shop/konto').text)

    def test_create_new_shop_and_category_management(self):
        response = self.post('/store/manage/front', {'new_shop_name': 'Neue Firma', 'title': 'Neuer Shop', 'slug': 'neu', 'theme': 'modern'})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.post('/store/manage/front', {'new_shop_name': 'neue firma', 'title': 'Andere', 'slug': 'andere', 'theme': 'modern'}).status_code, 409)
        self.assertEqual(self.post('/store/manage/category', {'name': 'Computer'}).status_code, 303)
        with self.Session() as db:
            categories = main.Base.metadata.tables['store_categories']
            category_id = db.execute(select(categories.c.id)).scalar_one()
        self.assertEqual(self.post('/store/manage/category', {'name': 'Hersteller', 'parent_id': category_id}).status_code, 303)
        self.assertEqual(self.post(f'/store/manage/category/{category_id}', {'name': 'PC', 'action': 'rename'}).status_code, 303)
        self.assertEqual(self.post(f'/store/manage/category/{category_id}', {'name': 'PC', 'action': 'delete'}).status_code, 409)
        with self.Session() as db:
            self.assertEqual(db.query(main.Shop).filter_by(name='Neue Firma').one().support_channel, 'Technik01')


if __name__ == '__main__':
    unittest.main()
