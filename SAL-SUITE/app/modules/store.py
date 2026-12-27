from modules.roles import ADMIN_ROLES
"""Shop-Katalog, gemeinsamer Bestand und unverbindliche Bestellanfragen."""
import hashlib
import hmac
import html
import io
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from decimal import Decimal, InvalidOperation

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from PIL import Image, UnidentifiedImageError
from sqlalchemy import Boolean, Column, ForeignKey, Integer, LargeBinary, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.exc import IntegrityError


def register_store(app, Base, get_db, get_current_user, Shop, InvoiceBuild, hash_pw, verify_pw, secret):
    class Category(Base):
        __tablename__ = 'store_categories'
        id = Column(Integer, primary_key=True)
        name = Column(String(100), nullable=False)
        parent_id = Column(Integer, ForeignKey('store_categories.id'), nullable=True)
        __table_args__ = (UniqueConstraint('parent_id', 'name', name='uq_store_category_parent_name'),)

    class Product(Base):
        __tablename__ = 'store_products'
        id = Column(Integer, primary_key=True)
        sku = Column(String(64), nullable=False, unique=True)
        name = Column(String(180), nullable=False)
        description = Column(Text, nullable=False, default='')
        category_id = Column(Integer, ForeignKey('store_categories.id'), nullable=False)
        price = Column(Numeric(10, 2), nullable=False)
        stock = Column(Integer, nullable=False, default=0)
        active = Column(Boolean, nullable=False, default=True)
        demo = Column(Boolean, nullable=False, default=False)

    class Storefront(Base):
        __tablename__ = 'store_fronts'
        id = Column(Integer, primary_key=True)
        shop_id = Column(Integer, ForeignKey('shops.id'), unique=True, nullable=False)
        slug = Column(String(80), unique=True, nullable=False)
        title = Column(String(160), nullable=False)
        theme = Column(String(20), nullable=False, default='modern')
        active = Column(Boolean, nullable=False, default=False)

    class StoreLogo(Base):
        __tablename__ = 'store_logos'
        storefront_id = Column(Integer, ForeignKey('store_fronts.id'), primary_key=True)
        image = Column(LargeBinary, nullable=False)

    class ProductImage(Base):
        __tablename__ = 'store_product_images'
        product_id = Column(Integer, ForeignKey('store_products.id'), primary_key=True)
        image = Column(LargeBinary, nullable=False)

    class Listing(Base):
        __tablename__ = 'store_listings'
        storefront_id = Column(Integer, ForeignKey('store_fronts.id'), primary_key=True)
        product_id = Column(Integer, ForeignKey('store_products.id'), primary_key=True)

    class ListingLimit(Base):
        __tablename__ = 'store_listing_limits'
        storefront_id = Column(Integer, ForeignKey('store_fronts.id'), primary_key=True)
        product_id = Column(Integer, ForeignKey('store_products.id'), primary_key=True)
        quantity = Column(Integer, nullable=False)

    class Inquiry(Base):
        __tablename__ = 'store_inquiries'
        id = Column(Integer, primary_key=True)
        storefront_id = Column(Integer, ForeignKey('store_fronts.id'), nullable=False)
        reference = Column(String(32), nullable=False, unique=True)
        customer_name = Column(String(120), nullable=False)
        customer_email = Column(String(254), nullable=False)
        message = Column(Text, nullable=False, default='')
        items_json = Column(Text, nullable=False)
        total = Column(Numeric(12, 2), nullable=False)
        status = Column(String(20), nullable=False, default='open')
        created_at = Column(String(30), nullable=False)

    class Order(Base):
        __tablename__ = 'store_orders'
        id = Column(Integer, primary_key=True)
        inquiry_id = Column(Integer, ForeignKey('store_inquiries.id'), nullable=False, unique=True)
        status = Column(String(20), nullable=False, default='open')
        created_at = Column(String(30), nullable=False)

    class OrderItem(Base):
        __tablename__ = 'store_order_items'
        order_id = Column(Integer, ForeignKey('store_orders.id'), primary_key=True)
        product_id = Column(Integer, ForeignKey('store_products.id'), primary_key=True)
        quantity = Column(Integer, nullable=False)

    class StoreCustomer(Base):
        __tablename__ = 'store_customers'
        id = Column(Integer, primary_key=True)
        email = Column(String(254), nullable=False, unique=True, index=True)
        password_hash = Column(String(200), nullable=False)
        name = Column(String(120), nullable=False)
        address = Column(String(500), nullable=False, default='')
        created_at = Column(String(30), nullable=False)

    class CheckoutOrder(Base):
        __tablename__ = 'store_checkout_orders'
        id = Column(Integer, primary_key=True)
        storefront_id = Column(Integer, ForeignKey('store_fronts.id'), nullable=False)
        customer_id = Column(Integer, ForeignKey('store_customers.id'), nullable=False)
        reference = Column(String(32), nullable=False, unique=True)
        status = Column(String(24), nullable=False, default='awaiting_payment')
        payment_method = Column(String(20), nullable=False)
        payment_status = Column(String(20), nullable=False, default='pending')
        payment_reference = Column(String(100), nullable=True)
        paypal_token = Column(String(64), nullable=True)
        items_json = Column(Text, nullable=False)
        total = Column(Numeric(12, 2), nullable=False)
        invoice_no = Column(String(100), nullable=True)
        printed = Column(Boolean, nullable=False, default=False)
        configuration_created = Column(Boolean, nullable=False, default=False)
        created_at = Column(String(30), nullable=False)

    class StoreCheckoutItem(Base):
        __tablename__ = 'store_checkout_items'
        order_id = Column(Integer, ForeignKey('store_checkout_orders.id'), primary_key=True)
        product_id = Column(Integer, ForeignKey('store_products.id'), primary_key=True)
        quantity = Column(Integer, nullable=False)

    class StorePaymentConfig(Base):
        __tablename__ = 'store_payment_config'
        id = Column(Integer, primary_key=True)
        bank_name = Column(String(120), nullable=False, default='')
        account_holder = Column(String(120), nullable=False, default='')
        iban = Column(String(34), nullable=False, default='')
        bic = Column(String(20), nullable=False, default='')
        paypal_enabled = Column(Boolean, nullable=False, default=False)
        paypal_mode = Column(String(10), nullable=False, default='sandbox')

    themes = {'modern': ('Modern', '#2563eb', '#eff6ff'), 'dark': ('Dark', '#a855f7', '#17152a'), 'nature': ('Natur', '#15803d', '#f0fdf4'), 'hardware': ('Hardware', '#d31335', '#f4f5f7'), 'software': ('Software', '#ef6900', '#f4f6f9')}
    esc = lambda value: html.escape(str(value if value is not None else ''), quote=True)

    def authorized(request, db):
        user = get_current_user(request, db)
        if not user or (user.role not in ADMIN_ROLES and 'shop' not in (user.allowed_views or '').split(',')):
            raise HTTPException(403, 'Keine Berechtigung für die Shop-Verwaltung.')
        return user

    def csrf(request):
        cookie = request.cookies.get('ret_user', '')
        return hmac.new(secret.encode(), ('store:' + cookie).encode(), hashlib.sha256).hexdigest()

    def verify(request, db, token):
        authorized(request, db)
        if not hmac.compare_digest(csrf(request), token):
            raise HTTPException(403, 'Ungültiges Formular. Bitte die Seite neu laden.')

    def redirect(message, section='shops'):
        from urllib.parse import quote
        return RedirectResponse('/?tab=shop&store_section=' + section + '&msg=' + quote(message), status_code=303)

    def required(value, label, maximum):
        value = value.strip()
        if not value or len(value) > maximum:
            raise HTTPException(400, f'{label} muss zwischen 1 und {maximum} Zeichen lang sein.')
        return value

    def money(value):
        try:
            amount = Decimal(value.strip().replace(',', '.'))
            if not amount.is_finite() or amount < 0 or amount > Decimal('99999999.99') or amount.as_tuple().exponent < -2:
                raise ValueError()
            return amount.quantize(Decimal('.01'))
        except (InvalidOperation, ValueError):
            raise HTTPException(400, 'Ungültiger Preis: Bitte einen positiven Betrag mit höchstens zwei Nachkommastellen eingeben.')

    def commit(db):
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, 'Ein Eintrag mit diesen eindeutigen Daten existiert bereits.')

    async def read_png(image):
        data = await image.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024 or not data.startswith(b'\x89PNG\r\n\x1a\n'):
            raise HTTPException(400, 'Bitte ein PNG-Bild mit höchstens 1 MB hochladen.')
        try:
            with Image.open(io.BytesIO(data)) as png:
                if png.format != 'PNG' or png.width > 4096 or png.height > 4096:
                    raise HTTPException(400, 'Das PNG darf höchstens 4096 × 4096 Pixel groß sein.')
                png.verify()
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
            raise HTTPException(400, 'Das PNG-Bild ist ungültig.') from error
        return data

    def customer_token(customer):
        issued = int(time.time())
        payload = f'{customer.id}.{issued}'
        signature = hmac.new(secret.encode(), f'{payload}.{customer.password_hash}'.encode(), hashlib.sha256).hexdigest()
        return f'{payload}.{signature}'

    def customer_from_request(request, db):
        parts = request.cookies.get('store_customer', '').split('.')
        if len(parts) != 3:
            return None
        try:
            customer_id, issued = int(parts[0]), int(parts[1])
        except ValueError:
            return None
        if issued > int(time.time()) or int(time.time()) - issued > 60 * 60 * 24 * 30:
            return None
        customer = db.get(StoreCustomer, customer_id)
        if not customer:
            return None
        expected = hmac.new(secret.encode(), f'{parts[0]}.{parts[1]}.{customer.password_hash}'.encode(), hashlib.sha256).hexdigest()
        return customer if hmac.compare_digest(parts[2], expected) else None

    def customer_csrf(request):
        return hmac.new(secret.encode(), ('store-customer-csrf:' + request.cookies.get('store_customer', '')).encode(), hashlib.sha256).hexdigest()

    def paypal_call(config, path, payload, bearer=None):
        client_id = os.environ.get('STORE_PAYPAL_CLIENT_ID', '')
        client_secret = os.environ.get('STORE_PAYPAL_CLIENT_SECRET', '')
        if not client_id or not client_secret:
            raise HTTPException(503, 'PayPal ist nicht konfiguriert. Bitte zuerst die PayPal-API-Zugangsdaten setzen.')
        host = 'https://api-m.paypal.com' if config.paypal_mode == 'live' else 'https://api-m.sandbox.paypal.com'
        if bearer is None:
            import base64
            auth = base64.b64encode(f'{client_id}:{client_secret}'.encode()).decode()
            request = urllib.request.Request(host + '/v1/oauth2/token', data=b'grant_type=client_credentials', headers={'Authorization': 'Basic ' + auth, 'Content-Type': 'application/x-www-form-urlencoded'}, method='POST')
            try:
                with urllib.request.urlopen(request, timeout=15) as response:
                    bearer = json.loads(response.read()).get('access_token')
            except (urllib.error.URLError, ValueError, TimeoutError) as error:
                raise HTTPException(502, 'PayPal-Anmeldung ist fehlgeschlagen.') from error
            if not bearer:
                raise HTTPException(502, 'PayPal hat kein Zugriffstoken geliefert.')
            if path == '/token':
                return bearer
        if path == '/token':
            return bearer
        request = urllib.request.Request(host + path, data=json.dumps(payload).encode(), headers={'Authorization': 'Bearer ' + bearer, 'Content-Type': 'application/json'}, method='POST')
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.loads(response.read())
        except (urllib.error.URLError, ValueError, TimeoutError) as error:
            raise HTTPException(502, 'PayPal konnte die Zahlung nicht verarbeiten.') from error

    def render_management(request, db):
        user = authorized(request, db)
        token = esc(csrf(request))
        hidden = f'<input type="hidden" name="csrf_token" value="{token}">'
        shops = db.query(Shop).order_by(Shop.name).all()
        categories = db.query(Category).order_by(Category.name).all()
        category_by_id = {c.id: c for c in categories}
        products = db.query(Product).order_by(Product.name).all()
        fronts = db.query(Storefront).order_by(Storefront.title).all()
        inquiries = db.query(Inquiry).order_by(Inquiry.id.desc()).all()
        orders = db.query(Order).order_by(Order.id.desc()).all()
        orders_by_inquiry = {order.inquiry_id: order for order in orders}
        checkout_orders = db.query(CheckoutOrder).order_by(CheckoutOrder.id.desc()).all()
        payment_config = db.get(StorePaymentConfig, 1)
        if payment_config is None:
            payment_config = StorePaymentConfig(id=1)
            db.add(payment_config)
            db.flush()
        def category_label(c):
            parent = category_by_id.get(c.parent_id)
            return (parent.name + ' / ' if parent else '') + c.name
        category_options = ''.join(f'<option value="{c.id}">{esc(category_label(c))}</option>' for c in categories)
        parent_options = ''.join(f'<option value="{c.id}">{esc(c.name)}</option>' for c in categories if c.parent_id is None)
        shop_options = ''.join(f'<option value="{s.id}">{esc(s.name)}</option>' for s in shops if s.id not in {f.shop_id for f in fronts})
        theme_options = ''.join(f'<option value="{key}">{esc(value[0])}</option>' for key, value in themes.items())
        front_cards = ''
        listings = {(x.storefront_id, x.product_id) for x in db.query(Listing).all()}
        limits = {(x.storefront_id, x.product_id): x.quantity for x in db.query(ListingLimit).all()}
        for front in fronts:
            opts = ''.join(f'<option value="{key}" {"selected" if front.theme == key else ""}>{esc(value[0])}</option>' for key, value in themes.items())
            checks = ''.join(f'<div style="margin:8px 0"><label><input type="checkbox" name="product_ids" value="{p.id}" {"checked" if (front.id,p.id) in listings else ""}> {esc(p.name)} ({esc(p.sku)}) · Gesamtbestand: {p.stock}</label> <label>Maximal in diesem Shop <input type="number" name="limit_{p.id}" min="0" max="1000000" value="{limits.get((front.id, p.id), "")}" placeholder="Gesamtbestand"></label></div>' for p in products)
            logo = db.get(StoreLogo, front.id)
            logo_form = ''
            if logo:
                logo_form = f'<img src="/store/manage/front/{front.id}/logo" alt="Aktuelles Logo" style="max-width:180px;max-height:70px">'
            if user.role in ADMIN_ROLES:
                logo_form += f'''<form method="post" action="/store/manage/front/{front.id}/logo" enctype="multipart/form-data">{hidden}<label>Shop-Logo (PNG, max. 1 MB) <input type="file" name="image" accept="image/png" required></label><button>Logo hochladen</button></form>'''
                if logo:
                    logo_form += f'<form method="post" action="/store/manage/front/{front.id}/logo/delete">{hidden}<button>Logo entfernen</button></form>'
            front_cards += f'''<div class="card"><form method="post" action="/store/manage/front/{front.id}">{hidden}
                <h3>{esc(front.title)}</h3><label>Shop-Titel <input name="title" value="{esc(front.title)}" maxlength="160" required></label>
                <label>Theme <select name="theme">{opts}</select></label>
                <label><input type="checkbox" name="active" value="1" {"checked" if front.active else ""}> Öffentlich aktivieren</label>
                <p>Adresse: <a target="_blank" rel="noopener" href="/shop/{esc(front.slug)}">/shop/{esc(front.slug)}</a> {'(aktiv)' if front.active else '(inaktiv)'}</p>
                <p>Artikel in diesem Shop: Das optionale Limit begrenzt die angezeigte und anfragbare Menge; es reserviert keinen Bestand. Leer bedeutet gemeinsamer Gesamtbestand.</p>{checks or '<p>Keine Artikel vorhanden.</p>'}<p><button>Shop speichern</button></p></form>{logo_form}</div>'''
        product_cards = ''
        product_image_ids = {row.product_id for row in db.query(ProductImage.product_id).all()}
        for p in products:
            opts = ''.join(f'<option value="{c.id}" {"selected" if c.id == p.category_id else ""}>{esc(category_label(c))}</option>' for c in categories)
            image_preview = f'<img src="/store/manage/product/{p.id}/image" alt="Produktbild" style="max-width:180px;max-height:120px;object-fit:contain">' if p.id in product_image_ids else ''
            image_delete = f'<form method="post" action="/store/manage/product/{p.id}/image/delete">{hidden}<button>Produktbild entfernen</button></form>' if p.id in product_image_ids else ''
            product_cards += f'''<details class="card"><summary><b>{esc(p.name)}</b> · {esc(p.sku)} · {p.stock} Stück · {esc(p.price)} € {'· Demo' if p.demo else ''}</summary>
                <form method="post" action="/store/manage/product/{p.id}">{hidden}
                <label>Artikelnummer <input name="sku" value="{esc(p.sku)}" maxlength="64" required></label>
                <label>Name <input name="name" value="{esc(p.name)}" maxlength="180" required></label>
                <label>Kategorie <select name="category_id">{opts}</select></label>
                <label>Beschreibung <textarea name="description" maxlength="4000">{esc(p.description)}</textarea></label>
                <label>Preis in EUR <input name="price" value="{esc(p.price)}" required></label>
                <input type="hidden" name="expected_stock" value="{p.stock}">
                <label>Gemeinsamer Bestand <input type="number" min="0" max="1000000" name="stock" value="{p.stock}" required></label>
                <label><input type="checkbox" name="active" value="1" {"checked" if p.active else ""}> Artikel aktiv</label>
                <button>Artikel speichern</button></form>{image_preview}
                <form method="post" action="/store/manage/product/{p.id}/image" enctype="multipart/form-data">{hidden}<label>Produktbild (PNG, max. 1 MB) <input type="file" name="image" accept="image/png" required></label><button>Produktbild hochladen</button></form>{image_delete}</details>'''
        inquiry_cards = ''
        for order in inquiries:
            items = json.loads(order.items_json)
            rows = ''.join(f'<li>{esc(i["name"])} ({esc(i["sku"])}) · {i["quantity"]} × {esc(i["price"])} €</li>' for i in items)
            front = next((f for f in fronts if f.id == order.storefront_id), None)
            accept_form = ''
            if order.status == 'open' and order.id not in orders_by_inquiry:
                accept_form = f'<form action="/store/manage/inquiry/{order.id}/accept" method="post">{hidden}<button onclick="return confirm(\'Auftrag übernehmen und Bestand abbuchen?\')">Als Auftrag übernehmen und Bestand abbuchen</button></form>'
            inquiry_cards += f'''<div class="card"><b>{esc(order.reference)}</b> · {esc(order.created_at)} · {esc(front.title if front else '')} · {esc(order.status)}
                <p>{esc(order.customer_name)} · {esc(order.customer_email)}</p><ul>{rows}</ul><p>Summe: {esc(order.total)} €</p><p>{esc(order.message)}</p>
                <form action="/store/manage/inquiry/{order.id}" method="post">{hidden}<select name="status"><option value="open" {"selected" if order.status == 'open' else ''}>Offen</option><option value="done" {"selected" if order.status == 'done' else ''}>Bearbeitet</option></select><button>Status speichern</button></form>{accept_form}</div>'''
        inquiry_by_id = {inquiry.id: inquiry for inquiry in inquiries}
        order_cards = ''
        for order in orders:
            inquiry = inquiry_by_id[order.inquiry_id]
            front = next((f for f in fronts if f.id == inquiry.storefront_id), None)
            rows = ''.join(f'<li>{esc(item["name"])} ({esc(item["sku"])}) · {item["quantity"]} × {esc(item["price"])} €</li>' for item in json.loads(inquiry.items_json))
            status_label = {'open': 'Offen', 'processing': 'In Bearbeitung', 'shipped': 'Versendet', 'cancelled': 'Storniert'}[order.status]
            actions = ''
            if order.status == 'open':
                actions = f'<button name="action" value="process">Bearbeitung beginnen</button> <button name="action" value="cancel" onclick="return confirm(\'Auftrag stornieren und Bestand zurückbuchen?\')">Stornieren und zurückbuchen</button>'
            elif order.status == 'processing':
                actions = '<button name="action" value="ship">Als versendet markieren</button>'
            order_cards += f'''<div class="card"><b>Auftrag {esc(inquiry.reference)}</b> · {esc(front.title if front else '')} · {esc(status_label)} · {esc(order.created_at)}
                <p>{esc(inquiry.customer_name)} · {esc(inquiry.customer_email)}</p><ul>{rows}</ul><p>Summe: {esc(inquiry.total)} €</p>
                <form method="post" action="/store/manage/order/{order.id}">{hidden}{actions}</form></div>'''
        cat_rows = ''.join(f'<li><form method="post" action="/store/manage/category/{c.id}">{hidden}<span>{esc(category_label(c))}</span> <input name="name" value="{esc(c.name)}" maxlength="100" required> <button name="action" value="rename">Umbenennen</button> <button name="action" value="delete" onclick="return confirm(\'Kategorie wirklich löschen?\')">Löschen</button></form></li>' for c in categories)
        checkout_cards = ''
        for checkout in checkout_orders:
            customer = db.get(StoreCustomer, checkout.customer_id)
            front = db.get(Storefront, checkout.storefront_id)
            products_data = json.loads(checkout.items_json)
            item_rows = ''.join(f'<li>{esc(row["name"])} ({esc(row["sku"])}) · {row["quantity"]} × {esc(row["price"])} €</li>' for row in products_data)
            status_names = {'awaiting_payment': 'Zahlung offen', 'paid': 'Bezahlt', 'processing': 'In Bearbeitung', 'shipped': 'Versendet', 'cancelled': 'Storniert'}
            action_buttons = ''
            if checkout.status == 'awaiting_payment' and checkout.payment_method == 'bank' and checkout.payment_status == 'pending':
                action_buttons += '<button name="action" value="paid">Zahlung eingegangen</button> '
            if checkout.status == 'paid':
                action_buttons += '<button name="action" value="process">Bearbeitung beginnen</button> '
            if checkout.status == 'processing':
                action_buttons += '<button name="action" value="ship">Als versendet markieren</button> '
            if checkout.status == 'awaiting_payment' and checkout.payment_status == 'pending':
                action_buttons += '<button name="action" value="cancel" onclick="return confirm(\'Bestellung stornieren und Bestand zurückbuchen?\')">Stornieren</button> '
            checkout_cards += f'''<div class="card"><h4>Bestellung {esc(checkout.reference)} · {esc(status_names.get(checkout.status, checkout.status))}</h4>
                <p>{esc(front.title if front else '')} · {esc(customer.name if customer else '')} · {esc(customer.email if customer else '')} · {esc(checkout.created_at)}</p>
                <p>Zahlung: {esc('PayPal' if checkout.payment_method == 'paypal' else 'Vorkasse / Überweisung')} ({esc(checkout.payment_status)}) · Summe {esc(checkout.total)} €</p><ul>{item_rows}</ul>
                <p>Rechnungsnummer: {esc(checkout.invoice_no or 'noch nicht erfasst')} · Druck: {'bereits gedruckt' if checkout.printed else 'noch offen'} · Konfiguration: {'übernommen' if checkout.configuration_created else 'offen'}</p>
                <form method="post" action="/store/manage/checkout/{checkout.id}">{hidden}<label>Rechnungsnummer <input name="invoice_no" value="{esc(checkout.invoice_no or '')}" maxlength="100"></label><label><input type="checkbox" name="create_configuration" value="1"> Rechnungspositionen automatisch in die Konfigurationserfassung übernehmen</label>{action_buttons}<button name="action" value="save">Rechnungsnummer speichern</button><button name="action" value="printed">Als gedruckt markieren</button><a href="/store/manage/checkout/{checkout.id}/print" target="_blank" rel="noopener">Druckansicht</a></form></div>'''
        paypal_ready = bool(os.environ.get('STORE_PAYPAL_CLIENT_ID') and os.environ.get('STORE_PAYPAL_CLIENT_SECRET'))
        paypal_checked = 'checked' if payment_config.paypal_enabled and paypal_ready else ''
        customers_html = ''
        if user.role in ADMIN_ROLES:
            customers = db.query(StoreCustomer).order_by(StoreCustomer.name, StoreCustomer.id).all()
            for customer in customers:
                customer_orders = [order for order in checkout_orders if order.customer_id == customer.id]
                customer_order_rows = ''
                for order in customer_orders:
                    front = next((f for f in fronts if f.id == order.storefront_id), None)
                    rows = ''.join(f'<li>{esc(item["name"])} ({esc(item["sku"])}) · {item["quantity"]} × {esc(item["price"])} €</li>' for item in json.loads(order.items_json))
                    customer_order_rows += f'<li>{esc(front.title if front else "")} · {esc(order.reference)} · {esc(order.created_at)} · {esc(order.status)} · {esc(order.total)} €<ul>{rows}</ul></li>'
                customers_html += f'<details class="card"><summary><b>{esc(customer.name)}</b> · {esc(customer.email)} · {len(customer_orders)} Bestellungen</summary><p>Adresse: {esc(customer.address) or "Nicht hinterlegt"}</p><p>Registriert: {esc(customer.created_at)}</p><ul>{customer_order_rows or "<li>Keine Bestellungen.</li>"}</ul></details>'
        content = f'''<div class="card" id="shops"><h3>Shop hinzufügen</h3><p>Vorhandene Firma auswählen oder eine neue Firma anlegen. Neue Firmen erhalten zunächst den Support-Kanal Technik01.</p>
        <form method="post" action="/store/manage/front">{hidden}<label>Firma <select name="shop_id"><option value="">Neue Firma anlegen</option>{shop_options}</select></label><label>Name der neuen Firma <input name="new_shop_name" maxlength="160"></label><label>Shop-Titel <input name="title" maxlength="160" required></label><label>Adresse (kleine Buchstaben, Zahlen, Bindestrich) <input name="slug" pattern="[a-z0-9-]+" maxlength="80" required></label><label>Theme <select name="theme">{theme_options}</select></label><button>Shop anlegen</button></form>
        <form method="post" action="/store/manage/example-fronts">{hidden}<button>Beispielshops für PC und Software einrichten</button></form><p>Die Beispielshops werden inaktiv und ohne Artikel angelegt. Bestehende Shops bleiben unverändert.</p></div>{front_cards}
        <div class="card" id="categories"><h3>Kategorien & Hersteller</h3><ul>{cat_rows}</ul><form action="/store/manage/category" method="post">{hidden}<label>Name <input name="name" maxlength="100" required></label><label>Übergeordnete Kategorie <select name="parent_id"><option value="">Hauptkategorie</option>{parent_options}</select></label><button>Kategorie hinzufügen</button></form></div>
        <div class="card" id="products"><h3>Artikel anlegen</h3><form action="/store/manage/product" method="post">{hidden}<label>Artikelnummer <input name="sku" maxlength="64" required></label><label>Name <input name="name" maxlength="180" required></label><label>Kategorie <select name="category_id" required>{category_options}</select></label><label>Beschreibung <textarea name="description" maxlength="4000"></textarea></label><label>Preis in EUR <input name="price" required></label><label>Gemeinsamer Bestand <input type="number" min="0" max="1000000" name="stock" value="0" required></label><button>Artikel anlegen</button></form>
        <form action="/store/manage/demo" method="post">{hidden}<button type="submit">Demo-Kategorien und Demo-Artikel hinzufügen</button></form><p>Demo-Artikel sind als solche gekennzeichnet und zunächst keinem Shop zugewiesen.</p></div>{product_cards}
        <div class="card" id="inquiries"><h3>Bestellanfragen</h3><p>Anfragen sind unverbindlich. Nach Abstimmung mit dem Kunden können sie manuell als Auftrag übernommen werden; dabei wird der Bestand abgebucht.</p></div>{inquiry_cards or '<div class="card">Keine Anfragen vorhanden.</div>'}
        <div class="card" id="orders"><h3>Aufträge</h3><p>Bestellanfragen lassen sich manuell als interner Auftrag übernehmen; Checkout-Bestellungen sind unten separat mit Zahlung, Status, Druck und Rechnungsnummer sichtbar.</p></div>{order_cards or '<div class="card">Keine Anfragen übernommen.</div>'}
        <div class="card" id="payments"><h3>Zahlungsarten</h3><form method="post" action="/store/manage/payment-config">{hidden}<label>Bank <input name="bank_name" maxlength="120" value="{esc(payment_config.bank_name)}"></label><label>Kontoinhaber <input name="account_holder" maxlength="120" value="{esc(payment_config.account_holder)}"></label><label>IBAN <input name="iban" maxlength="34" value="{esc(payment_config.iban)}"></label><label>BIC <input name="bic" maxlength="20" value="{esc(payment_config.bic)}"></label><label>PayPal-Modus <select name="paypal_mode"><option value="sandbox" {'selected' if payment_config.paypal_mode == 'sandbox' else ''}>Sandbox</option><option value="live" {'selected' if payment_config.paypal_mode == 'live' else ''}>Live</option></select></label><p>PayPal API-Zugangsdaten werden ausschließlich über STORE_PAYPAL_CLIENT_ID und STORE_PAYPAL_CLIENT_SECRET bereitgestellt ({'vorhanden' if paypal_ready else 'fehlen'}). {'PayPal ist aktivierbar.' if paypal_ready else 'PayPal bleibt deaktiviert, bis beide Variablen gesetzt sind.'}</p><label><input type="checkbox" name="paypal_enabled" value="1" {paypal_checked} {'disabled' if not paypal_ready else ''}> PayPal-Checkout aktivieren</label><button>Zahlungseinstellungen speichern</button></form><p>Vorkasse / Überweisung ist die Standardzahlart.</p></div>
        <div class="card" id="checkout-orders"><h3>Checkout-Bestellungen</h3><p>Der Bestand wird bei Bestelleingang reserviert und bei Stornierung vor Bearbeitungsbeginn zurückgebucht.</p></div>{checkout_cards or '<div class="card">Noch keine Checkout-Bestellungen.</div>'}'''
        sections = {'shops': ('Shops', 'shops', 'categories'), 'categories': ('Kategorien', 'categories', 'products'), 'products': ('Artikel & Bestand', 'products', 'inquiries'), 'inquiries': ('Bestellanfragen', 'inquiries', 'orders'), 'orders': ('Aufträge', 'orders', 'payments'), 'payments': ('Zahlungsarten', 'payments', 'checkout-orders'), 'checkout-orders': ('Bestellungen', 'checkout-orders', None)}
        section = request.query_params.get('store_section', 'shops')
        if section == 'customers':
            if user.role not in ADMIN_ROLES:
                raise HTTPException(403, 'Die Kundendaten sind nur für Administratoren sichtbar.')
            selected_content = f'''<div class="card"><h3>Kunden</h3><p>Registrierte Kunden und ihre Bestellungen.</p><form method="post" action="/store/manage/test-customer">{hidden}<button>Testkundenkonto anlegen</button></form><p>Ein einmalig angezeigtes Passwort wird zufällig erzeugt. Nur für Tests verwenden.</p></div>''' + (customers_html or '<div class="card">Keine Kunden vorhanden.</div>')
        else:
            if section not in sections:
                section = 'shops'
            _, start, end = sections[section]
            start_marker = f'<div class="card" id="{start}">'
            start_pos = content.index(start_marker)
            end_pos = content.index(f'<div class="card" id="{end}">', start_pos) if end else len(content)
            selected_content = content[start_pos:end_pos]
        groups = [('Shops', [('shops', 'Shopseiten'), ('payments', 'Zahlungsarten')]), ('Sortiment', [('categories', 'Kategorien'), ('products', 'Artikel & Bestand')]), ('Vorgänge', [('inquiries', 'Bestellanfragen'), ('orders', 'Aufträge'), ('checkout-orders', 'Bestellungen')])]
        if user.role in ADMIN_ROLES:
            groups.append(('Kunden', [('customers', 'Kundenübersicht')]))
        active_group = next(group for group in groups if any(key == section for key, _ in group[1]))
        def nav_link(key, label, active):
            style = '#2563eb;color:white' if active else '#eff6ff;color:#1e40af'
            return f'<a href="/?tab=shop&amp;store_section={key}" style="display:inline-block;padding:8px 12px;border-radius:8px;background:{style};text-decoration:none">{esc(label)}</a>'
        nav = ' '.join(nav_link(entries[0][0], label, label == active_group[0]) for label, entries in groups)
        subnav = ' '.join(nav_link(key, label, key == section) for key, label in active_group[1])
        return f'<div class="card" style="text-align:center"><h2>🛒 Shop-Verwaltung & Warenwirtschaft</h2><nav aria-label="Shop-Hauptmenü" style="display:flex;justify-content:center;flex-wrap:wrap;gap:6px">{nav}</nav><nav aria-label="Shop-Untermenü" style="display:flex;justify-content:center;flex-wrap:wrap;gap:6px;margin-top:12px">{subnav}</nav></div>{selected_content}'

    @app.post('/store/manage/test-customer', response_class=HTMLResponse)
    def create_test_customer(request: Request, csrf_token: str = Form(...), db=Depends(get_db)):
        verify(request, db, csrf_token)
        if authorized(request, db).role not in ADMIN_ROLES:
            raise HTTPException(403, 'Nur Administratoren können Testkunden anlegen.')
        email = f'testkunde-{secrets.token_hex(8)}@example.test'
        password = secrets.token_urlsafe(18)
        db.add(StoreCustomer(email=email, password_hash=hash_pw(password), name='Testkunde', address='Teststraße 1, 12345 Teststadt', created_at=datetime.now().strftime('%d.%m.%Y %H:%M')))
        commit(db)
        return HTMLResponse(f'<!doctype html><html lang="de"><meta charset="utf-8"><title>Testkundenkonto</title><h1>Testkundenkonto angelegt</h1><p>Diese Zugangsdaten werden nur jetzt angezeigt. Bitte sicher aufbewahren und nur in einer Testumgebung verwenden.</p><p>E-Mail: <strong>{esc(email)}</strong><br>Passwort: <strong>{esc(password)}</strong></p><p><a href="/?tab=shop&amp;store_section=customers">Zur Kundenübersicht</a></p></html>', headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})

    @app.post('/store/manage/front/{front_id}/logo')
    async def upload_store_logo(front_id: int, request: Request, image: UploadFile = File(...), csrf_token: str = Form(...), db=Depends(get_db)):
        verify(request, db, csrf_token)
        if authorized(request, db).role not in ADMIN_ROLES:
            raise HTTPException(403, 'Nur Administratoren können Shop-Logos ändern.')
        if not db.get(Storefront, front_id):
            raise HTTPException(404, 'Shop nicht gefunden.')
        data = await read_png(image)
        logo = db.get(StoreLogo, front_id)
        if logo is None:
            logo = StoreLogo(storefront_id=front_id, image=data)
            db.add(logo)
        else:
            logo.image = data
        commit(db)
        return redirect('Shop-Logo gespeichert')

    @app.post('/store/manage/front/{front_id}/logo/delete')
    def delete_store_logo(front_id: int, request: Request, csrf_token: str = Form(...), db=Depends(get_db)):
        verify(request, db, csrf_token)
        if authorized(request, db).role not in ADMIN_ROLES:
            raise HTTPException(403, 'Nur Administratoren können Shop-Logos ändern.')
        logo = db.get(StoreLogo, front_id)
        if not logo:
            raise HTTPException(404, 'Shop-Logo nicht gefunden.')
        db.delete(logo)
        commit(db)
        return redirect('Shop-Logo entfernt')

    @app.get('/store/manage/front/{front_id}/logo')
    def preview_store_logo(front_id: int, request: Request, db=Depends(get_db)):
        authorized(request, db)
        logo = db.get(StoreLogo, front_id)
        if not logo:
            raise HTTPException(404, 'Shop-Logo nicht gefunden.')
        return Response(logo.image, media_type='image/png', headers={'X-Content-Type-Options': 'nosniff'})

    @app.post('/store/manage/payment-config')
    def save_payment_config(request: Request, bank_name: str = Form(''), account_holder: str = Form(''), iban: str = Form(''), bic: str = Form(''), paypal_mode: str = Form(...), paypal_enabled: str = Form(''), csrf_token: str = Form(...), db=Depends(get_db)):
        verify(request, db, csrf_token)
        if paypal_mode not in ('sandbox', 'live'):
            raise HTTPException(400, 'Ungültiger PayPal-Modus.')
        if any(len(value.strip()) > limit for value, limit in ((bank_name, 120), (account_holder, 120), (iban, 34), (bic, 20))):
            raise HTTPException(400, 'Bankdaten sind zu lang.')
        if paypal_enabled == '1' and not (os.environ.get('STORE_PAYPAL_CLIENT_ID') and os.environ.get('STORE_PAYPAL_CLIENT_SECRET')):
            raise HTTPException(400, 'PayPal kann erst aktiviert werden, wenn STORE_PAYPAL_CLIENT_ID und STORE_PAYPAL_CLIENT_SECRET gesetzt sind.')
        config = db.get(StorePaymentConfig, 1)
        if config is None:
            config = StorePaymentConfig(id=1)
            db.add(config)
        config.bank_name = bank_name.strip()
        config.account_holder = account_holder.strip()
        config.iban = iban.strip().replace(' ', '').upper()
        config.bic = bic.strip().replace(' ', '').upper()
        config.paypal_mode = paypal_mode
        config.paypal_enabled = paypal_enabled == '1'
        commit(db)
        return redirect('Zahlungseinstellungen gespeichert', 'payments')

    @app.post('/store/manage/checkout/{order_id}')
    async def manage_checkout(order_id: int, request: Request, db=Depends(get_db)):
        form = await request.form()
        verify(request, db, str(form.get('csrf_token', '')))
        order = db.get(CheckoutOrder, order_id)
        if not order:
            raise HTTPException(404, 'Checkout-Bestellung nicht gefunden.')
        action = str(form.get('action', ''))
        transitions = {'paid': ('awaiting_payment', 'paid'), 'process': ('paid', 'processing'), 'ship': ('processing', 'shipped')}
        if action in transitions:
            old_status, new_status = transitions[action]
            if action == 'paid' and order.payment_method != 'bank':
                raise HTTPException(409, 'PayPal-Zahlungen werden ausschließlich durch die PayPal-Rückmeldung bestätigt.')
            changed = db.query(CheckoutOrder).filter_by(id=order_id, status=old_status).update({CheckoutOrder.status: new_status, CheckoutOrder.payment_status: 'paid' if action == 'paid' else order.payment_status}, synchronize_session=False)
            if changed != 1:
                raise HTTPException(409, 'Diese Statusänderung ist für die Bestellung nicht möglich.')
        elif action == 'cancel':
            if order.status != 'awaiting_payment' or order.payment_status == 'paid':
                raise HTTPException(409, 'Nur unbezahlte Bestellungen vor Bearbeitungsbeginn können hier storniert werden.')
            for item in db.query(StoreCheckoutItem).filter_by(order_id=order_id).order_by(StoreCheckoutItem.product_id).all():
                changed = db.query(Product).filter_by(id=item.product_id).update({Product.stock: Product.stock + item.quantity}, synchronize_session=False)
                if changed != 1:
                    raise HTTPException(409, 'Ein Artikel zur Bestandsrückbuchung fehlt; bitte manuell prüfen.')
            order.status = 'cancelled'
            order.payment_status = 'cancelled'
        elif action == 'printed':
            order.printed = True
        elif action == 'save':
            invoice_no = str(form.get('invoice_no', '')).strip().upper()
            if len(invoice_no) > 100:
                raise HTTPException(400, 'Rechnungsnummer ist zu lang.')
            create_configuration = form.get('create_configuration') == '1'
            if create_configuration and not invoice_no:
                raise HTTPException(400, 'Für die automatische Konfigurationsübernahme zuerst eine Rechnungsnummer eintragen.')
            order.invoice_no = invoice_no or None
            if create_configuration:
                if order.configuration_created:
                    raise HTTPException(409, 'Die Konfigurationspositionen wurden bereits übernommen.')
                if InvoiceBuild is not None:
                    front = db.get(Storefront, order.storefront_id)
                    shop = db.get(Shop, front.shop_id) if front else None
                    for item in json.loads(order.items_json):
                        label = str(item.get('category', '')).casefold()
                        device = 'Laptop' if 'laptop' in label else ('Monitor' if 'monitor' in label else ('SSD' if re.search(r'\bssd\b', label) else ('HDD' if re.search(r'\bhdd\b', label) else 'PC')))
                        db.add(InvoiceBuild(invoice_no=invoice_no, shop=shop.name if shop else '', device_type=device, quantity=item['quantity'], ram_installed='-', ssd_installed='-', setup_type='Mit Konfiguration', notes=f"Shop-Bestellung {order.reference}; {item['sku']} – technische Konfiguration bitte vervollständigen.", created_by=authorized(request, db).username))
                order.configuration_created = True
        else:
            raise HTTPException(400, 'Ungültige Aktion.')
        commit(db)
        return redirect('Checkout-Bestellung aktualisiert', 'checkout-orders')

    @app.get('/store/manage/checkout/{order_id}/print', response_class=HTMLResponse)
    def print_checkout(order_id: int, request: Request, db=Depends(get_db)):
        authorized(request, db)
        order = db.get(CheckoutOrder, order_id)
        if not order:
            raise HTTPException(404, 'Checkout-Bestellung nicht gefunden.')
        customer = db.get(StoreCustomer, order.customer_id)
        items = json.loads(order.items_json)
        rows = ''.join(f'<tr><td>{esc(row["sku"])}</td><td>{esc(row["name"])}</td><td>{row["quantity"]}</td><td>{esc(row["price"])} €</td></tr>' for row in items)
        return HTMLResponse(f'<!doctype html><html lang="de"><meta charset="utf-8"><title>Bestellung {esc(order.reference)}</title><style>body{{font:16px Arial;max-width:850px;margin:40px auto}}table{{width:100%;border-collapse:collapse}}td,th{{border-bottom:1px solid #bbb;padding:8px;text-align:left}}@media print{{button{{display:none}}}}</style><h1>Shop-Bestellung</h1><p>Bestellnummer: {esc(order.reference)} · {esc(order.created_at)}</p><p>{esc(customer.name if customer else "")}<br>{esc(customer.email if customer else "")}<br>{esc(customer.address if customer else "")}</p><p>Rechnungsnummer: {esc(order.invoice_no or "-")}</p><table><thead><tr><th>Art.-Nr.</th><th>Artikel</th><th>Menge</th><th>Einzelpreis</th></tr></thead><tbody>{rows}</tbody></table><h2>Gesamt: {esc(order.total)} €</h2><button onclick="window.print()">Drucken</button></html>')

    @app.post('/store/manage/category')
    def add_category(request: Request, name: str = Form(...), parent_id: str = Form(''), csrf_token: str = Form(...), db=Depends(get_db)):
        verify(request, db, csrf_token)
        name = required(name, 'Name', 100)
        if parent_id:
            if not parent_id.isdigit():
                raise HTTPException(400, 'Ungültige Kategorie.')
            parent = db.get(Category, int(parent_id))
            if not parent or parent.parent_id is not None:
                raise HTTPException(400, 'Die übergeordnete Kategorie muss eine Hauptkategorie sein.')
        parent_value = int(parent_id) if parent_id else None
        if db.query(Category).filter(Category.parent_id == parent_value, Category.name == name).first():
            raise HTTPException(409, 'Kategorie existiert bereits.')
        db.add(Category(name=name, parent_id=parent_value))
        commit(db)
        return redirect('Kategorie angelegt', 'categories')

    @app.post('/store/manage/category/{category_id}')
    def edit_category(category_id: int, request: Request, name: str = Form(...), action: str = Form(...), csrf_token: str = Form(...), db=Depends(get_db)):
        verify(request, db, csrf_token)
        category = db.get(Category, category_id)
        if not category:
            raise HTTPException(404, 'Kategorie nicht gefunden.')
        if action == 'delete':
            if db.query(Category).filter_by(parent_id=category_id).first() or db.query(Product).filter_by(category_id=category_id).first():
                raise HTTPException(409, 'Kategorie wird noch von Unterkategorien oder Artikeln verwendet.')
            db.delete(category)
        elif action == 'rename':
            name = required(name, 'Name', 100)
            if db.query(Category).filter(Category.parent_id == category.parent_id, Category.name == name, Category.id != category_id).first():
                raise HTTPException(409, 'Kategorie existiert bereits.')
            category.name = name
        else:
            raise HTTPException(400, 'Ungültige Aktion.')
        commit(db)
        return redirect('Kategorie aktualisiert', 'categories')

    @app.post('/store/manage/front')
    def add_front(request: Request, title: str = Form(...), slug: str = Form(...), theme: str = Form(...), csrf_token: str = Form(...), shop_id: str = Form(''), new_shop_name: str = Form(''), db=Depends(get_db)):
        verify(request, db, csrf_token)
        if theme not in themes or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', slug) or len(slug) > 80:
            raise HTTPException(400, 'Ungültiges Theme oder ungültiger Adressname.')
        title = required(title, 'Shop-Titel', 160)
        if shop_id:
            if not shop_id.isdigit() or not db.get(Shop, int(shop_id)) or new_shop_name.strip():
                raise HTTPException(400, 'Bitte entweder eine vorhandene Firma auswählen oder eine neue anlegen.')
            shop = db.get(Shop, int(shop_id))
        else:
            new_shop_name = required(new_shop_name, 'Firmenname', 160)
            if db.query(Shop).filter(func.lower(Shop.name) == new_shop_name.lower()).first():
                raise HTTPException(409, 'Diese Firma existiert bereits; bitte auswählen.')
            shop = Shop(name=new_shop_name, support_channel='Technik01')
            db.add(shop)
            db.flush()
        db.add(Storefront(shop_id=shop.id, title=title, slug=slug, theme=theme, active=False))
        commit(db)
        return redirect('Shop angelegt; bitte Artikel auswählen und aktivieren')

    @app.post('/store/manage/example-fronts')
    def add_example_fronts(request: Request, csrf_token: str = Form(...), db=Depends(get_db)):
        verify(request, db, csrf_token)
        examples = (
            ('GPC GmbH (PC Billiger)', 'Support GPC (PC Billiger)', 'PC Billiger', 'SAL Suite', 'hardware'),
            ('FBS Allgäu GmbH (Software Billiger)', 'Support FBS (Softwarebilliger)', 'Software Billiger', 'software-billiger', 'software'),
        )
        for company, channel, title, slug, theme in examples:
            shop = db.query(Shop).filter(func.lower(Shop.name) == company.lower()).first()
            if shop and db.query(Storefront).filter_by(shop_id=shop.id).first():
                continue
            if db.query(Storefront).filter_by(slug=slug).first():
                raise HTTPException(409, f'Die Beispieladresse {slug} wird bereits verwendet. Bitte den Shop manuell anlegen.')
            if not shop:
                shop = Shop(name=company, support_channel=channel)
                db.add(shop)
                db.flush()
            db.add(Storefront(shop_id=shop.id, title=title, slug=slug, theme=theme, active=False))
        commit(db)
        return redirect('Beispielshops eingerichtet; bitte Artikel auswählen und bei Bedarf aktivieren')

    @app.post('/store/manage/front/{front_id}')
    async def edit_front(front_id: int, request: Request, db=Depends(get_db)):
        form = await request.form()
        verify(request, db, str(form.get('csrf_token', '')))
        front = db.get(Storefront, front_id)
        if not front:
            raise HTTPException(404, 'Shop nicht gefunden.')
        theme = str(form.get('theme', ''))
        if theme not in themes:
            raise HTTPException(400, 'Ungültiges Theme.')
        raw_ids = form.getlist('product_ids')
        if any(not str(i).isdigit() for i in raw_ids):
            raise HTTPException(400, 'Ungültige Artikel.')
        ids = {int(i) for i in raw_ids}
        if ids and db.query(Product).filter(Product.id.in_(ids)).count() != len(ids):
            raise HTTPException(400, 'Artikel nicht gefunden.')
        requested_limits = {}
        for pid in ids:
            key = f'limit_{pid}'
            if key in form:
                value = str(form.get(key, '')).strip()
                if value and (not value.isascii() or not value.isdigit() or len(value) > 7 or int(value) > 1000000):
                    raise HTTPException(400, 'Ungültiges Mengenlimit.')
                requested_limits[pid] = int(value) if value else None
        front.title = required(str(form.get('title', '')), 'Shop-Titel', 160)
        front.theme = theme
        front.active = form.get('active') == '1'
        existing = {x.product_id: x for x in db.query(Listing).filter_by(storefront_id=front_id).all()}
        limits = {x.product_id: x for x in db.query(ListingLimit).filter_by(storefront_id=front_id).all()}
        for pid in ids - existing.keys():
            db.add(Listing(storefront_id=front_id, product_id=pid))
        for pid in existing.keys() - ids:
            db.delete(existing[pid])
            if pid in limits:
                db.delete(limits[pid])
        for pid, quantity in requested_limits.items():
            if quantity is None:
                if pid in limits:
                    db.delete(limits[pid])
            elif pid in limits:
                limits[pid].quantity = quantity
            else:
                db.add(ListingLimit(storefront_id=front_id, product_id=pid, quantity=quantity))
        commit(db)
        return redirect('Shop gespeichert')

    async def save_product(request, db, product_id=None):
        form = await request.form()
        verify(request, db, str(form.get('csrf_token', '')))
        product = db.get(Product, product_id) if product_id else Product()
        if product is None:
            raise HTTPException(404, 'Artikel nicht gefunden.')
        raw_category = str(form.get('category_id', ''))
        raw_stock = str(form.get('stock', ''))
        if not raw_category.isdigit() or not db.get(Category, int(raw_category)):
            raise HTTPException(400, 'Bitte eine gültige Kategorie auswählen.')
        if not raw_stock.isdigit() or int(raw_stock) > 1000000:
            raise HTTPException(400, 'Ungültiger Bestand.')
        description = str(form.get('description', '')).strip()
        if len(description) > 4000:
            raise HTTPException(400, 'Beschreibung ist zu lang.')
        product.sku = required(str(form.get('sku', '')), 'Artikelnummer', 64)
        product.name = required(str(form.get('name', '')), 'Artikelname', 180)
        product.description = description
        product.category_id = int(raw_category)
        product.price = money(str(form.get('price', '')))
        product.active = form.get('active') == '1' if product_id else True
        if product_id:
            expected = str(form.get('expected_stock', product.stock))
            if not expected.isascii() or not expected.isdigit() or len(expected) > 10:
                raise HTTPException(400, 'Ungültiger Ausgangsbestand.')
            changed = db.query(Product).filter(Product.id == product_id, Product.stock == int(expected)).update({Product.stock: int(raw_stock)}, synchronize_session=False)
            if changed != 1:
                raise HTTPException(409, 'Der Bestand wurde zwischenzeitlich geändert. Bitte die Seite neu laden.')
        else:
            product.stock = int(raw_stock)
            product.demo = False
            db.add(product)
        commit(db)
        return redirect('Artikel gespeichert', 'products')

    @app.post('/store/manage/product')
    async def add_product(request: Request, db=Depends(get_db)):
        return await save_product(request, db)

    @app.post('/store/manage/product/{product_id}')
    async def edit_product(product_id: int, request: Request, db=Depends(get_db)):
        return await save_product(request, db, product_id)

    @app.post('/store/manage/product/{product_id}/image')
    async def upload_product_image(product_id: int, request: Request, image: UploadFile = File(...), csrf_token: str = Form(...), db=Depends(get_db)):
        verify(request, db, csrf_token)
        if not db.get(Product, product_id):
            raise HTTPException(404, 'Artikel nicht gefunden.')
        data = await read_png(image)
        product_image = db.get(ProductImage, product_id)
        if product_image is None:
            db.add(ProductImage(product_id=product_id, image=data))
        else:
            product_image.image = data
        commit(db)
        return redirect('Produktbild gespeichert', 'products')

    @app.post('/store/manage/product/{product_id}/image/delete')
    def delete_product_image(product_id: int, request: Request, csrf_token: str = Form(...), db=Depends(get_db)):
        verify(request, db, csrf_token)
        product_image = db.get(ProductImage, product_id)
        if not product_image:
            raise HTTPException(404, 'Produktbild nicht gefunden.')
        db.delete(product_image)
        commit(db)
        return redirect('Produktbild entfernt', 'products')

    @app.get('/store/manage/product/{product_id}/image')
    def preview_product_image(product_id: int, request: Request, db=Depends(get_db)):
        authorized(request, db)
        product_image = db.get(ProductImage, product_id)
        if not product_image:
            raise HTTPException(404, 'Produktbild nicht gefunden.')
        return Response(product_image.image, media_type='image/png', headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'})

    @app.post('/store/manage/demo')
    def add_demo(request: Request, csrf_token: str = Form(...), db=Depends(get_db)):
        verify(request, db, csrf_token)
        for category_name in ('PC', 'Laptop'):
            category = db.query(Category).filter_by(name=category_name, parent_id=None).first()
            if not category:
                category = Category(name=category_name)
                db.add(category)
                db.flush()
            for manufacturer in ('Dell', 'Fujitsu', 'HP', 'Lenovo'):
                sub = db.query(Category).filter_by(name=manufacturer, parent_id=category.id).first()
                if not sub:
                    sub = Category(name=manufacturer, parent_id=category.id)
                    db.add(sub)
                    db.flush()
                sku = f'DEMO-{category_name.upper()}-{manufacturer.upper()}'
                if not db.query(Product).filter_by(sku=sku).first():
                    db.add(Product(sku=sku, name=f'Demo {manufacturer} {category_name}', description='Fiktiver Demoartikel – kein reales Angebot.', category_id=sub.id, price=Decimal('299.00'), stock=3, active=True, demo=True))
        commit(db)
        return redirect('Demo-Daten ergänzt', 'products')

    @app.post('/store/manage/inquiry/{inquiry_id}')
    def change_inquiry(inquiry_id: int, request: Request, status: str = Form(...), csrf_token: str = Form(...), db=Depends(get_db)):
        verify(request, db, csrf_token)
        inquiry = db.get(Inquiry, inquiry_id)
        if not inquiry:
            raise HTTPException(404, 'Anfrage nicht gefunden.')
        if status not in ('open', 'done'):
            raise HTTPException(400, 'Ungültiger Status.')
        inquiry.status = status
        commit(db)
        return redirect('Anfrage aktualisiert', 'inquiries')

    @app.post('/store/manage/inquiry/{inquiry_id}/accept')
    def accept_inquiry(inquiry_id: int, request: Request, csrf_token: str = Form(...), db=Depends(get_db)):
        from datetime import datetime
        verify(request, db, csrf_token)
        inquiry = db.get(Inquiry, inquiry_id)
        if not inquiry:
            raise HTTPException(404, 'Anfrage nicht gefunden.')
        if db.query(Order.id).filter_by(inquiry_id=inquiry_id).first():
            raise HTTPException(409, 'Für diese Anfrage existiert bereits ein Auftrag.')
        changed = db.query(Inquiry).filter_by(id=inquiry_id, status='open').update({Inquiry.status: 'done'}, synchronize_session=False)
        if changed != 1:
            raise HTTPException(409, 'Nur offene Anfragen können übernommen werden.')
        items = json.loads(inquiry.items_json)
        skus = [item['sku'] for item in items]
        products = db.query(Product).join(Listing, Listing.product_id == Product.id).filter(Listing.storefront_id == inquiry.storefront_id, Product.sku.in_(skus), Product.active.is_(True)).all()
        by_sku = {product.sku: product for product in products}
        limits = {limit.product_id: limit.quantity for limit in db.query(ListingLimit).filter_by(storefront_id=inquiry.storefront_id).all()}
        if len(by_sku) != len(skus):
            raise HTTPException(409, 'Artikelnummern oder Shop-Zuordnungen haben sich geändert. Bitte die Anfrage manuell prüfen.')
        if any(limits.get(by_sku[item['sku']].id) is not None and item['quantity'] > limits[by_sku[item['sku']].id] for item in items):
            raise HTTPException(409, 'Das Mengenlimit des Shops reicht für die Übernahme nicht mehr aus.')
        order = Order(inquiry_id=inquiry_id, status='open', created_at=datetime.now().strftime('%d.%m.%Y %H:%M'))
        db.add(order)
        db.flush()
        for item in sorted(items, key=lambda row: by_sku[row['sku']].id):
            product = by_sku[item['sku']]
            quantity = item['quantity']
            listed = db.query(Listing).filter(Listing.storefront_id == inquiry.storefront_id, Listing.product_id == Product.id).exists()
            changed = db.query(Product).filter(Product.id == product.id, Product.sku == item['sku'], Product.active.is_(True), Product.stock >= quantity, listed).update({Product.stock: Product.stock - quantity}, synchronize_session=False)
            if changed != 1:
                raise HTTPException(409, 'Der Bestand oder die Shop-Zuordnung hat sich geändert.')
            db.add(OrderItem(order_id=order.id, product_id=product.id, quantity=quantity))
        commit(db)
        return redirect('Auftrag übernommen und Bestand abgebucht', 'orders')

    @app.post('/store/manage/order/{order_id}')
    def change_order(order_id: int, request: Request, action: str = Form(...), csrf_token: str = Form(...), db=Depends(get_db)):
        verify(request, db, csrf_token)
        transitions = {'cancel': ('open', 'cancelled'), 'process': ('open', 'processing'), 'ship': ('processing', 'shipped')}
        if action not in transitions:
            raise HTTPException(400, 'Ungültige Aktion.')
        if not db.get(Order, order_id):
            raise HTTPException(404, 'Auftrag nicht gefunden.')
        old_status, new_status = transitions[action]
        changed = db.query(Order).filter_by(id=order_id, status=old_status).update({Order.status: new_status}, synchronize_session=False)
        if changed != 1:
            raise HTTPException(409, 'Diese Aktion ist für den aktuellen Auftragsstatus nicht möglich.')
        if action == 'cancel':
            items = db.query(OrderItem).filter_by(order_id=order_id).order_by(OrderItem.product_id).all()
            for item in items:
                changed = db.query(Product).filter_by(id=item.product_id).update({Product.stock: Product.stock + item.quantity}, synchronize_session=False)
                if changed != 1:
                    raise HTTPException(409, 'Ein Artikel für die Rückbuchung fehlt. Bitte den Auftrag manuell prüfen.')
        commit(db)
        return redirect('Auftragsstatus aktualisiert', 'orders')

    def get_public_front(db, slug):
        front = db.query(Storefront).filter_by(slug=slug, active=True).first()
        if not front:
            raise HTTPException(404, 'Shop nicht gefunden oder nicht aktiv.')
        return front

    @app.get('/shop/{slug}/logo')
    def public_store_logo(slug: str, db=Depends(get_db)):
        front = get_public_front(db, slug)
        logo = db.get(StoreLogo, front.id)
        if not logo:
            raise HTTPException(404, 'Shop-Logo nicht gefunden.')
        return Response(logo.image, media_type='image/png', headers={'X-Content-Type-Options': 'nosniff'})

    @app.get('/shop/{slug}/product/{product_id}/image')
    def public_product_image(slug: str, product_id: int, db=Depends(get_db)):
        front = get_public_front(db, slug)
        product = db.query(Product).join(Listing, Listing.product_id == Product.id).filter(
            Listing.storefront_id == front.id, Product.id == product_id, Product.active.is_(True)
        ).first()
        product_image = db.get(ProductImage, product_id) if product else None
        if not product_image:
            raise HTTPException(404, 'Produktbild nicht gefunden.')
        return Response(product_image.image, media_type='image/png', headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'})

    @app.get('/shop/{slug}/konto', response_class=HTMLResponse)
    def store_account(slug: str, request: Request, db=Depends(get_db)):
        front = get_public_front(db, slug)
        customer = customer_from_request(request, db)
        token = esc(customer_csrf(request))
        payment_message = ''
        if customer:
            orders = db.query(CheckoutOrder).filter_by(customer_id=customer.id, storefront_id=front.id).order_by(CheckoutOrder.id.desc()).all()
            payment_config = db.get(StorePaymentConfig, 1)
            customer_status = {'awaiting_payment': 'Zahlung offen', 'paid': 'Bezahlt', 'processing': 'In Bearbeitung', 'shipped': 'Versendet', 'cancelled': 'Storniert'}
            order_rows = ''
            for row in orders:
                positions = ''.join(f'<li>{esc(item["name"])} ({esc(item["sku"])}) · {item["quantity"]} × {esc(item["price"])} €</li>' for item in json.loads(row.items_json))
                method = 'PayPal' if row.payment_method == 'paypal' else 'Vorkasse / Überweisung'
                transfer = ''
                if row.payment_method == 'bank' and row.payment_status == 'pending' and payment_config and payment_config.iban:
                    transfer = f'<p>Aktuelle Bankverbindung: {esc(payment_config.account_holder)} · {esc(payment_config.bank_name)} · IBAN {esc(payment_config.iban)} · BIC {esc(payment_config.bic)} · Verwendungszweck {esc(row.reference)}</p>'
                order_rows += f'<li><b>{esc(row.reference)}</b> · {esc(row.created_at)} · {esc(customer_status.get(row.status, row.status))} · {esc(row.total)} €<p>Zahlungsart: {method}</p>{transfer}<ul>{positions}</ul></li>'
            body = f'<h2>Mein Konto</h2><form method="post" action="/shop/{esc(slug)}/konto"> <input type="hidden" name="csrf_token" value="{token}"><input type="hidden" name="action" value="profile"><label>Name<input name="name" maxlength="120" value="{esc(customer.name)}" required></label><p>E-Mail: {esc(customer.email)}</p><label>Lieferadresse<textarea name="address" maxlength="500">{esc(customer.address)}</textarea></label><button>Profil speichern</button></form><h3>Meine Bestellungen</h3><ul>{order_rows or "<li>Noch keine Bestellungen.</li>"}</ul><form method="post" action="/shop/{esc(slug)}/konto"><input type="hidden" name="csrf_token" value="{token}"><input type="hidden" name="action" value="logout"><button>Abmelden</button></form>'
        else:
            next_field = '<input type="hidden" name="next_step" value="checkout">' if request.query_params.get('next') == 'checkout' else ''
            body = f'''<h2>Mein Konto</h2><div class="grid"><form method="post" action="/shop/{esc(slug)}/konto"><h3>Anmelden</h3>{next_field}<input type="hidden" name="csrf_token" value="{token}"><input type="hidden" name="action" value="login"><label>E-Mail<input type="email" name="email" maxlength="254" required></label><label>Passwort<input type="password" name="password" required></label><button>Anmelden</button></form><form method="post" action="/shop/{esc(slug)}/konto"><h3>Registrieren</h3>{next_field}<input type="hidden" name="csrf_token" value="{token}"><input type="hidden" name="action" value="register"><label>Name<input name="name" maxlength="120" required></label><label>E-Mail<input type="email" name="email" maxlength="254" required></label><label>Lieferadresse<input name="address" maxlength="500" required></label><label>Passwort (mindestens 12 Zeichen)<input type="password" name="password" minlength="12" required></label><button>Konto anlegen</button></form></div>'''
        return HTMLResponse(f'<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Mein Konto – {esc(front.title)}</title><style>body{{font:16px system-ui;max-width:900px;margin:40px auto;padding:16px;background:#f4f6f9}}.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px}}form{{background:white;padding:20px;border-radius:12px}}label{{display:block;margin:10px 0}}input,textarea{{display:block;width:100%;padding:10px}}button{{padding:10px 16px}}</style><a href="/shop/{esc(slug)}">Zurück zum Shop</a> · <a href="/shop/{esc(slug)}?checkout=1">Zur Kasse</a>{payment_message}{body}</html>')

    @app.post('/shop/{slug}/konto')
    def update_store_account(slug: str, request: Request, action: str = Form(...), csrf_token: str = Form(...), email: str = Form(''), password: str = Form(''), name: str = Form(''), address: str = Form(''), next_step: str = Form(''), db=Depends(get_db)):
        get_public_front(db, slug)
        if not hmac.compare_digest(customer_csrf(request), csrf_token):
            raise HTTPException(403, 'Ungültiges Formular. Bitte die Seite neu laden.')
        target = f'/shop/{urllib.parse.quote(slug)}?checkout=1' if next_step == 'checkout' and action in ('register', 'login') else f'/shop/{urllib.parse.quote(slug)}/konto'
        response = RedirectResponse(target, status_code=303)
        if action == 'register':
            normalized_email = required(email.strip().casefold(), 'E-Mail', 254)
            if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', normalized_email) or len(password) < 12 or len(password.encode('utf-8')) > 72:
                raise HTTPException(400, 'Bitte eine gültige E-Mail-Adresse und ein Passwort mit 12 bis 72 UTF-8-Bytes eingeben.')
            if len(address.strip()) > 500:
                raise HTTPException(400, 'Die Lieferadresse ist zu lang.')
            if db.query(StoreCustomer.id).filter(func.lower(StoreCustomer.email) == normalized_email).first():
                raise HTTPException(409, 'Für diese E-Mail-Adresse besteht bereits ein Shop-Konto.')
            customer = StoreCustomer(email=normalized_email, password_hash=hash_pw(password), name=required(name, 'Name', 120), address=address.strip()[:500], created_at=datetime.now().strftime('%d.%m.%Y %H:%M'))
            db.add(customer)
            commit(db)
            response.set_cookie('store_customer', customer_token(customer), httponly=True, secure=request.url.scheme == 'https', samesite='lax', max_age=60 * 60 * 24 * 30)
        elif action == 'login':
            customer = db.query(StoreCustomer).filter(func.lower(StoreCustomer.email) == email.strip().casefold()).first()
            if not customer or not verify_pw(password, customer.password_hash):
                raise HTTPException(401, 'E-Mail-Adresse oder Passwort ist falsch.')
            response.set_cookie('store_customer', customer_token(customer), httponly=True, secure=request.url.scheme == 'https', samesite='lax', max_age=60 * 60 * 24 * 30)
        elif action == 'profile':
            customer = customer_from_request(request, db)
            if not customer:
                raise HTTPException(401, 'Bitte zuerst anmelden.')
            customer.name = required(name, 'Name', 120)
            if len(address.strip()) > 500:
                raise HTTPException(400, 'Die Lieferadresse ist zu lang.')
            customer.address = address.strip()
            commit(db)
        elif action == 'logout':
            response.delete_cookie('store_customer')
        else:
            raise HTTPException(400, 'Ungültige Kontoaktion.')
        return response

    @app.post('/shop/{slug}/checkout')
    async def submit_checkout(slug: str, request: Request, db=Depends(get_db)):
        front = get_public_front(db, slug)
        customer = customer_from_request(request, db)
        if not customer:
            raise HTTPException(401, 'Bitte zuerst ein Shop-Konto anlegen oder anmelden.')
        if not customer.address.strip():
            raise HTTPException(400, 'Bitte vor der Bestellung zuerst die Lieferadresse in „Mein Konto“ ergänzen.')
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 32768:
                raise HTTPException(413, 'Der Warenkorb ist zu groß.')
        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(400, 'Ungültige Checkout-Daten.')
        if not isinstance(data, dict):
            raise HTTPException(400, 'Ungültige Checkout-Daten.')
        payment_method = data.get('payment_method', 'bank')
        if payment_method not in ('bank', 'paypal'):
            raise HTTPException(400, 'Ungültige Zahlungsart.')
        config = db.get(StorePaymentConfig, 1)
        if payment_method == 'paypal' and (not config or not config.paypal_enabled):
            raise HTTPException(400, 'PayPal ist derzeit nicht aktiviert. Bitte Vorkasse auswählen.')
        if payment_method == 'paypal' and not (os.environ.get('STORE_PAYPAL_CLIENT_ID') and os.environ.get('STORE_PAYPAL_CLIENT_SECRET')):
            raise HTTPException(503, 'PayPal-Zugangsdaten fehlen. Bitte den Administrator informieren.')
        if payment_method == 'bank' and (not config or not config.account_holder or not config.iban):
            raise HTTPException(503, 'Vorkasse ist noch nicht eingerichtet. Bitte zuerst die Bankdaten in der Shop-Verwaltung hinterlegen.')
        raw_items = data.get('items')
        if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= 50:
            raise HTTPException(400, 'Der Warenkorb muss 1 bis 50 Artikel enthalten.')
        quantities = {}
        for item in raw_items:
            if not isinstance(item, dict) or type(item.get('id')) is not int or type(item.get('quantity')) is not int or not 1 <= item['quantity'] <= 1000 or item['id'] in quantities:
                raise HTTPException(400, 'Ungültiger Warenkorb.')
            quantities[item['id']] = item['quantity']
        products = db.query(Product).join(Listing, Listing.product_id == Product.id).filter(Listing.storefront_id == front.id, Product.active.is_(True), Product.id.in_(quantities)).all()
        limits = {row.product_id: row.quantity for row in db.query(ListingLimit).filter_by(storefront_id=front.id).all()}
        if len(products) != len(quantities) or any(available_quantity(product, limits) < quantities[product.id] for product in products):
            raise HTTPException(409, 'Ein Artikel ist nicht mehr verfügbar oder der Bestand reicht nicht aus.')
        snapshots = []
        total = Decimal('0.00')
        for product in products:
            quantity = quantities[product.id]
            category = db.get(Category, product.category_id)
            parent = db.get(Category, category.parent_id) if category and category.parent_id else None
            label = (parent.name + ' / ' if parent else '') + (category.name if category else '')
            snapshots.append({'id': product.id, 'sku': product.sku, 'name': product.name, 'category': label, 'price': str(product.price), 'quantity': quantity})
            total += product.price * quantity
        if total > Decimal('9999999999.99'):
            raise HTTPException(400, 'Der Warenkorb überschreitet den maximal zulässigen Bestellwert.')
        reference = secrets.token_hex(8).upper()
        paypal_token = secrets.token_urlsafe(32) if payment_method == 'paypal' else None
        order = CheckoutOrder(storefront_id=front.id, customer_id=customer.id, reference=reference, status='awaiting_payment', payment_method=payment_method, payment_status='pending', items_json=json.dumps(snapshots, ensure_ascii=False), total=total, paypal_token=paypal_token, created_at=datetime.now().strftime('%d.%m.%Y %H:%M'))
        db.add(order)
        db.flush()
        for product in sorted(products, key=lambda row: row.id):
            quantity = quantities[product.id]
            listed = db.query(Listing).filter(Listing.storefront_id == front.id, Listing.product_id == Product.id).exists()
            changed = db.query(Product).filter(Product.id == product.id, Product.stock >= quantity, Product.active.is_(True), listed).update({Product.stock: Product.stock - quantity}, synchronize_session=False)
            if changed != 1:
                db.rollback()
                raise HTTPException(409, 'Der Bestand hat sich während des Checkouts geändert.')
            db.add(StoreCheckoutItem(order_id=order.id, product_id=product.id, quantity=quantity))
        approval_url = None
        try:
            if payment_method == 'paypal':
                api_order = paypal_call(config, '/v2/checkout/orders', {'intent': 'CAPTURE', 'purchase_units': [{'reference_id': reference, 'custom_id': reference, 'amount': {'currency_code': 'EUR', 'value': f'{total:.2f}'}}], 'application_context': {'return_url': str(request.base_url).rstrip('/') + f'/shop/{urllib.parse.quote(slug)}/paypal/return?reference={reference}&token={urllib.parse.quote(paypal_token)}', 'cancel_url': str(request.base_url).rstrip('/') + f'/shop/{urllib.parse.quote(slug)}/paypal/cancel?reference={reference}&token={urllib.parse.quote(paypal_token)}'}})
                approval_url = next((link.get('href') for link in api_order.get('links', []) if link.get('rel') == 'approve'), None)
                if not api_order.get('id') or not approval_url:
                    raise HTTPException(502, 'PayPal hat keine gültige Freigabe-URL zurückgegeben.')
                order.payment_reference = api_order['id']
            commit(db)
        except HTTPException:
            db.rollback()
            raise
        result = {'reference': reference, 'payment_method': payment_method}
        if payment_method == 'paypal':
            result['approval_url'] = approval_url
        else:
            result['transfer'] = {'bank_name': config.bank_name if config else '', 'account_holder': config.account_holder if config else '', 'iban': config.iban if config else '', 'bic': config.bic if config else '', 'reference': reference, 'amount': f'{total:.2f}'}
        return JSONResponse(result, status_code=201)

    @app.get('/shop/{slug}/paypal/return')
    def paypal_return(slug: str, reference: str, token: str, db=Depends(get_db)):
        front = get_public_front(db, slug)
        order = db.query(CheckoutOrder).filter_by(reference=reference, storefront_id=front.id).first()
        if not order:
            raise HTTPException(404, 'PayPal-Bestellung nicht gefunden.')
        if order.payment_status != 'paid' and (not order.paypal_token or not hmac.compare_digest(order.paypal_token, token)):
            raise HTTPException(404, 'PayPal-Bestellung nicht gefunden.')
        if order.payment_status != 'paid':
            config = db.get(StorePaymentConfig, 1)
            result = paypal_call(config, f'/v2/checkout/orders/{urllib.parse.quote(order.payment_reference or "")}/capture', {})
            purchase_units = result.get('purchase_units', [])
            captures = purchase_units[0].get('payments', {}).get('captures', []) if purchase_units else []
            verified_capture = any(capture.get('status') == 'COMPLETED' and capture.get('amount', {}).get('currency_code') == 'EUR' and capture.get('amount', {}).get('value') == f'{order.total:.2f}' for capture in captures)
            if result.get('status') != 'COMPLETED' or not verified_capture or purchase_units[0].get('custom_id') != order.reference:
                raise HTTPException(409, 'PayPal-Zahlung konnte nicht eindeutig dieser Bestellung und Summe zugeordnet werden.')
            order.payment_status = 'paid'
            order.status = 'paid'
            order.paypal_token = None
            commit(db)
        return RedirectResponse(f'/shop/{urllib.parse.quote(slug)}/konto?payment=success', status_code=303)

    @app.get('/shop/{slug}/paypal/cancel')
    def paypal_cancel(slug: str, reference: str, token: str, db=Depends(get_db)):
        front = get_public_front(db, slug)
        order = db.query(CheckoutOrder).filter_by(reference=reference, storefront_id=front.id, paypal_token=token, status='awaiting_payment').first()
        if order and order.payment_status == 'pending':
            for item in db.query(StoreCheckoutItem).filter_by(order_id=order.id).order_by(StoreCheckoutItem.product_id).all():
                changed = db.query(Product).filter_by(id=item.product_id).update({Product.stock: Product.stock + item.quantity}, synchronize_session=False)
                if changed != 1:
                    raise HTTPException(409, 'Ein Artikel zur Bestandsrückbuchung fehlt; bitte manuell prüfen.')
            order.status = 'cancelled'
            order.payment_status = 'cancelled'
            order.paypal_token = None
            commit(db)
        return RedirectResponse(f'/shop/{urllib.parse.quote(slug)}/konto?paypal=cancel', status_code=303)

    def available_quantity(product, limits):
        limit = limits.get(product.id)
        return min(product.stock, limit) if limit is not None else product.stock

    @app.get('/shop/{slug}', response_class=HTMLResponse)
    def storefront(slug: str, request: Request, db=Depends(get_db)):
        front = get_public_front(db, slug)
        customer = customer_from_request(request, db)
        checkout_view = request.query_params.get('checkout') == '1'
        logo_html = f'<img class="shop-logo" src="/shop/{esc(front.slug)}/logo" alt="{esc(front.title)}">' if db.get(StoreLogo, front.id) else ''
        account_note = f'Angemeldet als {esc(customer.name)} · Lieferadresse: {esc(customer.address) or "Nicht hinterlegt"} · <a href="/shop/{esc(front.slug)}/konto">Profil bearbeiten</a>' if customer else f'<a href="/shop/{esc(front.slug)}/konto?next=checkout">Für die Bestellung anmelden oder Konto anlegen</a>'
        products = db.query(Product).join(Listing, Listing.product_id == Product.id).filter(Listing.storefront_id == front.id, Product.active.is_(True)).order_by(Product.name).all()
        limits = {x.product_id: x.quantity for x in db.query(ListingLimit).filter_by(storefront_id=front.id).all()}
        categories = {c.id: c for c in db.query(Category).all()}
        product_image_ids = {row.product_id for row in db.query(ProductImage.product_id).join(Listing, Listing.product_id == ProductImage.product_id).filter(Listing.storefront_id == front.id).all()}
        cards = ''
        category_labels = set()
        for p in products:
            category = categories.get(p.category_id)
            parent = categories.get(category.parent_id) if category else None
            label = (parent.name + ' / ' if parent else '') + (category.name if category else '')
            if label:
                category_labels.add(label)
            available = available_quantity(p, limits)
            icon = '📦' if front.theme == 'software' else ('💻' if 'laptop' in label.lower() else '🖥️')
            picture = f'<img src="/shop/{esc(front.slug)}/product/{p.id}/image" alt="{esc(p.name)}" loading="lazy">' if p.id in product_image_ids else icon
            cards += f'''<article class="product" data-category="{esc(label)}"><div class="product-icon">{picture}</div><small>{esc(label)} {'· DEMO' if p.demo else ''}</small><h3>{esc(p.name)}</h3><p>{esc(p.description)}</p><small>Art.-Nr. {esc(p.sku)}</small><strong>{esc(p.price)} €</strong><p>{'Auf Anfrage verfügbar: ' + str(available) + ' Stück' if available else 'Derzeit nicht verfügbar'}</p><button data-id="{p.id}" {'disabled' if available == 0 else ''}>In den Warenkorb</button></article>'''
        category_buttons = ''.join(f'<button type="button" data-category-filter="{esc(label)}" aria-pressed="false">{esc(label)}</button>' for label in sorted(category_labels))
        category_nav = f'<nav class="category-nav" aria-label="Kategorien"><button type="button" data-category-filter="" aria-pressed="true">Alle Artikel</button>{category_buttons}</nav>'
        title, color, background = themes[front.theme]
        dark = front.theme == 'dark'
        modern_shop = front.theme in ('hardware', 'software')
        payment_config = db.get(StorePaymentConfig, 1)
        paypal_available = bool(payment_config and payment_config.paypal_enabled and os.environ.get('STORE_PAYPAL_CLIENT_ID') and os.environ.get('STORE_PAYPAL_CLIENT_SECRET'))
        headline = 'Software für deinen Alltag.' if front.theme == 'software' else 'Technik entdecken.'
        shop_style = '''
        header{background:#fff;color:#10243a;border-bottom:1px solid #e2e8f0;padding:24px max(24px,calc((100% - 1200px)/2))} header strong{font-size:26px;letter-spacing:-.04em} header span{font-size:14px} main{max-width:1200px} .hero{margin:8px 0 24px;padding:32px;border-radius:12px;background:linear-gradient(115deg,#10243a,#253c56);color:white} .hero h1{margin:0 0 8px;font-size:clamp(28px,4vw,42px)} .hero label{display:block;max-width:500px;margin-top:22px} .hero input{margin-bottom:0} .category-nav{display:flex;gap:8px;overflow-x:auto;padding:0 0 18px} .category-nav button{white-space:nowrap;background:#fff;color:#22334a;border:1px solid #d5dce5} .category-nav button[aria-pressed=true]{background:''' + color + ''';border-color:''' + color + ''';color:white} .grid{grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:16px} .product{display:flex;flex-direction:column;border:1px solid #e3e7ed;border-radius:10px;box-shadow:0 3px 15px #10243a0d} .product[hidden]{display:none} .product-icon{background:#f5f7fa;border-radius:8px;margin-bottom:16px;padding:25px} .product h3{font-size:17px;margin:8px 0} .product p{font-size:14px;line-height:1.45} .product strong{font-size:21px;color:''' + color + ''';margin-top:12px} .product button{margin-top:auto} .product small{color:#607185} .cart{border:1px solid #e3e7ed} @media(max-width:600px){header{padding:18px} header strong{font-size:21px} main{padding:16px} .hero{padding:22px} .grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px} .product{padding:12px} .product-icon{font-size:32px;padding:15px} .product h3{font-size:15px} .product button{padding:10px 6px;font-size:12px}}'''
        if not modern_shop:
            shop_style = ''
        else:
            shop_style += '''
            header{border-top:8px solid ''' + ('#10243a' if front.theme == 'software' else '#171717') + ''';padding-top:16px;padding-bottom:16px}
            .hero{background:linear-gradient(115deg,''' + color + ''',#182b42);border-radius:4px;padding:24px;margin-bottom:16px}
            .hero h1{font-size:clamp(25px,3vw,34px)} .hero label{margin-top:12px}
            .category-nav{border-bottom:1px solid #d5dce5;margin-bottom:16px}
            .grid{grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:8px}
            .product{border-radius:4px;padding:12px;box-shadow:none}
            .product-icon{display:flex;align-items:center;justify-content:center;height:145px;background:#fff;margin-bottom:8px;padding:8px}
            .product-icon img{width:100%;height:100%;object-fit:contain}
            .product strong{display:block} .product button{border-radius:3px}
            @media(max-width:600px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.product-icon{height:110px}}
            '''
        shop_style += '.product-icon img{max-width:100%;max-height:145px;object-fit:contain}'
        shop_style += '[hidden]{display:none!important}'
        return f'''<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(front.title)}</title><style>
         *{{box-sizing:border-box}} body{{margin:0;font:16px system-ui;background:{background};color:{'#f8fafc' if dark else '#172033'}}} header{{background:{color};color:white;padding:22px}} main{{max-width:1200px;margin:auto;padding:24px}} .hero{{padding:36px 0}} .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:18px}} .product,.cart,.checkout-panel{{background:{'#28243b' if dark else 'white'};border-radius:16px;padding:20px;box-shadow:0 6px 25px #0001}} .product-icon{{font-size:45px;padding:15px;text-align:center}} button,.checkout-link{{background:{color};color:white;border:0;border-radius:8px;padding:10px 15px;cursor:pointer}} button:disabled{{opacity:.5;cursor:not-allowed}} input,textarea{{display:block;width:100%;padding:10px;margin:6px 0 12px;border:1px solid #94a3b8;border-radius:7px}} {shop_style} .header-nav{{display:flex;align-items:center;flex-wrap:wrap;gap:14px}} .header-nav a{{color:inherit}} .header-nav .checkout-link{{color:white;text-decoration:none}} .shop-logo{{max-width:180px;max-height:60px;object-fit:contain;vertical-align:middle}} .layout{{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:24px;align-items:start}} .cart{{margin:0;position:sticky;top:16px}} .cart button{{padding:5px 9px;margin:3px}} .checkout-panel{{margin-top:20px}} @media(max-width:850px){{.layout{{grid-template-columns:1fr}} .cart{{position:static}}}}</style></head><body><header><nav class="header-nav" aria-label="Shopmenü">{logo_html}<strong>{esc(front.title)}</strong><a href="/shop/{esc(front.slug)}">Shop</a><a href="/shop/{esc(front.slug)}/konto">Mein Konto</a><a href="#warenkorb">🛒 Warenkorb (<span id="cart-count">0</span>)</a><a class="checkout-link" href="/shop/{esc(front.slug)}?checkout=1">Zur Kasse</a></nav></header><main><div class="layout"><div><div class="hero"><h1>{'Kasse' if checkout_view else headline}</h1><p>{'Prüfe deinen Warenkorb und deine Lieferadresse vor der Bestellung.' if checkout_view else 'Wähle deine Artikel und sende uns eine unverbindliche Anfrage oder bestelle verbindlich im Checkout.'}</p><label {'hidden' if checkout_view else ''}>Suche nach Artikel, Kategorie oder Hersteller <input id="filter" type="search" placeholder="z. B. Laptop oder Dell"></label></div><div {'hidden' if checkout_view else ''}>{category_nav}<div class="grid">{cards or '<p>Aktuell sind keine Artikel eingestellt.</p>'}</div></div>
         <section class="checkout-panel" {'hidden' if not checkout_view else ''}><h2>Bestellung abschließen</h2><p>{account_note}</p><label>Zahlungsart für Bestellung<select id="payment-method"><option value="bank">Vorkasse / Überweisung</option>{'<option value="paypal">PayPal</option>' if paypal_available else ''}</select></label><p>Bitte prüfe Artikel, Gesamtbetrag und Lieferadresse vor dem Absenden.</p><button type="button" id="checkout">Zahlungspflichtig bestellen</button><p id="status" role="status"></p><div id="transfer-details"></div></section><section class="checkout-panel"><h2>Unverbindliche Anfrage</h2><p>Eine Anfrage reserviert keinen Bestand.</p><form id="order"><label>Name<input name="name" maxlength="120" required></label><label>E-Mail<input type="email" name="email" maxlength="254" required></label><label>Nachricht<textarea name="message" maxlength="2000"></textarea></label><button>Unverbindlich anfragen</button></form><p id="inquiry-status" role="status"></p></section></div><aside class="cart" id="warenkorb"><h2>Warenkorb</h2><div id="cart"></div><p id="cart-total"></p><a class="checkout-link" href="/shop/{esc(front.slug)}?checkout=1">Zur Kasse</a></aside></div></main>
         <script>const items={json.dumps([{'id': p.id, 'name': p.name, 'price': str(p.price), 'stock': available_quantity(p, limits)} for p in products]).replace('<', chr(92)+'u003c')}; const key='store-cart-{front.id}'; let cart; try{{cart=JSON.parse(localStorage.getItem(key)||'{{}}')}}catch(e){{cart={{}}}} if(!cart||typeof cart!=='object'||Array.isArray(cart))cart={{}};
        let selectedCategory=''; function filterProducts(){{const query=document.getElementById('filter').value.toLocaleLowerCase();document.querySelectorAll('.product').forEach(card=>{{card.hidden=(selectedCategory!==''&&card.dataset.category!==selectedCategory)||!card.textContent.toLocaleLowerCase().includes(query)}})}}
        document.getElementById('filter').addEventListener('input',filterProducts);document.querySelectorAll('[data-category-filter]').forEach(button=>button.addEventListener('click',()=>{{selectedCategory=button.dataset.categoryFilter;document.querySelectorAll('[data-category-filter]').forEach(item=>item.setAttribute('aria-pressed',String(item===button)));filterProducts()}}));
        function draw(){{const box=document.getElementById('cart');box.replaceChildren();let countTotal=0,total=0;for(const p of items){{const count=Number(cart[p.id]||0);if(!Number.isInteger(count)||count<1)continue;countTotal+=count;total+=Math.round(Number(p.price)*100)*count;const row=document.createElement('p');row.textContent=p.name+' – '+count+' × '+p.price+' € ';for(const [label,delta] of [['−',-1],['+',1]]){{const button=document.createElement('button');button.type='button';button.textContent=label;button.setAttribute('aria-label',p.name+(delta<0?' reduzieren':' erhöhen'));button.disabled=delta>0&&count>=Math.min(p.stock,1000);button.onclick=()=>{{const next=count+delta;if(next<=0)delete cart[p.id];else cart[p.id]=next;save()}};row.appendChild(button)}}const remove=document.createElement('button');remove.type='button';remove.textContent='Entfernen';remove.onclick=()=>{{delete cart[p.id];save()}};row.appendChild(remove);box.appendChild(row)}}if(!countTotal)box.textContent='Dein Warenkorb ist leer.';document.getElementById('cart-count').textContent=countTotal;document.getElementById('cart-total').textContent='Summe: '+(total/100).toFixed(2)+' €'}}
        const drawItems=draw;draw=function(){{drawItems();for(const id of Object.keys(cart)){{if(items.some(p=>String(p.id)===id))continue;const row=document.createElement('p');row.textContent='Nicht mehr angebotener Artikel ('+id+'). Bitte entfernen. ';const remove=document.createElement('button');remove.type='button';remove.textContent='Entfernen';remove.onclick=()=>{{delete cart[id];save()}};row.appendChild(remove);document.getElementById('cart').appendChild(row)}}}};
        function save(){{localStorage.setItem(key,JSON.stringify(cart));draw()}} document.querySelectorAll('.product button').forEach(button=>button.onclick=()=>{{const p=items.find(i=>i.id===Number(button.dataset.id));cart[p.id]=Math.min(p.stock,1000,(Number(cart[p.id])||0)+1);save()}});window.addEventListener('storage',event=>{{if(event.key===key){{try{{cart=JSON.parse(event.newValue||'{{}}');if(!cart||typeof cart!=='object'||Array.isArray(cart))cart={{}}}}catch(e){{cart={{}}}}draw()}}}});draw();
        document.getElementById('order').onsubmit=async e=>{{e.preventDefault();const status=document.getElementById('inquiry-status');const button=e.target.querySelector('button');button.disabled=true;status.textContent='Anfrage wird gesendet …';try{{const f=new FormData(e.target);const response=await fetch('/shop/{esc(front.slug)}/inquiry',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{name:f.get('name'),email:f.get('email'),message:f.get('message'),items:Object.entries(cart).map(([id,quantity])=>({{id:Number(id),quantity:Number(quantity)}}))}})}});const result=await response.json();if(!response.ok)throw new Error(result.detail||'Anfrage fehlgeschlagen');cart={{}};save();e.target.reset();status.textContent='Anfrage '+result.reference+' wurde übermittelt.'}}catch(error){{status.textContent='Fehler: '+error.message}}finally{{button.disabled=false}}}};
        document.getElementById('checkout').onclick=async()=>{{const status=document.getElementById('status');const button=document.getElementById('checkout');button.disabled=true;status.textContent='Bestellung wird geprüft …';document.getElementById('transfer-details').replaceChildren();try{{const response=await fetch('/shop/{esc(front.slug)}/checkout',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{payment_method:document.getElementById('payment-method').value,items:Object.entries(cart).map(([id,quantity])=>({{id:Number(id),quantity:Number(quantity)}}))}})}});const result=await response.json();if(response.status===401){{location.href='/shop/{esc(front.slug)}/konto?next=checkout';return}}if(!response.ok)throw new Error(result.detail||'Checkout fehlgeschlagen');cart={{}};save();if(result.approval_url){{location.href=result.approval_url;return}}status.textContent='Bestellung '+result.reference+' ist eingegangen. Bitte den Betrag überweisen.';const transfer=result.transfer;const details=document.getElementById('transfer-details');details.textContent='Empfänger: '+transfer.account_holder+' · Bank: '+transfer.bank_name+' · IBAN: '+transfer.iban+' · BIC: '+transfer.bic+' · Betrag: '+transfer.amount+' EUR · Verwendungszweck: '+transfer.reference}}catch(error){{status.textContent='Fehler: '+error.message}}finally{{button.disabled=false}}}};</script></body></html>'''

    @app.post('/shop/{slug}/inquiry')
    async def submit_inquiry(slug: str, request: Request, db=Depends(get_db)):
        from datetime import datetime
        front = get_public_front(db, slug)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 32768:
                raise HTTPException(413, 'Die Anfrage ist zu groß.')
        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(400, 'Ungültige Anfrage.')
        if not isinstance(data, dict):
            raise HTTPException(400, 'Ungültige Anfrage.')
        name, email, message = data.get('name'), data.get('email'), data.get('message', '')
        if not all(isinstance(v, str) for v in (name, email, message)):
            raise HTTPException(400, 'Ungültige Kontaktdaten.')
        name = required(name, 'Name', 120)
        email = required(email, 'E-Mail', 254)
        if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email) or len(message) > 2000:
            raise HTTPException(400, 'Ungültige E-Mail-Adresse oder Nachricht.')
        items = data.get('items')
        if not isinstance(items, list) or not 1 <= len(items) <= 50:
            raise HTTPException(400, 'Der Warenkorb muss 1 bis 50 Artikel enthalten.')
        quantities = {}
        for item in items:
            if not isinstance(item, dict) or type(item.get('id')) is not int or type(item.get('quantity')) is not int or not 1 <= item['quantity'] <= 1000 or item['id'] in quantities:
                raise HTTPException(400, 'Ungültiger Warenkorb.')
            quantities[item['id']] = item['quantity']
        products = db.query(Product).join(Listing, Listing.product_id == Product.id).filter(Listing.storefront_id == front.id, Product.active.is_(True), Product.id.in_(quantities)).all()
        limits = {x.product_id: x.quantity for x in db.query(ListingLimit).filter_by(storefront_id=front.id).all()}
        if len(products) != len(quantities) or any(available_quantity(p, limits) < quantities[p.id] for p in products):
            raise HTTPException(409, 'Ein Artikel ist nicht mehr verfügbar oder der Bestand reicht nicht aus.')
        snapshot = [{'sku': p.sku, 'name': p.name, 'price': str(p.price), 'quantity': quantities[p.id]} for p in products]
        total = sum((p.price * quantities[p.id] for p in products), Decimal('0'))
        reference = secrets.token_hex(8).upper()
        db.add(Inquiry(storefront_id=front.id, reference=reference, customer_name=name, customer_email=email, message=message.strip(), items_json=json.dumps(snapshot, ensure_ascii=False), total=total, created_at=datetime.now().strftime('%d.%m.%Y %H:%M')))
        commit(db)
        return JSONResponse({'reference': reference}, status_code=201)

    return render_management
