from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.orm import joinedload
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from flask_wtf import CSRFProtect
from functools import wraps
from flask_mail import Mail, Message
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
from PIL import Image
import os
import re
import json
import random
import csv
import secrets
import logging
import traceback
from io import StringIO

# ============================================================
# ENVIRONMENT & PATHS (Executable Compatibility)
# ============================================================
import sys
import shutil

# Determine if we are running in a PyInstaller bundle
if getattr(sys, 'frozen', False):
    application_path = os.path.dirname(sys.executable)
    # PyInstaller creates a temp folder and stores path in _MEIPASS
    bundle_dir = getattr(sys, '_MEIPASS', application_path)
else:
    application_path = os.path.dirname(os.path.abspath(__file__))
    bundle_dir = application_path

# Load environment variables from the folder containing the exe, or inside the bundle
dotenv_path = os.path.join(application_path, '.env')
if not os.path.exists(dotenv_path):
    dotenv_path = os.path.join(bundle_dir, '.env')
load_dotenv(dotenv_path)

app = Flask(__name__, 
            template_folder=os.path.join(bundle_dir, 'templates'),
            static_folder=os.path.join(bundle_dir, 'static'))
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'mercapp-dev-key-2026')

# CRITICAL: Disable CSRF token expiration — POS stays open 8-12 hours daily.
# Default is 3600s (1 hour), after which ALL sales fail until page refresh.
app.config['WTF_CSRF_TIME_LIMIT'] = None  # Tokens never expire

# Keep login sessions alive for 30 days
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)
app.config['SESSION_PERMANENT'] = True

# ============================================================
# PERSISTENCE & AUTO-MIGRATION (AppData for Windows Executable)
# ============================================================
import sys
import shutil

# Determine persistent data directory
if os.getenv('DATA_DIR'):
    DATA_DIR = os.getenv('DATA_DIR')
elif os.name == 'nt' and not os.getenv('RENDER'): # Windows desktop environment
    DATA_DIR = os.path.join(os.getenv('APPDATA', os.path.expanduser('~')), 'MercAPP')
else:
    # Linux/Render or local dev
    DATA_DIR = application_path

LOGS_DIR = os.path.join(DATA_DIR, 'logs')
os.makedirs(LOGS_DIR, exist_ok=True)

# Configure file-based error logging
log_file = os.path.join(LOGS_DIR, 'mercapp_errors.log')
file_handler = logging.FileHandler(log_file, encoding='utf-8')
file_handler.setLevel(logging.ERROR)
file_handler.setFormatter(logging.Formatter(
    '%(asctime)s [%(levelname)s] %(message)s\n'
))

os.makedirs(DATA_DIR, exist_ok=True)
DEFAULT_DB_PATH = os.path.join(DATA_DIR, 'mercapp.db')

# Automatic migration script for existing local db and images (runs once)
if os.name == 'nt' and not os.getenv('RENDER') and not os.path.exists(DEFAULT_DB_PATH):
    local_db = os.path.join(os.path.abspath(os.path.dirname(__file__)), 'mercapp.db')
    if os.path.exists(local_db):
        try:
            shutil.copy2(local_db, DEFAULT_DB_PATH)
            local_static_images = os.path.join(os.path.abspath(os.path.dirname(__file__)), 'static', 'images')
            appdata_images = os.path.join(DATA_DIR, 'images')
            if os.path.exists(local_static_images):
                shutil.copytree(local_static_images, appdata_images, dirs_exist_ok=True)
        except Exception as e:
            print("Auto-migration to AppData failed:", e)

# Configure engine options conditionally based on the database type
db_uri = os.getenv('DATABASE_URI') or os.getenv('DATABASE_URL') or f"sqlite:///{DEFAULT_DB_PATH}"
if db_uri.startswith('postgres://'):
    db_uri = db_uri.replace('postgres://', 'postgresql://', 1)

app.config['SQLALCHEMY_DATABASE_URI'] = db_uri
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

engine_options = {
    'pool_pre_ping': True,
    'pool_recycle': 60,
    'pool_timeout': 20,
}

if db_uri.startswith('sqlite'):
    engine_options['connect_args'] = {'timeout': 30}
elif db_uri.startswith('mysql'):
    connect_args = {'connect_timeout': 30}
    # Path to CA certificates bundle on Render (Ubuntu/Debian) or standard Linux paths
    ca_path = '/etc/ssl/certs/ca-certificates.crt'
    if os.getenv('SSL_CA_PATH'):
        connect_args['ssl'] = {'ssl_ca': os.getenv('SSL_CA_PATH')}
    elif os.path.exists(ca_path):
        connect_args['ssl'] = {'ssl_ca': ca_path}
    else:
        # Standard fallback on some other systems (like macOS or Centos)
        for p in ['/etc/pki/tls/certs/ca-bundle.crt', '/etc/ssl/ca-bundle.pem']:
            if os.path.exists(p):
                connect_args['ssl'] = {'ssl_ca': p}
                break
    engine_options['connect_args'] = connect_args

app.config['SQLALCHEMY_ENGINE_OPTIONS'] = engine_options
app.config['MAX_CONTENT_LENGTH'] = 5 * 1024 * 1024  # 5MB max upload

# Flask-Mail Configuration
app.config['MAIL_SERVER'] = os.getenv('MAIL_SERVER', 'smtp.gmail.com')
app.config['MAIL_PORT'] = int(os.getenv('MAIL_PORT', 587))
app.config['MAIL_USE_TLS'] = True
app.config['MAIL_USERNAME'] = os.getenv('MAIL_USERNAME', '')
app.config['MAIL_PASSWORD'] = os.getenv('MAIL_PASSWORD', '')
app.config['MAIL_DEFAULT_SENDER'] = os.getenv('MAIL_USERNAME', 'noreply@mercapp.com')

db = SQLAlchemy(app)

# Enable WAL mode for SQLite — allows concurrent reads + writes (prevents "database is locked")
from sqlalchemy import event
from sqlalchemy.engine import Engine
@event.listens_for(Engine, 'connect')
def set_sqlite_pragma(dbapi_connection, connection_record):
    if db_uri.startswith('sqlite'):
        cursor = dbapi_connection.cursor()
        cursor.execute('PRAGMA journal_mode=WAL')
        cursor.execute('PRAGMA busy_timeout=30000')  # 30 seconds
        cursor.close()

csrf = CSRFProtect(app)
mail = Mail(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Por favor inicia sesión para acceder.'
login_manager.login_message_category = 'error'

# Attach file logger to Flask app
app.logger.addHandler(file_handler)
app.logger.setLevel(logging.ERROR)

# ============================================================
# CRITICAL: Clean up DB sessions after EVERY request
# Without this, a failed transaction can permanently lock SQLite
# and the client would have to restart the entire program.
# ============================================================
@app.teardown_appcontext
def shutdown_session(exception=None):
    if exception:
        db.session.rollback()
    db.session.remove()

@app.errorhandler(500)
def internal_error(error):
    """Capture and log Internal Server Errors with full traceback."""
    tb = traceback.format_exc()
    app.logger.error(f"500 Error: {error}\n{tb}")
    db.session.rollback()
    return f"""<html><head><title>Error - MercAPP</title>
    <style>body{{font-family:Arial;padding:40px;background:#1a1a2e;color:#e0e0e0}}
    .box{{background:#16213e;padding:30px;border-radius:12px;max-width:800px;margin:auto}}
    h1{{color:#e94560}} pre{{background:#0f3460;padding:15px;border-radius:8px;overflow-x:auto;font-size:13px}}
    a{{color:#00d2ff;text-decoration:none}}</style></head>
    <body><div class='box'><h1>⚠️ Error en MercAPP</h1>
    <p>Ocurrió un error interno. Detalles:</p>
    <pre>{tb}</pre>
    <p>Este error fue guardado en: <code>{log_file}</code></p>
    <br><a href='/'>← Volver al inicio</a></div></body></html>""", 500

@app.errorhandler(Exception)
def handle_exception(error):
    """Catch-all for unhandled exceptions."""
    tb = traceback.format_exc()
    app.logger.error(f"Unhandled Exception: {error}\n{tb}")
    db.session.rollback()
    return f"""<html><head><title>Error - MercAPP</title>
    <style>body{{font-family:Arial;padding:40px;background:#1a1a2e;color:#e0e0e0}}
    .box{{background:#16213e;padding:30px;border-radius:12px;max-width:800px;margin:auto}}
    h1{{color:#e94560}} pre{{background:#0f3460;padding:15px;border-radius:8px;overflow-x:auto;font-size:13px}}
    a{{color:#00d2ff;text-decoration:none}}</style></head>
    <body><div class='box'><h1>⚠️ Error en MercAPP</h1>
    <p>Ocurrió un error inesperado:</p>
    <pre>{error}\n\n{tb}</pre>
    <p>Este error fue guardado en: <code>{log_file}</code></p>
    <br><a href='/'>← Volver al inicio</a></div></body></html>""", 500

UPLOAD_FOLDER = os.path.join(DATA_DIR, 'images', 'products')
CATEGORIES_UPLOAD_FOLDER = os.path.join(DATA_DIR, 'images', 'categories')
STORE_UPLOAD_FOLDER = os.path.join(DATA_DIR, 'images') # For logos

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(CATEGORIES_UPLOAD_FOLDER, exist_ok=True)

ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp', 'avif', 'jfif'}

from flask import send_from_directory

@app.route('/user_images/<path:filename>')
def user_images(filename):
    """Serve uploaded images securely from the persistent DATA_DIR."""
    # First try AppData directory (for uploaded products/categories/logos)
    appdata_path = os.path.join(DATA_DIR, 'images', filename)
    if os.path.exists(appdata_path):
        return send_from_directory(os.path.join(DATA_DIR, 'images'), filename)
    # Fallback to local static/images (for default images bundled in the exe)
    return send_from_directory(os.path.join(app.static_folder, 'images'), filename)

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def save_product_image(file, product_name):
    """Save and optimize product image, returns filename."""
    if file and allowed_file(file.filename):
        ext = file.filename.rsplit('.', 1)[1].lower()
        safe_name = re.sub(r'[^a-zA-Z0-9]', '_', product_name.lower())
        filename = f"{safe_name}_{int(datetime.now().timestamp())}.{ext}"
        filepath = os.path.join(UPLOAD_FOLDER, filename)
        
        # Save and optimize image
        img = Image.open(file)
        img.thumbnail((400, 400))
        if img.mode in ('RGBA', 'P'):
            img = img.convert('RGB')
        img.save(filepath, quality=85, optimize=True)
        return filename
    return None

def save_category_image(file, category_name):
    """Save and optimize category image, returns filename."""
    if file and allowed_file(file.filename):
        ext = file.filename.rsplit('.', 1)[1].lower()
        safe_name = re.sub(r'[^a-zA-Z0-9]', '_', category_name.lower())
        filename = f"cat_{safe_name}_{int(datetime.now().timestamp())}.{ext}"
        os.makedirs(CATEGORIES_UPLOAD_FOLDER, exist_ok=True)
        filepath = os.path.join(CATEGORIES_UPLOAD_FOLDER, filename)
        
        # Save and optimize image
        img = Image.open(file)
        img.thumbnail((600, 400)) # slightly wider for banners
        if img.mode in ('RGBA', 'P'):
            img = img.convert('RGB')
        img.save(filepath, quality=85, optimize=True)
        return filename
    return None

def format_cop(value):
    """Format integer to Colombian Peso string: 15500 -> '$15.500'"""
    if value is None:
        return '$0'
    return f"${value:,.0f}".replace(',', '.')

def round_to_50(value):
    """Round a value to the nearest $50 COP."""
    return int(round(value / 50.0) * 50)

def format_weight(grams, unit='kg'):
    """Format grams to display string: 1400, 'kg' -> '1.400 kg' / 1400, 'lb' -> '2.800 lb'"""
    if unit == 'lb':
        libras = grams / 500.0
        return f"{libras:,.3f} lb".replace(',', '.')
    else:
        kilos = grams / 1000.0
        return f"{kilos:,.3f} kg".replace(',', '.')

# Register template filters
app.jinja_env.filters['cop'] = format_cop
app.jinja_env.filters['format_weight'] = format_weight

# ============================================================
# MODELS
# ============================================================

class Store(db.Model):
    __tablename__ = 'tienda'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now)
    is_active = db.Column(db.Boolean, default=True)
    
    users = db.relationship('User', backref='store', lazy=True)
    categories = db.relationship('Category', backref='store', lazy=True)
    products = db.relationship('Product', backref='store', lazy=True)
    sales = db.relationship('Sale', backref='store', lazy=True)
    settings = db.relationship('StoreSettings', backref='store', lazy=True)
    sessions = db.relationship('CashSession', backref='store', lazy=True)

class User(UserMixin, db.Model):
    __tablename__ = 'usuario'
    id = db.Column(db.Integer, primary_key=True)
    store_id = db.Column(db.Integer, db.ForeignKey('tienda.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    is_admin = db.Column(db.Boolean, default=True)
    username = db.Column(db.String(50), nullable=True)  # For cashiers: 'Caja 1', 'Caja 2'
    is_active_cashier = db.Column(db.Boolean, default=True)  # To deactivate without deleting
    created_at = db.Column(db.DateTime, default=datetime.now)
    sales = db.relationship('Sale', backref='cashier', lazy=True)
    sessions = db.relationship('CashSession', backref='cashier', lazy=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)


class Category(db.Model):
    __tablename__ = 'categoria'
    id = db.Column(db.Integer, primary_key=True)
    store_id = db.Column(db.Integer, db.ForeignKey('tienda.id'), nullable=False)
    name = db.Column(db.String(50), nullable=False)
    slug = db.Column(db.String(50), nullable=False)
    image = db.Column(db.String(200), default='default_category.png')
    description = db.Column(db.String(200))
    display_order = db.Column(db.Integer, default=0)
    visible_in_pos = db.Column(db.Boolean, default=True)
    subcategories = db.relationship('Subcategory', backref='category', lazy=True, cascade='all, delete-orphan')
    products = db.relationship('Product', backref='category', lazy=True)


class Subcategory(db.Model):
    __tablename__ = 'subcategoria'
    id = db.Column(db.Integer, primary_key=True)
    store_id = db.Column(db.Integer, db.ForeignKey('tienda.id'), nullable=False)
    name = db.Column(db.String(50), nullable=False)
    slug = db.Column(db.String(50), nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey('categoria.id'), nullable=False)
    image = db.Column(db.String(200), default='default_subcategory.png')
    display_order = db.Column(db.Integer, default=0)
    products = db.relationship('Product', backref='subcategory', lazy=True)


class Product(db.Model):
    __tablename__ = 'producto'
    id = db.Column(db.Integer, primary_key=True)
    store_id = db.Column(db.Integer, db.ForeignKey('tienda.id'), nullable=False)
    name = db.Column(db.String(150), nullable=False)
    barcode = db.Column(db.String(50), nullable=True) # Uniques per store theoretically, but keep nullable
    price = db.Column(db.Integer, nullable=False)  # COP integers only (per unit, per kg, or per lb)
    category_id = db.Column(db.Integer, db.ForeignKey('categoria.id'), nullable=False)
    subcategory_id = db.Column(db.Integer, db.ForeignKey('subcategoria.id'), nullable=True)
    image = db.Column(db.String(200), default='default_product.png')
    has_barcode = db.Column(db.Boolean, default=False)
    stock = db.Column(db.Integer, nullable=True)
    sell_by_weight = db.Column(db.Boolean, default=False)
    weight_unit = db.Column(db.String(5), default='kg')  # 'kg' or 'lb' (Colombian libra = 500g)
    is_active = db.Column(db.Boolean, default=True)
    sale_count = db.Column(db.Integer, default=0)
    plu_code = db.Column(db.String(10), nullable=True)  # PLU code for label-printing scales (e.g., '00015')
    created_at = db.Column(db.DateTime, default=datetime.now)


class CashSession(db.Model):
    __tablename__ = 'sesion_caja'
    id = db.Column(db.Integer, primary_key=True)
    store_id = db.Column(db.Integer, db.ForeignKey('tienda.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False)
    opened_at = db.Column(db.DateTime, default=datetime.now)
    closed_at = db.Column(db.DateTime, nullable=True)
    base_amount = db.Column(db.Integer, nullable=False, default=0)
    cash_sales = db.Column(db.Integer, default=0)
    card_sales = db.Column(db.Integer, default=0)
    transfer_sales = db.Column(db.Integer, default=0)
    expected_cash = db.Column(db.Integer, default=0)
    actual_cash = db.Column(db.Integer, nullable=True)
    status = db.Column(db.String(20), default='abierta') # abierta, cerrada
    sales = db.relationship('Sale', backref='session', lazy=True)


class Sale(db.Model):
    __tablename__ = 'venta'
    id = db.Column(db.Integer, primary_key=True)
    store_id = db.Column(db.Integer, db.ForeignKey('tienda.id'), nullable=False)
    cash_session_id = db.Column(db.Integer, db.ForeignKey('sesion_caja.id'), nullable=True)
    credit_client_id = db.Column(db.Integer, db.ForeignKey('cliente_credito.id'), nullable=True)
    receipt_number = db.Column(db.String(30), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False)
    sale_date = db.Column(db.DateTime, default=datetime.now)
    subtotal = db.Column(db.Integer, nullable=False)
    total = db.Column(db.Integer, nullable=False)
    payment_method = db.Column(db.String(20), nullable=False)  # efectivo, tarjeta, transferencia, fiado
    amount_received = db.Column(db.Integer, default=0)
    change_given = db.Column(db.Integer, default=0)
    payment_ref = db.Column(db.String(100), nullable=True)
    status = db.Column(db.String(20), default='completada')  # completada, anulada
    items = db.relationship('SaleItem', backref='sale', lazy=True, cascade='all, delete-orphan')
    
    @property
    def items_count(self):
        return sum(item.quantity for item in self.items)


class SaleItem(db.Model):
    __tablename__ = 'detalle_venta'
    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey('venta.id'), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey('producto.id'), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)  # Units for regular, 1 for weight-based
    unit_price = db.Column(db.Integer, nullable=False)  # Price at time of sale (per unit/kg/lb)
    subtotal = db.Column(db.Integer, nullable=False)
    weight_grams = db.Column(db.Integer, nullable=True)  # Weight in grams (only for weight-based products)
    weight_unit = db.Column(db.String(5), nullable=True)  # 'kg' or 'lb' at time of sale
    product = db.relationship('Product', backref='sale_items')


class Customer(UserMixin, db.Model):
    """B2C Customers who place orders online."""
    __tablename__ = 'cliente_web'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    address = db.Column(db.String(200), nullable=True)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now)
    
    orders = db.relationship('Order', backref='customer_web', lazy=True)

    def get_id(self):
        return f"customer_{self.id}"


class OrderNotification(db.Model):
    """Internal notifications sent by Admin to Customer regarding an order."""
    __tablename__ = 'notificacion_pedido'
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('pedido.id'), nullable=False)
    message = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now)


class Order(db.Model):
    """Storefront Delivery/Pickup Orders."""
    __tablename__ = 'pedido'
    id = db.Column(db.Integer, primary_key=True)
    store_id = db.Column(db.Integer, db.ForeignKey('tienda.id'), nullable=False)
    customer_id = db.Column(db.Integer, db.ForeignKey('cliente_web.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=True)  # Cajero/Admin que lo factura
    sale_id = db.Column(db.Integer, db.ForeignKey('venta.id'), nullable=True)   # Venta POS enlazada al facturar
    customer_name = db.Column(db.String(100), nullable=False) # Copia por si el usuario cambia de nombre
    customer_phone = db.Column(db.String(20), nullable=False)
    customer_address = db.Column(db.String(200), nullable=True)
    order_type = db.Column(db.String(20), default='domicilio')    # 'domicilio' o 'recoger'
    payment_method = db.Column(db.String(20), default='efectivo')
    delivery_cost = db.Column(db.Integer, default=0)
    subtotal = db.Column(db.Integer, nullable=False, default=0)
    total = db.Column(db.Integer, nullable=False, default=0)
    status = db.Column(db.String(20), default='pendiente')        # 'pendiente', 'confirmado', 'completado', 'cancelado'
    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.now)
    
    items = db.relationship('OrderItem', backref='order', lazy=True, cascade='all, delete-orphan')
    notifications = db.relationship('OrderNotification', backref='order', lazy=True, cascade='all, delete-orphan')
    sale = db.relationship('Sale', backref='order', lazy=True)
    store = db.relationship('Store', backref='orders', lazy=True)

class OrderItem(db.Model):
    """Items inside a WhatsApp Order."""
    __tablename__ = 'detalle_pedido'
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('pedido.id'), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey('producto.id'), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    unit_price = db.Column(db.Integer, nullable=False)
    subtotal = db.Column(db.Integer, nullable=False)
    weight_grams = db.Column(db.Integer, nullable=True)
    weight_unit = db.Column(db.String(5), nullable=True)  # 'kg' or 'lb'
    product = db.relationship('Product', backref='order_items_rel')


class CreditClient(db.Model):
    """Clients who buy on credit (fiado)."""
    __tablename__ = 'cliente_credito'
    id = db.Column(db.Integer, primary_key=True)
    store_id = db.Column(db.Integer, db.ForeignKey('tienda.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    phone = db.Column(db.String(20), nullable=True)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.now)
    credit_sales = db.relationship('CreditSale', backref='client', lazy=True)
    payments = db.relationship('CreditPayment', backref='client', lazy=True)
    store = db.relationship('Store', backref='credit_clients')

    @property
    def total_debt(self):
        """Total outstanding debt for this client."""
        return sum(cs.balance for cs in self.credit_sales if cs.status == 'pendiente')

    @property
    def total_purchased(self):
        """Total amount ever purchased on credit."""
        return sum(cs.amount for cs in self.credit_sales)

    @property
    def total_paid(self):
        """Total paid so far."""
        return sum(p.amount for p in self.payments)

    @property
    def debt_status(self):
        """'pagado' if no outstanding debt, else 'pendiente'."""
        return 'pagado' if self.total_debt <= 0 else 'pendiente'


class CreditSale(db.Model):
    """A sale made on credit linked to a client."""
    __tablename__ = 'venta_credito'
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey('cliente_credito.id'), nullable=False)
    sale_id = db.Column(db.Integer, db.ForeignKey('venta.id'), nullable=False)
    amount = db.Column(db.Integer, nullable=False)  # Total of the sale
    balance = db.Column(db.Integer, nullable=False)  # Remaining to pay
    status = db.Column(db.String(20), default='pendiente')  # pendiente, pagado
    created_at = db.Column(db.DateTime, default=datetime.now)
    sale = db.relationship('Sale', backref='credit_sale_record')


class CreditPayment(db.Model):
    """A payment made against a client's credit balance."""
    __tablename__ = 'pago_credito'
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey('cliente_credito.id'), nullable=False)
    amount = db.Column(db.Integer, nullable=False)
    payment_method = db.Column(db.String(20), default='efectivo')
    payment_date = db.Column(db.DateTime, default=datetime.now)
    notes = db.Column(db.String(200), nullable=True)

class PasswordReset(db.Model):

    """Tokens for password recovery."""
    __tablename__ = 'recuperacion_contrasena'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False)
    token = db.Column(db.String(100), unique=True, nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    used = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.now)
    user = db.relationship('User', backref='password_resets')


class AppLicense(db.Model):
    __tablename__ = 'app_license'
    id = db.Column(db.Integer, primary_key=True)
    expiration_date = db.Column(db.DateTime, nullable=False)
    last_time_checked = db.Column(db.DateTime, nullable=True)


class StoreSettings(db.Model):
    __tablename__ = 'configuracion_tienda'
    id = db.Column(db.Integer, primary_key=True)
    store_id = db.Column(db.Integer, db.ForeignKey('tienda.id'), nullable=False)
    store_name = db.Column(db.String(100), default='MercAPP')
    logo = db.Column(db.String(200), default='logo.png')
    qr_transferencia = db.Column(db.String(200), default='')
    razon_social = db.Column(db.String(200), default='MercAPP S.A.S')
    nit = db.Column(db.String(20), default='000.000.000-0')
    rut = db.Column(db.String(30), default='')
    regimen_tributario = db.Column(db.String(100), default='No responsable de IVA')
    gran_contribuyente = db.Column(db.String(100), default='')
    agente_retencion = db.Column(db.String(100), default='')
    direccion = db.Column(db.String(200), default='')
    telefono = db.Column(db.String(20), default='')
    ciudad = db.Column(db.String(100), default='')
    resolucion_dian = db.Column(db.String(100), default='')
    resolucion_fecha = db.Column(db.String(50), default='')
    rango_desde = db.Column(db.String(30), default='MRC-0001')
    rango_hasta = db.Column(db.String(30), default='MRC-9999')
    mensaje_ticket = db.Column(db.String(200), default='¡Gracias por su compra!')
    scale_mode = db.Column(db.String(10), default='manual')  # 'manual' or 'auto'
    printer_name = db.Column(db.String(200), default='')  # Saved thermal printer name
    auto_print = db.Column(db.Boolean, default=True)  # Auto-print receipt on sale
    auto_drawer = db.Column(db.Boolean, default=True)  # Auto-open cash drawer on cash sale
    
    # Theme visual personalization
    theme_color_primary = db.Column(db.String(20), default='default')
    theme_color_accent = db.Column(db.String(20), default='default')
    theme_color_background = db.Column(db.String(20), default='default')
    theme_font_family = db.Column(db.String(50), default='default')
    theme_font_size = db.Column(db.String(15), default='default')
    theme_btn_clear_color = db.Column(db.String(20), default='default')
    theme_btn_charge_color = db.Column(db.String(20), default='default')


class EmailVerification(db.Model):
    """Temporary email verification during registration."""
    __tablename__ = 'verificacion_email'
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), nullable=False)
    code = db.Column(db.String(10), nullable=False)
    store_name = db.Column(db.String(100), nullable=False)
    user_name = db.Column(db.String(100), nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    verified = db.Column(db.Boolean, default=False)
    attempts = db.Column(db.Integer, default=0)
    expires_at = db.Column(db.DateTime, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now)


@login_manager.user_loader
def load_user(user_id):
    if user_id.startswith('customer_'):
        cid = int(user_id.split('_')[1])
        return db.session.get(Customer, cid)
    else:
        return db.session.get(User, int(user_id))


def get_store_settings():
    """Get or create store settings singleton for the current store."""
    if not current_user.is_authenticated:
        return None
    
    settings = StoreSettings.query.filter_by(store_id=current_user.store_id).first()
    if not settings:
        settings = StoreSettings(store_id=current_user.store_id)
        db.session.add(settings)
        db.session.commit()
    return settings

def get_today_session():
    """Get the active cash session for the current calendar day (local time)."""
    if not current_user.is_authenticated:
        return None
        
    now = datetime.now()
    today_start = datetime(now.year, now.month, now.day)
    today_end = today_start + timedelta(days=1)
    
    effective_uid = get_effective_user_id()
    return CashSession.query.filter(
        CashSession.store_id == current_user.store_id,
        CashSession.user_id == effective_uid,
        CashSession.opened_at >= today_start,
        CashSession.opened_at < today_end
    ).first()


def generate_receipt_number():
    """Generate unique receipt number: MRC-YYYYMMDD-NNNN"""
    today = datetime.now().strftime('%Y%m%d')
    prefix = f"MRC-{today}-"
    
    last_sale = Sale.query.filter(
        Sale.store_id == current_user.store_id,
        Sale.receipt_number.like(f"{prefix}%")
    ).order_by(Sale.id.desc()).first()
    
    if last_sale:
        last_num = int(last_sale.receipt_number.split('-')[-1])
        new_num = last_num + 1
    else:
        new_num = 1
    
    return f"{prefix}{new_num:04d}"


# ============================================================
# EMAIL VERIFICATION HELPERS
# ============================================================

def generate_verification_code():
    """Generate a random 6-digit numeric code."""
    return f"{random.randint(100000, 999999)}"


def send_verification_email(email, code):
    """Send a verification code to the specified email address."""
    print("\n" + "="*50)
    print(f"CODIGO DE VERIFICACION PARA {email}: {code}")
    print("="*50 + "\n")
    
    try:
        # Fallback for local development or missing SMTP credentials
        if not app.config.get('MAIL_USERNAME'):
            print("⚠️ Envío de correo omitido: MAIL_USERNAME no está configurado.")
            return True
            
        msg = Message(
            subject=f'MercAPP — Tu código de verificación: {code}',
            recipients=[email]
        )
        msg.html = f"""
        <div style="font-family: Arial, sans-serif; max-width: 480px; margin: 0 auto; padding: 30px; background: #1A1F2E; color: #E8EAED; border-radius: 16px;">
            <div style="text-align: center; margin-bottom: 24px;">
                <h1 style="font-size: 1.8rem; margin: 8px 0 4px; background: linear-gradient(135deg, #2E7D32, #FFA726); -webkit-background-clip: text; -webkit-text-fill-color: transparent;">MercAPP</h1>
                <p style="color: #9AA0A6; font-size: 0.9rem;">Sistema de Supermercado</p>
            </div>
            <hr style="border: none; border-top: 1px solid #2D3344; margin: 20px 0;">
            <p style="font-size: 1rem; text-align: center;">Tu código de verificación es:</p>
            <div style="text-align: center; margin: 24px 0;">
                <span style="font-size: 2.5rem; font-weight: 900; letter-spacing: 12px; color: #FFA726; background: rgba(255,143,0,0.1); padding: 16px 32px; border-radius: 12px; border: 2px solid rgba(255,143,0,0.3);">{code}</span>
            </div>
            <p style="font-size: 0.9rem; color: #9AA0A6; text-align: center;">
                Este código expira en <strong style="color: #FFA726;">10 minutos</strong>.<br>
                Si no solicitaste este código, ignora este mensaje.
            </p>
            <hr style="border: none; border-top: 1px solid #2D3344; margin: 20px 0;">
            <p style="font-size: 0.75rem; color: #5F6368; text-align: center;">
                © MercAPP — Sistema POS para Supermercados
            </p>
        </div>
        """
        mail.send(msg)
        return True
    except Exception as e:
        error_msg = f"[{datetime.now()}] MAIL ERROR: {str(e)}\n"
        print(error_msg)
        try:
            with open(os.path.join(LOGS_DIR, 'mail_errors.log'), 'a', encoding='utf-8') as f:
                f.write(error_msg)
        except:
            pass
        return True


def send_invoice_email(email, sale, client, new_debt):
    """Send an HTML invoice/receipt for a credit (fiado) sale."""
    print("\n" + "="*50)
    print(f"ENVIANDO FACTURA FIADO PARA {email} (Cliente: {client.name})")
    print("="*50 + "\n")
    
    try:
        settings = StoreSettings.query.filter_by(store_id=sale.store_id).first()
        store_name = settings.store_name if settings else 'MercAPP'
        nit = settings.nit if settings else None
        direccion = settings.direccion if settings else None
        telefono = settings.telefono if settings else None
        
        # Build items rows
        items_html = ""
        for item in sale.items:
            product_name = item.product.name if item.product else 'Producto'
            
            # Format quantity/weight details
            if item.weight_grams and item.weight_unit:
                details = f"{format_weight(item.weight_grams, item.weight_unit)} x {format_cop(item.unit_price)} / {item.weight_unit}"
            elif item.quantity > 1:
                details = f"{item.quantity} x {format_cop(item.unit_price)}"
            else:
                details = ""
                
            items_html += f"""
            <tr style="border-bottom: 1px solid #2D3344;">
                <td style="padding: 10px 0; text-align: left; vertical-align: top;">
                    <div style="font-weight: bold; color: #E8EAED;">{product_name}</div>
                    <div style="font-size: 0.8rem; color: #9AA0A6;">{details}</div>
                </td>
                <td style="padding: 10px 0; text-align: right; font-weight: bold; color: #E8EAED; vertical-align: top;">
                    {format_cop(item.subtotal)}
                </td>
            </tr>
            """
            
        # Fallback for local development or missing SMTP credentials
        if not app.config.get('MAIL_USERNAME'):
            print("⚠️ Envío de correo omitido: MAIL_USERNAME no está configurado.")
            print(f"Factura: {sale.receipt_number}")
            print(f"Cliente: {client.name}")
            print(f"Total Venta: {format_cop(sale.total)}")
            print(f"Nuevo Saldo Deudor: {format_cop(new_debt)}")
            return True
            
        msg = Message(
            subject=f'{store_name} — Factura de Venta Fiada: {sale.receipt_number}',
            recipients=[email]
        )
        
        # Premium dark themed email layout matching MercAPP's branding
        msg.html = f"""
        <div style="font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; max-width: 600px; margin: 0 auto; padding: 30px; background: #1A1F2E; color: #E8EAED; border-radius: 16px; box-shadow: 0 4px 15px rgba(0,0,0,0.35);">
            <div style="text-align: center; margin-bottom: 24px;">
                <h1 style="font-size: 2.2rem; margin: 8px 0 4px; background: linear-gradient(135deg, #E53935, #FFA726); -webkit-background-clip: text; -webkit-text-fill-color: transparent; font-weight: 800; letter-spacing: 1px;">{store_name}</h1>
                <p style="color: #9AA0A6; font-size: 0.95rem; margin: 2px 0;">Comprobante de Venta Fiada (Crédito)</p>
            </div>
            
            <div style="background: rgba(255, 255, 255, 0.03); border: 1px solid #2D3344; padding: 16px; border-radius: 12px; margin-bottom: 20px; font-size: 0.9rem; line-height: 1.5;">
                <div style="display: flex; justify-content: space-between; border-bottom: 1px solid #2D3344; padding-bottom: 8px; margin-bottom: 8px;">
                    <span style="color: #9AA0A6;">Factura:</span>
                    <strong style="color: #FFA726;">{sale.receipt_number}</strong>
                </div>
                <div style="display: flex; justify-content: space-between; border-bottom: 1px solid #2D3344; padding-bottom: 8px; margin-bottom: 8px;">
                    <span style="color: #9AA0A6;">Fecha:</span>
                    <span style="color: #E8EAED;">{sale.sale_date.strftime('%d/%m/%Y %H:%M')}</span>
                </div>
                <div style="display: flex; justify-content: space-between; border-bottom: 1px solid #2D3344; padding-bottom: 8px; margin-bottom: 8px;">
                    <span style="color: #9AA0A6;">Cliente:</span>
                    <strong style="color: #E8EAED;">{client.name}</strong>
                </div>
                {f'<div style="display: flex; justify-content: space-between; border-bottom: 1px solid #2D3344; padding-bottom: 8px; margin-bottom: 8px;"><span style="color: #9AA0A6;">NIT:</span><span style="color: #E8EAED;">{nit}</span></div>' if nit and nit != "000.000.000-0" else ""}
                {f'<div style="display: flex; justify-content: space-between; border-bottom: 1px solid #2D3344; padding-bottom: 8px; margin-bottom: 8px;"><span style="color: #9AA0A6;">Dirección:</span><span style="color: #E8EAED;">{direccion}</span></div>' if direccion else ""}
                {f'<div style="display: flex; justify-content: space-between;"><span style="color: #9AA0A6;">Teléfono:</span><span style="color: #E8EAED;">{telefono}</span></div>' if telefono else ""}
            </div>

            <h3 style="font-size: 1.1rem; border-bottom: 2px solid #E53935; padding-bottom: 8px; margin-top: 24px; color: #FFA726;">Detalle de Compra</h3>
            <table style="width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 0.95rem;">
                <thead>
                    <tr style="border-bottom: 2px solid #2D3344; color: #9AA0A6; font-size: 0.85rem;">
                        <th style="padding-bottom: 8px; text-align: left;">PRODUCTO</th>
                        <th style="padding-bottom: 8px; text-align: right;">SUBTOTAL</th>
                    </tr>
                </thead>
                <tbody>
                    {items_html}
                </tbody>
            </table>

            <div style="margin-top: 24px; padding: 20px; background: rgba(229, 57, 53, 0.05); border: 2px solid rgba(229, 57, 53, 0.2); border-radius: 12px;">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px;">
                    <span style="font-size: 1rem; color: #9AA0A6; font-weight: bold;">TOTAL FIADO HOY:</span>
                    <span style="font-size: 1.6rem; font-weight: 900; color: #FFA726;">{format_cop(sale.total)}</span>
                </div>
                <div style="border-top: 1px dashed rgba(255,255,255,0.15); margin: 12px 0;"></div>
                <div style="display: flex; justify-content: space-between; align-items: center;">
                    <span style="font-size: 1rem; color: #E8EAED; font-weight: bold;">SALDO TOTAL DEUDOR:</span>
                    <span style="font-size: 1.8rem; font-weight: 900; color: #E53935;">{format_cop(new_debt)}</span>
                </div>
            </div>

            <div style="text-align: center; margin-top: 30px; font-size: 0.8rem; color: #5F6368; border-top: 1px solid #2D3344; padding-top: 20px;">
                <p style="margin: 4px 0;">Este correo es un comprobante de control interno de su saldo fiado.</p>
                <p style="margin: 4px 0; font-weight: bold; color: #9AA0A6;">© {store_name} — Desarrollado por MercAPP</p>
            </div>
        </div>
        """
        mail.send(msg)
        return True
    except Exception as e:
        error_msg = f"[{datetime.now()}] MAIL ERROR INVOICE: {str(e)}\n"
        print(error_msg)
        try:
            with open(os.path.join(LOGS_DIR, 'mail_errors.log'), 'a', encoding='utf-8') as f:
                f.write(error_msg)
        except:
            pass
        return False


# ============================================================
# VALIDATION HELPERS
# ============================================================

def validate_price(price_str):
    """Validate COP price: must be positive integer, no dots/commas, min 100, max 10,000,000"""
    if not price_str:
        return None, 'El precio es obligatorio.'
    
    price_str = str(price_str).strip()
    
    if '.' in price_str or ',' in price_str:
        return None, 'El precio debe ser un número entero sin puntos ni comas (ej: 3500).'
    
    if not price_str.isdigit():
        return None, 'El precio solo puede contener números.'
    
    price = int(price_str)
    
    if price < 100:
        return None, 'El precio mínimo es $100 COP.'
    
    if price > 10000000:
        return None, 'El precio máximo es $10.000.000 COP.'
    
    return price, None


def validate_product_data(name, price_str, category_id, barcode=None, stock_str=None, plu_code=None, product_id=None):
    """Validate all product fields. Returns (errors_list, cleaned_data_dict)."""
    errors = []
    data = {}
    
    # Name
    if not name or len(name.strip()) < 2:
        errors.append('El nombre del producto debe tener al menos 2 caracteres.')
    elif len(name.strip()) > 150:
        errors.append('El nombre del producto es demasiado largo (máx. 150 caracteres).')
    else:
        # Sanitize: only allow letters, numbers, spaces, and basic punctuation
        clean_name = name.strip()
        if re.search(r'[<>{}\\]', clean_name):
            errors.append('El nombre contiene caracteres no permitidos.')
        else:
            data['name'] = clean_name
    
    # Price
    price, price_err = validate_price(price_str)
    if price_err:
        errors.append(price_err)
    else:
        data['price'] = price
    
    # Category
    if not category_id:
        errors.append('Debes seleccionar una categoría.')
    else:
        cat = db.session.get(Category, int(category_id))
        if not cat:
            errors.append('La categoría seleccionada no existe.')
        else:
            data['category_id'] = int(category_id)
    
    # Barcode (optional)
    if barcode and barcode.strip():
        barcode = barcode.strip()
        if not re.match(r'^[0-9]{4,50}$', barcode):
            errors.append('El código de barras debe contener solo números (mín. 4 dígitos).')
        else:
            # Check uniqueness per store
            existing = Product.query.filter_by(store_id=current_user.store_id, barcode=barcode).first()
            if existing and (product_id is None or existing.id != int(product_id)):
                errors.append(f'Ya existe un producto con ese código de barras: {existing.name}')
            else:
                data['barcode'] = barcode
                data['has_barcode'] = True
    else:
        data['barcode'] = None
        data['has_barcode'] = False

    # PLU Code (optional)
    if plu_code and plu_code.strip():
        plu_code = plu_code.strip()
        if not re.match(r'^[0-9]{4,5}$', plu_code):
            errors.append('El código PLU debe contener entre 4 y 5 números.')
        else:
            # Check uniqueness per store for PLU
            existing = Product.query.filter_by(store_id=current_user.store_id, plu_code=plu_code).first()
            if existing and (product_id is None or existing.id != int(product_id)):
                errors.append(f'Ya existe un producto con ese código PLU: {existing.name}')
            else:
                data['plu_code'] = plu_code
    else:
        data['plu_code'] = None
        
    # Max quantity
    if stock_str and str(stock_str).strip():
        try:
            stock_val = int(stock_str)
            if stock_val < 0:
                errors.append('El stock no puede ser negativo.')
            else:
                data['stock'] = stock_val
        except (ValueError, TypeError):
            errors.append('El stock debe ser un número entero.')
    else:
        data['stock'] = None
    
    return errors, data


def validate_payment(payment_method, total, amount_received=None, card_last4=None, 
                     card_approval=None, transfer_bank=None, transfer_ref=None, transfer_name=None):
    """Validate payment fields. Returns (errors_list, cleaned_data_dict)."""
    errors = []
    data = {'payment_method': payment_method}
    
    if payment_method == 'efectivo':
        if not amount_received:
            errors.append('Debes ingresar el monto recibido.')
        else:
            amount_str = str(amount_received).strip()
            if '.' in amount_str or ',' in amount_str:
                errors.append('El monto debe ser un número entero sin puntos ni comas.')
            elif not amount_str.isdigit():
                errors.append('El monto recibido solo puede contener números.')
            else:
                amount = int(amount_str)
                if amount < total:
                    errors.append(f'El monto recibido (${amount:,}) es menor al total (${total:,}).'.replace(',', '.'))
                elif amount > 10000000:
                    errors.append('El monto recibido no puede superar $10.000.000.')
                else:
                    data['amount_received'] = amount
                    data['change_given'] = amount - total
                    data['payment_ref'] = None
    
    elif payment_method == 'tarjeta':
        data['amount_received'] = total
        data['change_given'] = 0
        ref_parts = []
        if card_last4 and card_last4.strip():
            ref_parts.append(f"****{card_last4.strip()}")
        if card_approval and card_approval.strip():
            ref_parts.append(f"Aprob:{card_approval.strip()}")
        data['payment_ref'] = ' '.join(ref_parts) if ref_parts else 'Pago con tarjeta'
    
    elif payment_method == 'transferencia':
        data['amount_received'] = total
        data['change_given'] = 0
        ref_parts = []
        if transfer_bank and transfer_bank.strip():
            ref_parts.append(transfer_bank.strip())
        if transfer_ref and transfer_ref.strip():
            ref_parts.append(f"#{transfer_ref.strip()}")
        if transfer_name and transfer_name.strip():
            ref_parts.append(f"({transfer_name.strip()})")
        data['payment_ref'] = ' '.join(ref_parts) if ref_parts else 'Pago por transferencia'
    
    else:
        errors.append('Método de pago no válido.')
    
    return errors, data


# ============================================================
# ROUTES - AUTH
# ============================================================

def admin_access_required(f):
    """Decorator to require re-authentication for sensitive administrative areas.
       DISABLED: Currently passes through directly to avoid slowing down the cashier.
       To re-enable, uncomment the session check below.
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        # if not session.get('admin_unlocked'):
        #     return redirect(url_for('verify_admin', next=request.url))
        return f(*args, **kwargs)
    return decorated_function


# ============================================================
# CASHIER MODE HELPERS (Session-based, no separate login)
# ============================================================

def is_cashier_mode():
    """Check if the current session is in cashier mode."""
    return session.get('cashier_mode', False)

def get_active_cashier():
    """Get the active cashier User object, or None."""
    cashier_id = session.get('active_cashier_id')
    if cashier_id:
        return db.session.get(User, cashier_id)
    return None

def get_effective_user_id():
    """Get the user ID for sales/sessions: cashier if active, else current_user."""
    if is_cashier_mode():
        cid = session.get('active_cashier_id')
        if cid:
            return cid
    return current_user.id


def admin_only(f):
    """Decorator to restrict access to admin users only.
    Also blocks access when in cashier mode."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_admin:
            flash('Acceso restringido a administradores.', 'error')
            return redirect(url_for('pos'))
        if is_cashier_mode():
            flash('Desactiva el modo cajero para acceder aquí.', 'error')
            return redirect(url_for('pos'))
        return f(*args, **kwargs)
    return decorated_function


@app.context_processor
def inject_cashier_mode():
    """Make cashier mode info, pending orders count and global settings available in all templates."""
    pending_orders_count = 0
    global_settings = None
    
    # Try to resolve store settings
    if current_user.is_authenticated:
        if isinstance(current_user, User):
            pending_orders_count = Order.query.filter_by(store_id=current_user.store_id, status='pendiente').count()
            global_settings = StoreSettings.query.filter_by(store_id=current_user.store_id).first()
        elif isinstance(current_user, Customer):
            store_id = session.get('selected_store_id') or (request.view_args.get('store_id') if request.view_args else None)
            if store_id:
                global_settings = StoreSettings.query.filter_by(store_id=store_id).first()
    else:
        # Check if store_id is in request URL view arguments (for unregistered users browsing catalog)
        store_id = request.view_args.get('store_id') if request.view_args and 'store_id' in request.view_args else None
        if store_id:
            global_settings = StoreSettings.query.filter_by(store_id=store_id).first()
            
    return {
        'cashier_mode': is_cashier_mode() if current_user.is_authenticated and isinstance(current_user, User) else False,
        'active_cashier_name': session.get('active_cashier_name', None),
        'active_cashier_id': session.get('active_cashier_id', None),
        'pending_orders_count': pending_orders_count,
        'global_settings': global_settings
    }


@app.route('/verify-admin', methods=['GET', 'POST'])
@login_required
def verify_admin():
    """Double-check password before entering sensitive areas."""
    next_url = request.args.get('next') or url_for('settings')
    
    if request.method == 'POST':
        password = request.form.get('password')
        if check_password_hash(current_user.password_hash, password):
            # Unlock administrative access for the current session
            session['admin_unlocked'] = True
            session.permanent = True
            return redirect(next_url)
        else:
            flash('Contraseña de seguridad incorrecta. Acceso denegado.', 'error')
            
    return render_template('verificar_admin.html', next=next_url)


@app.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('pos'))
    return redirect(url_for('login'))


@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('pos'))
    
    if request.method == 'POST':
        login_id = request.form.get('email', '').strip()
        password = request.form.get('password', '')
        
        # Find admin user by email
        user = User.query.filter_by(email=login_id.lower()).first()
        
        if user and user.is_admin and check_password_hash(user.password_hash, password):
            # Clear any leftover cashier mode from previous session
            session.pop('cashier_mode', None)
            session.pop('active_cashier_id', None)
            session.pop('active_cashier_name', None)
            login_user(user)
            return redirect(url_for('pos'))
        else:
            flash('Usuario o contraseña incorrectos.', 'error')
    
    stores = Store.query.all()
    return render_template('inicio_sesion.html', stores=stores)


@app.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('pos'))
        
    if request.method == 'POST':
        store_name = request.form.get('store_name', '').strip()
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        password_confirm = request.form.get('password_confirm', '')
        
        if not store_name or len(store_name) < 2:
            flash('El nombre de la tienda debe tener al menos 2 caracteres.', 'error')
            return render_template('registro.html')
            
        if not email or '@' not in email:
            flash('Ingresa un correo válido.', 'error')
            return render_template('registro.html')
        
        # Validate it looks like a real email
        if not re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', email):
            flash('Ingresa un correo electrónico válido.', 'error')
            return render_template('registro.html')
            
        if not password or len(password) < 6:
            flash('La contraseña debe tener al menos 6 caracteres.', 'error')
            return render_template('registro.html')
            
        if password != password_confirm:
            flash('Las contraseñas no coinciden.', 'error')
            return render_template('registro.html')
            
        existing_user = User.query.filter_by(email=email).first()
        if existing_user:
            flash('El correo ya está registrado.', 'error')
            return render_template('registro.html')
        
        # Generate verification code and send email
        code = generate_verification_code()
        
        # Delete any previous pending verifications for this email
        EmailVerification.query.filter_by(email=email, verified=False).delete()
        
        # Save verification record with registration data
        verification = EmailVerification(
            email=email,
            code=code,
            store_name=store_name,
            user_name=name,
            password_hash=generate_password_hash(password),
            expires_at=datetime.now() + timedelta(minutes=10)
        )
        db.session.add(verification)
        db.session.commit()
        
        # Send the email
        if send_verification_email(email, code):
            session['pending_verification_email'] = email
            flash('Se ha enviado un código de verificación a tu correo electrónico.', 'success')
            return redirect(url_for('verify_email'))
        else:
            flash('Error al enviar el correo de verificación. Verifica que el correo sea válido e intenta de nuevo.', 'error')
            return render_template('registro.html')
            
    return render_template('registro.html')


@app.route('/verify-email', methods=['GET', 'POST'])
def verify_email():
    if current_user.is_authenticated:
        return redirect(url_for('pos'))
    
    pending_email = session.get('pending_verification_email')
    if not pending_email:
        flash('No hay verificación pendiente. Regístrate primero.', 'error')
        return redirect(url_for('register'))
    
    # Get the pending verification
    verification = EmailVerification.query.filter_by(
        email=pending_email, verified=False
    ).order_by(EmailVerification.created_at.desc()).first()
    
    if not verification:
        session.pop('pending_verification_email', None)
        flash('Verificación no encontrada. Regístrate de nuevo.', 'error')
        return redirect(url_for('register'))
    
    # Check expiration
    expired = datetime.now() > verification.expires_at
    
    if request.method == 'POST':
        entered_code = request.form.get('code', '').strip()
        
        if expired:
            flash('El código ha expirado. Solicita uno nuevo.', 'error')
            return render_template('verificar_email.html', email=pending_email, expired=True)
        
        if verification.attempts >= 5:
            flash('Demasiados intentos fallidos. Solicita un nuevo código.', 'error')
            return render_template('verificar_email.html', email=pending_email, expired=True)
        
        if entered_code == verification.code:
            # Code is correct! Create the account
            verification.verified = True
            
            try:
                # 1. Create Store
                store = Store(name=verification.store_name)
                db.session.add(store)
                db.session.flush()
                
                # 2. Create Admin User
                user = User(
                    store_id=store.id,
                    name=verification.user_name,
                    email=verification.email,
                    password_hash=verification.password_hash,
                    is_admin=True
                )
                db.session.add(user)
                db.session.flush()
                
                # 3. Create Default StoreSettings
                settings_obj = StoreSettings(store_id=store.id, store_name=verification.store_name)
                db.session.add(settings_obj)
                
                # 4. Create Default Categories
                default_categories = [
                    ('Frescos', 'frescos', 'frescos.webp', [('Frutas y Verduras', 'frutas'), ('Carnicería', 'carniceria'), ('Quesos Frescos', 'quesos_frescos'), ('Panadería', 'panaderia')]),
                    ('Lácteos', 'lacteos', 'Lácteos.avif', [('Leche', 'leche'), ('Yogures', 'yogures'), ('Quesos', 'quesos'), ('Mantequillas', 'mantequillas')]),
                    ('Bebidas', 'bebidas', 'Bebidas.jpg', [('Gaseosas', 'gaseosas'), ('Jugos', 'jugos'), ('Bebidas Alcohólicas', 'alcoholicas')]),
                    ('Limpieza y Aseo', 'limpieza', 'limpieza_y_aseo.jfif', [('Detergentes', 'detergentes'), ('Desinfectantes', 'desinfectantes'), ('Aseo Personal', 'aseo_personal'), ('Aseo del Hogar', 'aseo_hogar')]),
                    ('Mascotas', 'mascotas', 'Mascotas.jfif', [('Comida para Perros', 'perros'), ('Comida para Gatos', 'gatos'), ('Accesorios', 'accesorios_mascotas')]),
                    ('Snacks', 'snacks', 'Snacks.jfif', [('Ponqués y Dulces', 'dulces'), ('Paquetes de Papas', 'papas'), ('Galletas', 'galletas')]),
                    ('Despensa', 'despensa', 'Despensa.jfif', [('Granos y Cereales', 'granos'), ('Enlatados', 'enlatados'), ('Aceites y Vinagres', 'aceites'), ('Condimentos y Salsas', 'condimentos'), ('Harinas y Repostería', 'harinas'), ('Pastas', 'pastas')]),
                    ('Farmacia', 'farmacia', 'Farmacia.jfif', [('Medicamentos', 'medicamentos'), ('Cuidado Personal', 'cuidado_personal'), ('Vitaminas y Suplementos', 'vitaminas'), ('Primeros Auxilios', 'primeros_auxilios')])
                ]
                for i, (cat_name, cat_slug, cat_img, subs) in enumerate(default_categories):
                    cat = Category(store_id=store.id, name=cat_name, slug=cat_slug, image=cat_img, display_order=i+1)
                    db.session.add(cat)
                    db.session.flush()
                    for j, (sub_name, sub_slug) in enumerate(subs):
                        sub = Subcategory(store_id=store.id, category_id=cat.id, name=sub_name, slug=sub_slug, display_order=j+1)
                        db.session.add(sub)
                        
                db.session.commit()
                
                session.pop('pending_verification_email', None)
                login_user(user)
                flash('¡Cuenta creada exitosamente! Bienvenido a MercAPP.', 'success')
                return redirect(url_for('pos'))
                
            except Exception as e:
                db.session.rollback()
                flash('Error al crear la cuenta, intenta de nuevo.', 'error')
                print(e)
        else:
            # Wrong code
            verification.attempts += 1
            db.session.commit()
            remaining = 5 - verification.attempts
            flash(f'Código incorrecto. Te quedan {remaining} intentos.', 'error')
    
    return render_template('verificar_email.html', email=pending_email, expired=expired)


@app.route('/resend-code', methods=['POST'])
def resend_code():
    pending_email = session.get('pending_verification_email')
    if not pending_email:
        flash('No hay verificación pendiente.', 'error')
        return redirect(url_for('register'))
    
    # Get the existing verification to retrieve registration data
    old_verification = EmailVerification.query.filter_by(
        email=pending_email
    ).order_by(EmailVerification.created_at.desc()).first()
    
    if not old_verification:
        flash('Verificación no encontrada. Regístrate de nuevo.', 'error')
        return redirect(url_for('register'))
    
    # Generate new code
    code = generate_verification_code()
    
    # Delete old unverified entries
    EmailVerification.query.filter_by(email=pending_email, verified=False).delete()
    
    # Create new verification with the same registration data
    verification = EmailVerification(
        email=pending_email,
        code=code,
        store_name=old_verification.store_name,
        user_name=old_verification.user_name,
        password_hash=old_verification.password_hash,
        expires_at=datetime.now() + timedelta(minutes=10)
    )
    db.session.add(verification)
    db.session.commit()
    
    if send_verification_email(pending_email, code):
        flash('Se ha enviado un nuevo código de verificación a tu correo.', 'success')
    else:
        flash('Error al reenviar el código. Intenta de nuevo.', 'error')
    
    return redirect(url_for('verify_email'))


@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))


@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if current_user.is_authenticated:
        return redirect(url_for('pos'))
    
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        user = User.query.filter_by(email=email).first()
        
        # We always say "if account exists, email was sent" for security/privacy
        if user:
            # Delete old active tokens for this user
            PasswordReset.query.filter_by(user_id=user.id, used=False).delete()
            
            # Create new token
            token = secrets.token_urlsafe(32)
            reset_record = PasswordReset(
                user_id=user.id,
                token=token,
                expires_at=datetime.now() + timedelta(hours=1)
            )
            db.session.add(reset_record)
            db.session.commit()
            
            # Send Email
            if send_reset_email(user, token):
                flash('Se ha enviado un enlace de recuperación a tu correo.', 'success')
            else:
                flash('Error al enviar el correo. Intenta de nuevo más tarde.', 'error')
        else:
            # Fake success to prevent user enumeration
            flash('Si existe una cuenta asociada a ese correo, recibirás un enlace en unos momentos.', 'success')
            
        return redirect(url_for('login'))
        
    return render_template('forgot_password.html')


@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    if current_user.is_authenticated:
        return redirect(url_for('pos'))
    
    reset_record = PasswordReset.query.filter_by(token=token, used=False).first()
    
    if not reset_record or datetime.now() > reset_record.expires_at:
        flash('El enlace de recuperación es inválido o ha expirado.', 'error')
        return redirect(url_for('forgot_password'))
    
    if request.method == 'POST':
        password = request.form.get('password')
        confirm = request.form.get('confirm_password')
        
        if not password or len(password) < 6:
            flash('La contraseña debe tener al menos 6 caracteres.', 'error')
            return render_template('reset_password.html', token=token)
        
        if password != confirm:
            flash('Las contraseñas no coinciden.', 'error')
            return render_template('reset_password.html', token=token)
        
        # Process reset
        user = reset_record.user
        user.password_hash = generate_password_hash(password)
        reset_record.used = True
        db.session.commit()
        
        flash('Tu contraseña ha sido actualizada exitosamente. Ya puedes iniciar sesión.', 'success')
        return redirect(url_for('login'))
        
    return render_template('reset_password.html', token=token)


def send_reset_email(user, token):
    """Send password reset link to user."""
    reset_url = url_for('reset_password', token=token, _external=True)
    
    # Also handle the case where it's running behind reverse proxy or generic domain
    if '127.0.0.1' in reset_url and os.getenv('RENDER_EXTERNAL_URL'):
        reset_url = reset_url.replace('http://127.0.0.1:5000', os.getenv('RENDER_EXTERNAL_URL'))

    print("\n" + "!"*50)
    print(f"LINK DE RECUPERACION PARA {user.email}:")
    print(reset_url)
    print("!"*50 + "\n")
    
    try:
        if not app.config.get('MAIL_USERNAME'):
            return True
            
        msg = Message(
            subject='MercAPP — Recuperación de Contraseña',
            recipients=[user.email]
        )
        msg.html = f"""
        <div style="font-family: Arial, sans-serif; max-width: 480px; margin: 0 auto; padding: 30px; background: #1A1F2E; color: #E8EAED; border-radius: 16px;">
            <div style="text-align: center; margin-bottom: 24px;">
                <h1 style="font-size: 1.8rem; margin: 8px 0 4px; color: #FFA726;">Recuperar Contraseña</h1>
                <p style="color: #9AA0A6; font-size: 0.9rem;">Hola, {user.name}</p>
            </div>
            <p style="font-size: 1rem; text-align: center; line-height: 1.5;">Has solicitado restablecer tu contraseña en MercAPP. Haz clic en el botón de abajo para continuar:</p>
            <div style="text-align: center; margin: 32px 0;">
                <a href="{reset_url}" style="background: #2E7D32; color: white; padding: 14px 28px; text-decoration: none; font-weight: bold; border-radius: 8px; box-shadow: 0 4px 10px rgba(0,0,0,0.3);">Restablecer Contraseña</a>
            </div>
            <p style="font-size: 0.85rem; color: #9AA0A6; text-align: center;">
                Este enlace expirará en <strong style="color: #FFA726;">1 hora</strong>.<br>
                Si no solicitaste esto, puedes ignorar este correo de forma segura.
            </p>
            <hr style="border: none; border-top: 1px solid #2D3344; margin: 20px 0;">
            <p style="font-size: 0.75rem; color: #5F6368; text-align: center;">© MercAPP</p>
        </div>
        """
        mail.send(msg)
        return True
    except Exception as e:
        print(f"MAIL ERROR: {e}")
        return False



# ============================================================
# ROUTES - POS (MAIN SCREEN)
# ============================================================

@app.route('/pos')
@login_required
def pos():
    # RE-LOCK SECURITY: Volver a la caja bloquea funciones administrativas
    session.pop('admin_unlocked', None)
    
    active_session = get_today_session()
    if not active_session:
        return redirect(url_for('session_open'))
        
    categories = Category.query.filter_by(store_id=current_user.store_id, visible_in_pos=True).order_by(Category.display_order).all()
    settings = get_store_settings()
    return render_template('caja.html', categories=categories, settings=settings, scale_mode=settings.scale_mode if settings else 'manual')


# ============================================================
# API ROUTES - POS OPERATIONS (JSON)
# ============================================================

@app.route('/api/product/scan/<barcode>')
@login_required
def api_scan_product(barcode):
    """Find product by barcode for scanner."""
    product = Product.query.filter_by(store_id=current_user.store_id, barcode=barcode, is_active=True).first()
    
    if not product:
        return jsonify({'success': False, 'message': 'Producto no encontrado con ese código de barras.'}), 404
    
    return jsonify({
        'success': True,
        'product': {
            'id': product.id,
            'name': product.name,
            'price': product.price,
            'price_formatted': format_cop(product.price),
            'barcode': product.barcode,
            'image': product.image,
            'stock': product.stock,
            'category': product.category.name if product.category else '',
            'sell_by_weight': product.sell_by_weight,
            'weight_unit': product.weight_unit
        }
    })


@app.route('/api/product/search')
@login_required
def api_search_product():
    """Search products by name."""
    query = request.args.get('q', '').strip()
    if len(query) < 2:
        return jsonify({'success': False, 'message': 'Ingresa al menos 2 caracteres.'}), 400
    
    products = Product.query.filter(
        Product.store_id == current_user.store_id,
        Product.name.ilike(f'%{query}%'),
        Product.is_active == True
    ).limit(20).all()
    
    return jsonify({
        'success': True,
        'products': [{
            'id': p.id,
            'name': p.name,
            'price': p.price,
            'price_formatted': format_cop(p.price),
            'barcode': p.barcode,
            'image': p.image,
            'stock': p.stock,
            'category': p.category.name if p.category else '',
            'sell_by_weight': p.sell_by_weight,
            'weight_unit': p.weight_unit
        } for p in products]
    })


@app.route('/api/product/smart-search')
@login_required
def api_smart_search():
    """Unified smart search: auto-detects barcode (pure digits 4+) vs product name."""
    query = request.args.get('q', '').strip()
    if len(query) < 2:
        return jsonify({'success': False, 'message': 'Ingresa al menos 2 caracteres.'}), 400
    
    is_barcode = bool(re.match(r'^\d{4,}$', query))
    
    def serialize_product(p):
        return {
            'id': p.id,
            'name': p.name,
            'price': p.price,
            'price_formatted': format_cop(p.price),
            'barcode': p.barcode,
            'image': p.image,
            'stock': p.stock,
            'category': p.category.name if p.category else '',
            'sell_by_weight': p.sell_by_weight,
            'weight_unit': p.weight_unit
        }
    
    if is_barcode:
        # Try exact barcode match first
        product = Product.query.filter_by(
            store_id=current_user.store_id, barcode=query, is_active=True
        ).first()
        
        if product:
            return jsonify({
                'success': True,
                'mode': 'barcode',
                'product': serialize_product(product),
                'products': [serialize_product(product)]
            })
        else:
            # No exact barcode match — try partial barcode match as fallback
            partial = Product.query.filter(
                Product.store_id == current_user.store_id,
                Product.barcode.ilike(f'%{query}%'),
                Product.is_active == True
            ).limit(10).all()
            
            if partial:
                return jsonify({
                    'success': True,
                    'mode': 'barcode_partial',
                    'products': [serialize_product(p) for p in partial]
                })
            
            return jsonify({
                'success': False,
                'mode': 'barcode',
                'message': f'No se encontró producto con código de barras "{query}".'
            }), 404
    else:
        # Search by name with improved relevance ranking
        query_lower = query.lower()
        query_words = query_lower.split()
        
        # Get all active products for this store
        all_products = Product.query.filter(
            Product.store_id == current_user.store_id,
            Product.is_active == True,
            db.or_(Product.barcode == None, Product.barcode != '__CUSTOM__')
        ).all()
        
        scored = []
        for p in all_products:
            name_lower = p.name.lower()
            score = 0
            
            # Exact full match = highest priority
            if name_lower == query_lower:
                score = 1000
            # Name starts with query
            elif name_lower.startswith(query_lower):
                score = 500
            # Query is contained in name
            elif query_lower in name_lower:
                score = 300
            else:
                # Check individual words
                matched_words = sum(1 for w in query_words if w in name_lower)
                if matched_words > 0:
                    score = 100 * matched_words
                else:
                    # Fuzzy: check if any query word is close to any product word
                    import difflib
                    product_words = name_lower.split()
                    for qw in query_words:
                        for pw in product_words:
                            ratio = difflib.SequenceMatcher(None, qw, pw).ratio()
                            if ratio >= 0.65:
                                score = max(score, int(ratio * 80))
            
            if score > 0:
                # Bonus: shorter names are usually more relevant
                score += max(0, 50 - len(p.name))
                # Bonus: popular products
                score += min((p.sale_count or 0), 30)
                scored.append((score, p))
        
        # Sort by score descending
        scored.sort(key=lambda x: -x[0])
        final_matches = [p for _, p in scored[:15]]
        
        return jsonify({
            'success': True,
            'mode': 'name',
            'products': [serialize_product(p) for p in final_matches]
        })

@app.route('/api/product/plu')
@login_required
def api_plu_search():
    """Lookup product by PLU code (used for label-printing scales)."""
    plu_code = request.args.get('code', '').strip()
    if not plu_code:
        return jsonify({'success': False, 'message': 'Código PLU no proporcionado.'}), 400
        
    product = Product.query.filter_by(
        store_id=current_user.store_id, plu_code=plu_code, is_active=True
    ).first()
    
    if product:
        return jsonify({
            'success': True,
            'product': {
                'id': product.id,
                'name': product.name,
                'price': product.price,
                'price_formatted': format_cop(product.price),
                'barcode': product.barcode,
                'image': product.image,
                'stock': product.stock,
                'sell_by_weight': product.sell_by_weight,
                'weight_unit': product.weight_unit,
                'plu_code': product.plu_code
            }
        })
    
    return jsonify({
        'success': False,
        'message': f'No se encontró producto con código PLU "{plu_code}".'
    }), 404


@app.route('/api/category/<int:category_id>/products')
@login_required
def api_category_products(category_id):
    """Get products by category (for manual selection in POS).
    Order: products WITHOUT barcode first, then WITH barcode, both alphabetically."""
    products = Product.query.filter_by(
        store_id=current_user.store_id, category_id=category_id, is_active=True
    ).order_by(
        db.case(
            (db.and_(Product.plu_code.isnot(None), Product.plu_code != ''), 2),
            (db.or_(Product.barcode.is_(None), Product.barcode == ''), 0),
            else_=1
        ),
        db.case(
            (db.or_(Product.barcode.is_(None), Product.barcode == ''), Product.sale_count),
            else_=0
        ).desc(),
        db.func.lower(Product.name)
    ).all()
    
    return jsonify({
        'success': True,
        'products': [{
            'id': p.id,
            'name': p.name,
            'price': p.price,
            'price_formatted': format_cop(p.price),
            'barcode': p.barcode,
            'image': p.image,
            'stock': p.stock,
            'has_barcode': p.has_barcode,
            'sell_by_weight': p.sell_by_weight,
            'weight_unit': p.weight_unit
        } for p in products]
    })


@app.route('/api/sale', methods=['POST'])
@login_required
def api_process_sale():
    """Process a complete sale."""
    try:
        data = request.get_json()
        
        if not data:
            return jsonify({'success': False, 'message': 'Datos inválidos.'}), 400
        
        items = data.get('items', [])
        payment = data.get('payment', {})
        
        # Validate items
        if not items:
            return jsonify({'success': False, 'message': 'El carrito está vacío.'}), 400
        
        # Calculate totals and validate products
        sale_items = []
        total = 0
        
        for item in items:
            if item.get('is_custom'):
                # Create a temporary one-off product for this sale
                custom_name = item.get('custom_name', 'Varios').strip()
                if not custom_name: custom_name = 'Varios'
                custom_price = int(item.get('custom_price', 0))
                if custom_price <= 0:
                    return jsonify({'success': False, 'message': 'Precio inválido para producto personalizado.'}), 400
                
                # Use the first category available
                fallback_cat = Category.query.filter_by(store_id=current_user.store_id).first()
                if not fallback_cat:
                    return jsonify({'success': False, 'message': 'Debe existir al menos una categoría para procesar ventas.'}), 400
                
                product = Product(
                    store_id=current_user.store_id,
                    name=f"Varios - {custom_name}" if custom_name != 'Varios' else 'Varios',
                    price=custom_price,
                    category_id=fallback_cat.id,
                    is_active=False,
                    barcode='__CUSTOM__'
                )
                db.session.add(product)
                db.session.flush() # Get ID
            else:
                product = db.session.get(Product, item.get('product_id'))
                if not product or product.store_id != current_user.store_id or not product.is_active:
                    return jsonify({'success': False, 'message': f'Producto no encontrado o inactivo.'}), 400
            
            if getattr(product, 'sell_by_weight', False) and not item.get('is_custom'):
                # Weight-based product
                weight_grams = item.get('weight_grams', 0)
                if not isinstance(weight_grams, int) or weight_grams < 10:
                    return jsonify({'success': False, 'message': f'Peso inválido para {product.name}. Mínimo 10g.'}), 400
                if weight_grams > 50000:  # Max 50kg
                    return jsonify({'success': False, 'message': f'El peso máximo para "{product.name}" es 50 kg.'}), 400
                
                # Calculate subtotal based on weight unit
                if product.weight_unit == 'lb':
                    subtotal = round_to_50(product.price * (weight_grams / 500.0))
                else:  # kg
                    subtotal = round_to_50(product.price * (weight_grams / 1000.0))
                
                total += subtotal
                sale_items.append({
                    'product': product,
                    'quantity': 1,
                    'unit_price': product.price,
                    'subtotal': subtotal,
                    'weight_grams': weight_grams,
                    'weight_unit': product.weight_unit
                })
            else:
                # Regular unit-based product
                quantity = item.get('quantity', 0)
                if not isinstance(quantity, int) or quantity < 1:
                    return jsonify({'success': False, 'message': f'Cantidad inválida para {product.name}.'}), 400
                
                # Stock validation (only for non-weight, non-custom products with stock defined)
                if not item.get('is_custom') and not product.sell_by_weight and product.stock is not None:
                    if product.stock <= 0:
                        return jsonify({'success': False, 'message': f'El producto "{product.name}" está agotado.'}), 400
                    if quantity > product.stock:
                        return jsonify({'success': False, 'message': f'Stock insuficiente para "{product.name}". Disponible: {product.stock}'}), 400
                
                subtotal = product.price * quantity
                total += subtotal
                
                sale_items.append({
                    'product': product,
                    'quantity': quantity,
                    'unit_price': product.price,
                    'subtotal': subtotal,
                    'weight_grams': None,
                    'weight_unit': None,
                    'is_custom': item.get('is_custom', False)
                })
        
        if total <= 0:
            return jsonify({'success': False, 'message': 'El total de la venta no puede ser $0.'}), 400
        
        # Validate payment
        payment_method = payment.get('method', '')
        pay_errors, pay_data = validate_payment(
            payment_method=payment_method,
            total=total,
            amount_received=payment.get('amount_received'),
            card_last4=payment.get('card_last4'),
            card_approval=payment.get('card_approval'),
            transfer_bank=payment.get('transfer_bank'),
            transfer_ref=payment.get('transfer_ref'),
            transfer_name=payment.get('transfer_name')
        )
        
        if pay_errors:
            return jsonify({'success': False, 'message': ' | '.join(pay_errors)}), 400
        
        # Get active cash session
        active_session = get_today_session()
        if not active_session:
            return jsonify({'success': False, 'message': 'No hay una base de caja para hoy. Abre caja primero.'}), 400

        # Create sale
        receipt_number = generate_receipt_number()
        
        sale = Sale(
            store_id=current_user.store_id,
            cash_session_id=active_session.id,
            receipt_number=receipt_number,
            user_id=get_effective_user_id(),
            subtotal=total,
            total=total,
            payment_method=pay_data['payment_method'],
            amount_received=pay_data['amount_received'],
            change_given=pay_data['change_given'],
            payment_ref=pay_data.get('payment_ref'),
            status='completada'
        )
        db.session.add(sale)
        db.session.flush()  # Get sale.id
        
        # Create sale items
        for si in sale_items:
            sale_item = SaleItem(
                sale_id=sale.id,
                product_id=si['product'].id,
                quantity=si['quantity'],
                unit_price=si['unit_price'],
                subtotal=si['subtotal'],
                weight_grams=si.get('weight_grams'),
                weight_unit=si.get('weight_unit')
            )
            db.session.add(sale_item)
        
        # Increment sale_count and decrement stock (skip for custom products)
        for si in sale_items:
            if si.get('is_custom'):
                continue
            prod = si['product']
            prod.sale_count = (prod.sale_count or 0) + si['quantity']
            
            # Decrement stock if applicable
            if not prod.sell_by_weight and prod.stock is not None:
                prod.stock -= si['quantity']
        
        # Link order if provided
        order_id = data.get('order_id')
        if order_id:
            order = db.session.get(Order, order_id)
            if order and order.store_id == current_user.store_id:
                order.sale_id = sale.id
                order.status = 'completado'
                
        db.session.commit()
        
        return jsonify({
            'success': True,
            'message': '¡Venta procesada exitosamente!',
            'sale': {
                'id': sale.id,
                'receipt_number': sale.receipt_number,
                'total': sale.total,
                'total_formatted': format_cop(sale.total),
                'change': sale.change_given,
                'change_formatted': format_cop(sale.change_given),
                'payment_method': sale.payment_method
            }
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'message': f'Error al procesar la venta: {str(e)}'}), 500


@app.route('/api/sale/<int:sale_id>/void', methods=['POST'])
@login_required
def api_void_sale(sale_id):
    """Void/cancel a sale."""
    data = request.get_json() or {}
    password = data.get('password', '')
    
    if not check_password_hash(current_user.password_hash, password):
        return jsonify({'success': False, 'message': 'Contraseña incorrecta.'}), 403
    
    sale = db.session.get(Sale, sale_id)
    if not sale or sale.store_id != current_user.store_id:
        return jsonify({'success': False, 'message': 'Venta no encontrada.'}), 404
    
    if sale.status == 'anulada':
        return jsonify({'success': False, 'message': 'Esta venta ya fue anulada.'}), 400
    
    sale.status = 'anulada'
    db.session.commit()
    
    return jsonify({'success': True, 'message': f'Venta {sale.receipt_number} anulada exitosamente.'})


# ============================================================
# ROUTES - PRODUCT MANAGEMENT
# ============================================================

@app.route('/products')
@login_required
@admin_only
@admin_access_required
def products():
    search = request.args.get('search', '').strip()
    category_filter = request.args.get('category', '')
    
    query = Product.query.filter(
        Product.store_id == current_user.store_id,
        db.or_(Product.barcode == None, Product.barcode != '__CUSTOM__')
    )
    
    if search:
        query = query.filter(
            db.or_(
                Product.name.ilike(f'%{search}%'),
                Product.barcode.ilike(f'%{search}%')
            )
        )
    
    if category_filter:
        query = query.filter_by(category_id=int(category_filter))
    
    products_list = query.order_by(
        db.case(
            (db.and_(Product.plu_code.isnot(None), Product.plu_code != ''), 2),
            (db.or_(Product.barcode.is_(None), Product.barcode == ''), 0),
            else_=1
        ),
        Product.category_id, 
        Product.name
    ).all()
    categories = Category.query.filter_by(store_id=current_user.store_id).order_by(Category.display_order).all()
    
    return render_template('productos.html', products=products_list, categories=categories,
                           search=search, category_filter=category_filter)


@app.route('/products/add', methods=['GET', 'POST'])
@login_required
@admin_only
@admin_access_required
def product_add():
    categories = Category.query.filter_by(store_id=current_user.store_id).order_by(Category.display_order).all()
    subcategories = Subcategory.query.filter_by(store_id=current_user.store_id).all()
    
    if request.method == 'POST':
        name = request.form.get('name', '')
        price = request.form.get('price', '')
        category_id = request.form.get('category_id', '')
        subcategory_id = request.form.get('subcategory_id', '') or None
        barcode = request.form.get('barcode', '')
        plu_code = request.form.get('plu_code', '')
        stock_str = request.form.get('stock', '')
        
        errors, data = validate_product_data(name, price, category_id, barcode, stock_str, plu_code)
        
        if errors:
            for err in errors:
                flash(err, 'error')
            return render_template('formulario_producto.html', categories=categories, 
                                   subcategories=subcategories, editing=False)
        
        # Handle image upload
        image_file = request.files.get('image')
        image_name = 'default_product.png'
        if image_file and image_file.filename:
            saved = save_product_image(image_file, data['name'])
            if saved:
                image_name = saved
        
        # Handle weight-based settings
        sell_by_weight = request.form.get('sell_by_weight') == 'on'
        weight_unit = request.form.get('weight_unit', 'kg')
        if weight_unit not in ('kg', 'lb'):
            weight_unit = 'kg'
        
        product = Product(
            store_id=current_user.store_id,
            name=data['name'],
            barcode=data.get('barcode'),
            price=data['price'],
            category_id=data['category_id'],
            subcategory_id=int(subcategory_id) if subcategory_id else None,
            image=image_name,
            has_barcode=data['has_barcode'],
            stock=data['stock'],
            sell_by_weight=sell_by_weight,
            weight_unit=weight_unit if sell_by_weight else 'kg',
            plu_code=data.get('plu_code')
        )
        
        try:
            db.session.add(product)
            db.session.commit()
            flash(f'Producto "{product.name}" agregado exitosamente.', 'success')
            return redirect(url_for('products'))
        except Exception as e:
            db.session.rollback()
            flash('Error al guardar el producto. Inténtalo de nuevo.', 'error')
    
    return render_template('formulario_producto.html', categories=categories, 
                           subcategories=subcategories, editing=False)


@app.route('/products/edit/<int:product_id>', methods=['GET', 'POST'])
@login_required
@admin_only
@admin_access_required
def product_edit(product_id):
    product = db.session.get(Product, product_id)
    if not product or product.store_id != current_user.store_id:
        flash('Producto no encontrado.', 'error')
        return redirect(url_for('products'))
    
    categories = Category.query.filter_by(store_id=current_user.store_id).order_by(Category.display_order).all()
    subcategories = Subcategory.query.filter_by(store_id=current_user.store_id).all()
    
    if request.method == 'POST':
        name = request.form.get('name', '')
        price = request.form.get('price', '')
        category_id = request.form.get('category_id', '')
        subcategory_id = request.form.get('subcategory_id', '') or None
        barcode = request.form.get('barcode', '')
        plu_code = request.form.get('plu_code', '')
        stock_str = request.form.get('stock', '')
        
        errors, data = validate_product_data(name, price, category_id, barcode, stock_str, plu_code, product_id)
        
        if errors:
            for err in errors:
                flash(err, 'error')
            return render_template('formulario_producto.html', categories=categories,
                                   subcategories=subcategories, editing=True, product=product)
        
        product.name = data['name']
        product.barcode = data.get('barcode')
        product.price = data['price']
        product.category_id = data['category_id']
        product.subcategory_id = int(subcategory_id) if subcategory_id else None
        product.has_barcode = data['has_barcode']
        product.stock = data['stock']
        
        # Handle weight-based settings
        product.sell_by_weight = request.form.get('sell_by_weight') == 'on'
        weight_unit = request.form.get('weight_unit', 'kg')
        product.weight_unit = weight_unit if weight_unit in ('kg', 'lb') else 'kg'
        product.plu_code = data.get('plu_code')
        
        # Handle image upload
        image_file = request.files.get('image')
        if image_file and image_file.filename:
            saved = save_product_image(image_file, data['name'])
            if saved:
                product.image = saved
        
        try:
            db.session.commit()
            flash(f'Producto "{product.name}" actualizado exitosamente.', 'success')
            return redirect(url_for('products'))
        except Exception:
            db.session.rollback()
            flash('Error al actualizar el producto.', 'error')
    
    return render_template('formulario_producto.html', categories=categories,
                           subcategories=subcategories, editing=True, product=product)


@app.route('/products/delete/<int:product_id>', methods=['POST'])
@login_required
@admin_only
@admin_access_required
def product_delete(product_id):
    product = db.session.get(Product, product_id)
    if not product or product.store_id != current_user.store_id:
        flash('Producto no encontrado.', 'error')
        return redirect(url_for('products'))
    
    # Check if product has sales - if so, only deactivate
    has_sales = SaleItem.query.filter_by(product_id=product_id).first()
    
    if has_sales:
        product.is_active = not product.is_active
        action = 'desactivado' if not product.is_active else 'reactivado'
    else:
        db.session.delete(product)
        action = 'eliminado'
    
    db.session.commit()
    flash(f'Producto "{product.name}" {action} exitosamente.', 'success')
    return redirect(url_for('products'))


@app.route('/products/export')
@login_required
@admin_only
@admin_access_required
def products_export():
    """Export all store products to CSV."""
    import io
    from flask import make_response

    categories_param = request.args.get('categories', '')
    query = Product.query.filter_by(store_id=current_user.store_id)
    
    if categories_param:
        try:
            cat_ids = [int(c.strip()) for c in categories_param.split(',') if c.strip()]
            if cat_ids:
                query = query.filter(Product.category_id.in_(cat_ids))
        except ValueError:
            pass
        
    products = query.order_by(Product.name).all()
    output = io.StringIO()
    # Add UTF-8 BOM for Excel compatibility
    output.write('\ufeff')
    writer = csv.writer(output, delimiter=';')
    
    # Headers
    writer.writerow([
        'Nombre', 'CodigoBarras', 'CodigoPLU', 'Precio', 'Categoria', 
        'VentaPorPeso', 'UnidadPeso', 'Stock'
    ])
    
    for p in products:
        writer.writerow([
            p.name,
            p.barcode if p.barcode else '',
            p.plu_code if p.plu_code else '',
            p.price,
            p.category.name if p.category else '',
            'si' if p.sell_by_weight else 'no',
            p.weight_unit,
            p.stock if p.stock is not None else ''
        ])
    
    response = make_response(output.getvalue())
    response.headers["Content-Disposition"] = f"attachment; filename=productos_mercapp_{datetime.now().strftime('%Y%m%d')}.csv"
    response.headers["Content-type"] = "text/csv"
    return response


@app.route('/products/import', methods=['POST'])
@login_required
@admin_only
@admin_access_required
def products_import():
    """Import products from CSV. Updates if barcode matches, else creates."""
    if 'file' not in request.files:
        flash('No se seleccionó ningún archivo.', 'error')
        return redirect(url_for('products'))
    
    file = request.files['file']
    if file.filename == '':
        flash('El archivo está vacío.', 'error')
        return redirect(url_for('products'))
    
    if not file.filename.endswith('.csv'):
        flash('Solo se permiten archivos .CSV', 'error')
        return redirect(url_for('products'))
    
    try:
        content = file.stream.read().decode("UTF8")
        # Handle BOM if present
        if content.startswith('\ufeff'):
            content = content[1:]
        
        stream = StringIO(content, newline=None)
        
        # Detect delimiter (try semicolon first as it's our new default)
        dialect = csv.Sniffer().sniff(content[:2048], delimiters=';,')
        reader = csv.DictReader(stream, dialect=dialect)
        
        # Validate critical headers
        required_headers = ['Nombre', 'Precio', 'Categoria']
        for h in required_headers:
            if h not in reader.fieldnames:
                flash(f'Formato inválido. El CSV debe tener la columna "{h}"', 'error')
                return redirect(url_for('products'))
        
        updated_count = 0
        created_count = 0
        
        for row in reader:
            name = (row.get('Nombre') or '').strip()
            if not name: continue
            
            barcode = (row.get('CodigoBarras') or '').strip() or None
            plu_code = (row.get('CodigoPLU') or '').strip() or None
            price_str = (row.get('Precio') or '').strip()
            cat_name = (row.get('Categoria') or '').strip()
            
            # Find or create Category
            category_id = None
            if cat_name:
                cat = Category.query.filter_by(store_id=current_user.store_id, name=cat_name).first()
                if not cat:
                    # Create new category automatically
                    slug = re.sub(r'[^a-z0-9]', '_', cat_name.lower())
                    max_order = db.session.query(db.func.max(Category.display_order)).filter_by(store_id=current_user.store_id).scalar() or 0
                    cat = Category(store_id=current_user.store_id, name=cat_name, slug=slug, display_order=max_order + 1)
                    db.session.add(cat)
                    db.session.flush()
                category_id = cat.id
            
            # Clean numeric data
            try:
                price = int(float(price_str))
            except: price = 0
            
            # Stock
            stock_val = None
            stock_str = row.get('Stock', '').strip()
            if stock_str:
                try:
                    stock_val = int(float(stock_str))
                except: pass
            
            sell_by_weight = (row.get('VentaPorPeso') or '').lower() == 'si'
            weight_unit = (row.get('UnidadPeso') or 'kg').lower()
            if weight_unit not in ('kg', 'lb'): weight_unit = 'kg'
            
            # Check for existing product by BARCODE (as requested by user)
            product = None
            if barcode:
                product = Product.query.filter_by(store_id=current_user.store_id, barcode=barcode).first()
            
            if product:
                # Update
                product.name = name
                product.price = price
                product.plu_code = plu_code
                product.category_id = category_id or product.category_id
                product.stock = stock_val
                product.sell_by_weight = sell_by_weight
                product.weight_unit = weight_unit
                updated_count += 1
            else:
                # Create
                new_p = Product(
                    store_id=current_user.store_id,
                    name=name,
                    barcode=barcode,
                    plu_code=plu_code,
                    price=price,
                    category_id=category_id,
                    stock=stock_val,
                    sell_by_weight=sell_by_weight,
                    weight_unit=weight_unit,
                    has_barcode=True if barcode else False,
                    is_active=True
                )
                db.session.add(new_p)
                created_count += 1
        
        db.session.commit()
        flash(f'¡Importación completada! Creados: {created_count}, Actualizados: {updated_count}', 'success')
        
    except Exception as e:
        db.session.rollback()
        flash(f'Error procesando el archivo: {str(e)}', 'error')
    
    return redirect(url_for('products'))


@app.route('/api/subcategories/<int:category_id>')
@login_required
def api_subcategories(category_id):
    """Get subcategories for a category (for dynamic dropdowns)."""
    subs = Subcategory.query.filter_by(store_id=current_user.store_id, category_id=category_id).order_by(Subcategory.display_order).all()
    return jsonify({
        'subcategories': [{'id': s.id, 'name': s.name} for s in subs]
    })


@app.route('/api/products/bulk-price', methods=['POST'])
@login_required
@admin_only
@admin_access_required
def api_bulk_price():
    """Update price for multiple products at once."""
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'message': 'Datos inválidos.'}), 400
        
        product_ids = data.get('product_ids', [])
        new_price_str = str(data.get('new_price', ''))
        
        if not product_ids or not isinstance(product_ids, list):
            return jsonify({'success': False, 'message': 'Debes seleccionar al menos un producto.'}), 400
        
        if len(product_ids) > 500:
            return jsonify({'success': False, 'message': 'Máximo 500 productos a la vez.'}), 400
        
        # Validate price
        price, price_err = validate_price(new_price_str)
        if price_err:
            return jsonify({'success': False, 'message': price_err}), 400
        
        # Update all selected products (only price, nothing else)
        updated = 0
        for pid in product_ids:
            try:
                pid = int(pid)
            except (ValueError, TypeError):
                continue
            product = db.session.get(Product, pid)
            if product and product.store_id == current_user.store_id:
                product.price = price
                updated += 1
        
        if updated == 0:
            return jsonify({'success': False, 'message': 'No se encontraron productos válidos para actualizar.'}), 400
        
        db.session.commit()
        
        return jsonify({
            'success': True,
            'message': f'Precio actualizado a {format_cop(price)} en {updated} producto{"s" if updated != 1 else ""}.',
            'updated_count': updated,
            'new_price': price,
            'new_price_formatted': format_cop(price)
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'message': f'Error: {str(e)}'}), 500


# ============================================================
# ROUTES - CATEGORIES
# ============================================================

@app.route('/categories')
@login_required
@admin_only
def categories():
    cats = Category.query.filter_by(store_id=current_user.store_id).order_by(Category.display_order).all()
    return render_template('categorias.html', categories=cats)

@app.route('/categories/add', methods=['GET', 'POST'])
@login_required
@admin_only
def category_add():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        description = request.form.get('description', '').strip()
        slug = re.sub(r'[^a-z0-9]', '_', name.lower())
        
        if not name:
            flash('El nombre es obligatorio', 'error')
            return render_template('formulario_categoria.html', editing=False)
            
        # Get next display_order
        max_order = db.session.query(db.func.max(Category.display_order)).filter_by(store_id=current_user.store_id).scalar() or 0
        new_order = max_order + 1
        
        cat = Category(
            store_id=current_user.store_id,
            name=name,
            slug=slug,
            description=description,
            display_order=new_order,
            image='default_product.png'
        )
        
        # Handle Image
        image_file = request.files.get('image')
        if image_file and image_file.filename:
            saved = save_category_image(image_file, name)
            if saved:
                cat.image = saved
                
        db.session.add(cat)
        db.session.commit()
        flash(f'Categoría "{name}" agregada exitosamente.', 'success')
        return redirect(url_for('categories'))
        
    return render_template('formulario_categoria.html', editing=False)

@app.route('/categories/edit/<int:category_id>', methods=['GET', 'POST'])
@login_required
@admin_only
@admin_access_required
def category_edit(category_id):
    cat = db.session.get(Category, category_id)
    if not cat or cat.store_id != current_user.store_id:
        flash('Categoría no encontrada.', 'error')
        return redirect(url_for('categories'))
        
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        description = request.form.get('description', '').strip()
        
        if not name:
            flash('El nombre es obligatorio', 'error')
            return render_template('formulario_categoria.html', editing=True, category=cat)
            
        cat.name = name
        cat.description = description
        
        image_file = request.files.get('image')
        if image_file and image_file.filename:
            saved = save_category_image(image_file, name)
            if saved:
                cat.image = saved
                
        db.session.commit()
        flash(f'Categoría "{name}" actualizada exitosamente.', 'success')
        return redirect(url_for('categories'))
        
    return render_template('formulario_categoria.html', editing=True, category=cat)

@app.route('/categories/delete/<int:category_id>', methods=['POST'])
@login_required
@admin_only
@admin_access_required
def category_delete(category_id):
    cat = db.session.get(Category, category_id)
    if not cat or cat.store_id != current_user.store_id:
        flash('Categoría no encontrada.', 'error')
        return redirect(url_for('categories'))
        
    has_products = Product.query.filter_by(category_id=category_id).first()
    if has_products:
        flash('No puedes eliminar una categoría que contiene productos.', 'error')
    else:
        # Delete subcategories first
        Subcategory.query.filter_by(category_id=category_id).delete()
        db.session.delete(cat)
        db.session.commit()
        flash(f'Categoría "{cat.name}" eliminada.', 'success')
        
    return redirect(url_for('categories'))

# ============================================================
# ROUTES - SALES HISTORY
# ============================================================

@app.route('/sales')
@login_required
@admin_only
@admin_access_required
def sales_history():
    page = request.args.get('page', 1, type=int)
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    method_filter = request.args.get('method', '')
    
    query = Sale.query.filter_by(store_id=current_user.store_id)
    
    if date_from:
        try:
            df = datetime.strptime(date_from, '%Y-%m-%d')
            query = query.filter(Sale.sale_date >= df)
        except ValueError:
            pass
    
    if date_to:
        try:
            dt = datetime.strptime(date_to, '%Y-%m-%d')
            dt = dt.replace(hour=23, minute=59, second=59)
            query = query.filter(Sale.sale_date <= dt)
        except ValueError:
            pass
    
    if method_filter:
        query = query.filter_by(payment_method=method_filter)
    
    # Summary stats
    all_filtered = query.all()
    total_ventas = sum(s.total for s in all_filtered if s.status == 'completada')
    count_ventas = sum(1 for s in all_filtered if s.status == 'completada')
    count_anuladas = sum(1 for s in all_filtered if s.status == 'anulada')
    
    sales = query.order_by(Sale.sale_date.desc()).paginate(page=page, per_page=20, error_out=False)
    
    return render_template('historial_ventas.html', sales=sales, 
                           total_ventas=total_ventas, count_ventas=count_ventas,
                           count_anuladas=count_anuladas,
                           date_from=date_from, date_to=date_to, method_filter=method_filter)


@app.route('/sales/<int:sale_id>')
@login_required
@admin_only
def sale_detail(sale_id):
    sale = db.session.get(Sale, sale_id)
    if not sale or sale.store_id != current_user.store_id:
        flash('Venta no encontrada.', 'error')
        return redirect(url_for('sales_history'))
    
    settings = get_store_settings()
    return render_template('detalle_venta.html', sale=sale, settings=settings)


@app.route('/sales/<int:sale_id>/receipt')
@login_required
def sale_receipt(sale_id):
    sale = db.session.get(Sale, sale_id)
    if not sale or sale.store_id != current_user.store_id:
        flash('Venta no encontrada.', 'error')
        return redirect(url_for('sales_history'))
    
    ghost = request.args.get('ghost', '0') == '1'
    settings = get_store_settings()
    return render_template('factura.html', sale=sale, settings=settings, ghost=ghost)


@app.route('/sales/export')
@login_required
@admin_only
@admin_access_required
def sales_export():
    """Export sales history as CSV file."""
    from flask import Response
    
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    
    query = Sale.query.filter_by(store_id=current_user.store_id, status='completada')
    
    if date_from:
        try:
            df = datetime.strptime(date_from, '%Y-%m-%d')
            query = query.filter(Sale.sale_date >= df)
        except ValueError:
            pass
    
    if date_to:
        try:
            dt = datetime.strptime(date_to, '%Y-%m-%d')
            dt = dt.replace(hour=23, minute=59, second=59)
            query = query.filter(Sale.sale_date <= dt)
        except ValueError:
            pass
    
    sales = query.order_by(Sale.sale_date.desc()).all()
    
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(['Factura', 'Fecha', 'Cajero', 'Producto', 'Cantidad', 'Precio Unit.', 'Subtotal', 'Total Venta', 'Metodo Pago', 'Recibido', 'Cambio'])
    
    for sale in sales:
        for item in sale.items:
            writer.writerow([
                sale.receipt_number,
                sale.sale_date.strftime('%Y-%m-%d %H:%M'),
                sale.cashier.name if sale.cashier else '',
                item.product.name if item.product else 'Producto eliminado',
                item.quantity if not item.weight_grams else f"{item.weight_grams/1000}kg",
                item.unit_price,
                item.subtotal,
                sale.total,
                sale.payment_method,
                sale.amount_received,
                sale.change_given
            ])
    
    output.seek(0)
    today = datetime.now().strftime('%Y%m%d')
    filename = f"ventas_mercapp_{today}.csv"
    
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename={filename}'}
    )


@app.route('/api/settings/printer', methods=['GET', 'POST'])
@login_required
def api_printer_settings():
    """Save/load printer config from database (persistent across updates)."""
    settings = get_store_settings()
    
    if request.method == 'POST':
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'message': 'Datos inválidos.'}), 400
        
        if 'printer_name' in data:
            settings.printer_name = data['printer_name'] or ''
        if 'auto_print' in data:
            settings.auto_print = bool(data['auto_print'])
        if 'auto_drawer' in data:
            settings.auto_drawer = bool(data['auto_drawer'])
        
        db.session.commit()
        return jsonify({'success': True, 'message': 'Configuración de impresora guardada.'})
    
    return jsonify({
        'success': True,
        'printer_name': settings.printer_name or '',
        'auto_print': settings.auto_print if settings.auto_print is not None else True,
        'auto_drawer': settings.auto_drawer if settings.auto_drawer is not None else True
    })


@app.route('/api/cleanup/custom-products', methods=['POST'])
@login_required
@admin_only
@admin_access_required
def api_cleanup_custom_products():
    """Delete orphaned custom products older than 30 days that have no sale references."""
    cutoff = datetime.now() - timedelta(days=30)
    
    # Find custom products older than 30 days
    old_custom = Product.query.filter(
        Product.store_id == current_user.store_id,
        Product.barcode == '__CUSTOM__',
        Product.created_at < cutoff
    ).all()
    
    deleted = 0
    for p in old_custom:
        # Only delete if no sale items reference it
        has_sales = SaleItem.query.filter_by(product_id=p.id).first()
        if not has_sales:
            db.session.delete(p)
            deleted += 1
    
    db.session.commit()
    return jsonify({'success': True, 'deleted': deleted, 'message': f'{deleted} productos temporales eliminados.'})

# ============================================================

@app.route('/settings')
@login_required
@admin_only
@admin_access_required
def settings():
    """Main Settings Hub (Products, Categories, Store Settings)."""
    license_record = AppLicense.query.first()
    days_left = 0
    if license_record:
        delta = license_record.expiration_date - datetime.now()
        days_left = max(0, delta.days)
    return render_template('config_hub.html', license_record=license_record, days_left=days_left)

@app.route('/settings/store', methods=['GET', 'POST'])
@login_required
@admin_only
@admin_access_required
def settings_store():
    """Store General and Fiscal Settings."""
    store = get_store_settings()
    
    if request.method == 'POST':
        store.store_name = request.form.get('store_name', 'MercAPP').strip()
        store.razon_social = request.form.get('razon_social', '').strip()
        store.nit = request.form.get('nit', '').strip()
        store.rut = request.form.get('rut', '').strip()
        store.regimen_tributario = request.form.get('regimen_tributario', '').strip()
        store.gran_contribuyente = request.form.get('gran_contribuyente', '').strip()
        store.agente_retencion = request.form.get('agente_retencion', '').strip()
        store.direccion = request.form.get('direccion', '').strip()
        store.telefono = request.form.get('telefono', '').strip()
        store.ciudad = request.form.get('ciudad', '').strip()
        store.resolucion_dian = request.form.get('resolucion_dian', '').strip()
        store.resolucion_fecha = request.form.get('resolucion_fecha', '').strip()
        store.rango_desde = request.form.get('rango_desde', '').strip()
        store.rango_hasta = request.form.get('rango_hasta', '').strip()
        store.mensaje_ticket = request.form.get('mensaje_ticket', '').strip()
        
        # Update user display name
        user_name = request.form.get('user_name', '').strip()
        if user_name and len(user_name) >= 2:
            current_user.name = user_name
        
        # Handle logo upload
        logo_file = request.files.get('logo')
        if logo_file and logo_file.filename and allowed_file(logo_file.filename):
            ext = logo_file.filename.rsplit('.', 1)[1].lower()
            logo_name = f"logo_store.{ext}"
            logo_path = os.path.join(app.static_folder, 'images', logo_name)
            img = Image.open(logo_file)
            img.thumbnail((300, 300))
            if img.mode in ('RGBA', 'P'):
                img = img.convert('RGB')
            img.save(logo_path, quality=90, optimize=True)
            store.logo = logo_name

        # Handle QR upload
        qr_file = request.files.get('qr_transferencia')
        if qr_file and qr_file.filename and allowed_file(qr_file.filename):
            ext = qr_file.filename.rsplit('.', 1)[1].lower()
            qr_name = f"qr_transferencia_{int(datetime.now().timestamp())}.{ext}"
            qr_path = os.path.join(app.static_folder, 'images', qr_name)
            img = Image.open(qr_file)
            img.thumbnail((400, 400)) # Larger for easier scanning
            if img.mode in ('RGBA', 'P'):
                img = img.convert('RGB')
            img.save(qr_path, quality=90, optimize=True)
            # Remove old QR to save space if needed (optional, keeping simple for now)
            store.qr_transferencia = qr_name
        
        # Theme visual settings
        store.theme_color_primary = request.form.get('theme_color_primary', 'default').strip()
        store.theme_color_accent = request.form.get('theme_color_accent', 'default').strip()
        store.theme_color_background = request.form.get('theme_color_background', 'default').strip()
        store.theme_font_family = request.form.get('theme_font_family', 'default').strip()
        store.theme_font_size = request.form.get('theme_font_size', 'default').strip()
        store.theme_btn_clear_color = request.form.get('theme_btn_clear_color', 'default').strip()
        store.theme_btn_charge_color = request.form.get('theme_btn_charge_color', 'default').strip()
        
        db.session.commit()
        flash('Configuración guardada exitosamente.', 'success')
        return redirect(url_for('settings_store'))
    
    return render_template('configuracion.html', store=store)


@app.route('/settings/hardware', methods=['GET', 'POST'])
@login_required
# Cashiers can access hardware settings
def settings_hardware():
    """Hardware configuration (scale mode, etc.)."""
    settings = get_store_settings()
    
    if request.method == 'POST':
        settings.scale_mode = request.form.get('scale_mode', 'manual')
        if settings.scale_mode not in ('manual', 'auto'):
            settings.scale_mode = 'manual'
        db.session.commit()
        flash('Configuración de hardware guardada.', 'success')
        return redirect(url_for('settings_hardware'))
    
    return render_template('hardware_config.html', settings=settings)


@app.route('/api/categories/toggle-visibility', methods=['POST'])
@login_required
@admin_only
def api_toggle_category_visibility():
    """Toggle category visibility in POS."""
    data = request.get_json()
    cat_id = data.get('category_id')
    cat = db.session.get(Category, cat_id)
    if not cat or cat.store_id != current_user.store_id:
        return jsonify({'success': False, 'message': 'Categoría no encontrada.'}), 404
    cat.visible_in_pos = not cat.visible_in_pos
    db.session.commit()
    return jsonify({'success': True, 'visible': cat.visible_in_pos})


@app.route('/api/categories/reorder', methods=['POST'])
@login_required
@admin_only
def api_reorder_categories():
    """Reorder categories by moving one up or down."""
    data = request.get_json()
    cat_id = data.get('category_id')
    direction = data.get('direction')  # 'up' or 'down'
    
    cats = Category.query.filter_by(store_id=current_user.store_id).order_by(Category.display_order).all()
    
    idx = next((i for i, c in enumerate(cats) if c.id == cat_id), None)
    if idx is None:
        return jsonify({'success': False, 'message': 'Categoría no encontrada.'}), 404
    
    if direction == 'up' and idx > 0:
        cats[idx].display_order, cats[idx-1].display_order = cats[idx-1].display_order, cats[idx].display_order
    elif direction == 'down' and idx < len(cats) - 1:
        cats[idx].display_order, cats[idx+1].display_order = cats[idx+1].display_order, cats[idx].display_order
    else:
        return jsonify({'success': False, 'message': 'No se puede mover más.'}), 400
    
    db.session.commit()
    return jsonify({'success': True})


# ============================================================
# ROUTES - CASH SESSIONS
# ============================================================

@app.route('/session/open', methods=['GET', 'POST'])
@login_required
def session_open():
    active_session = get_today_session()
    if active_session:
        return redirect(url_for('pos'))
        
    if request.method == 'POST':
        base_amount = request.form.get('base_amount', '0')
        try:
            base = int(base_amount)
            new_sess = CashSession(
                store_id=current_user.store_id,
                user_id=get_effective_user_id(),
                base_amount=base,
                expected_cash=base
            )
            db.session.add(new_sess)
            db.session.commit()
            return redirect(url_for('pos'))
        except ValueError:
            flash('Monto base inválido', 'error')
            
    return render_template('caja_apertura.html')

@app.route('/session/close', methods=['GET', 'POST'])
@login_required
def session_close():
    """Close today's session OR a specific session by ID."""
    session_id = request.args.get('session_id', type=int)
    
    if session_id:
        active_session = db.session.get(CashSession, session_id)
        if not active_session or active_session.store_id != current_user.store_id:
            flash('Sesión no encontrada.', 'error')
            return redirect(url_for('session_history'))
        if active_session.status == 'cerrada':
            flash('Esa sesión ya está cerrada.', 'error')
            return redirect(url_for('session_history'))
    else:
        active_session = get_today_session()
        if not active_session:
            # Try to find ANY open session for this store
            active_session = CashSession.query.filter_by(
                store_id=current_user.store_id, status='abierta'
            ).order_by(CashSession.opened_at.desc()).first()
        if not active_session:
            flash('No hay sesiones abiertas.', 'error')
            return redirect(url_for('pos'))
        
    # Calculate real-time totals from sales
    sales_in_session = Sale.query.filter_by(cash_session_id=active_session.id, status='completada').all()
    cash = sum(s.total for s in sales_in_session if s.payment_method == 'efectivo')
    card = sum(s.total for s in sales_in_session if s.payment_method == 'tarjeta')
    transfer = sum(s.total for s in sales_in_session if s.payment_method == 'transferencia')
    
    expected_cash = active_session.base_amount + cash
    
    if request.method == 'POST':
        actual = request.form.get('actual_cash', '0')
        try:
            actual = int(actual)
            active_session.cash_sales = cash
            active_session.card_sales = card
            active_session.transfer_sales = transfer
            active_session.expected_cash = expected_cash
            active_session.actual_cash = actual
            active_session.status = 'cerrada'
            active_session.closed_at = datetime.now()
            db.session.commit()
            flash(f'Caja cerrada. Diferencia: ${actual - expected_cash}', 'success')
            return redirect(url_for('session_history'))
        except ValueError:
            flash('Monto recuento inválido', 'error')
            
    return render_template('caja_cierre.html', expected_cash=expected_cash, base=active_session.base_amount, cash_sales=cash, card=card, transfer=transfer, active_session=active_session)


@app.route('/session/history')
@login_required
@admin_only
def session_history():
    sessions = CashSession.query.filter_by(store_id=current_user.store_id).order_by(CashSession.opened_at.desc()).all()
    return render_template('caja_historial.html', sessions=sessions)

@app.route('/session/<int:session_id>')
@login_required
@admin_only
def session_detail(session_id):
    session_obj = db.session.get(CashSession, session_id)
    if not session_obj or session_obj.store_id != current_user.store_id:
        flash('Sesión no encontrada.', 'error')
        return redirect(url_for('session_history'))
    
    # Sales for this specific session
    sales = Sale.query.filter_by(cash_session_id=session_id).order_by(Sale.sale_date.desc()).all()
    
    # Calculate real-time totals from actual sales (not from session columns which only update on close)
    completed_sales = [s for s in sales if s.status == 'completada']
    cash_total = sum(s.total for s in completed_sales if s.payment_method == 'efectivo')
    transfer_total = sum(s.total for s in completed_sales if s.payment_method == 'transferencia')
    card_total = sum(s.total for s in completed_sales if s.payment_method == 'tarjeta')
    expected_cash = session_obj.base_amount + cash_total
    
    return render_template('caja_detalle.html', session_obj=session_obj, sales=sales,
                           cash_total=cash_total, transfer_total=transfer_total,
                           card_total=card_total, expected_cash_live=expected_cash)


# ============================================================
# ROUTES - CREDIT / DEBTS (FIADOS)
# ============================================================

@app.route('/debts')
@login_required
@admin_only
@admin_access_required
def debts():
    """List all credit clients with their debt status."""
    search = request.args.get('search', '').strip()
    status_filter = request.args.get('status', '')
    
    query = CreditClient.query.filter_by(store_id=current_user.store_id, is_active=True)
    
    if search:
        query = query.filter(
            db.or_(
                CreditClient.name.ilike(f'%{search}%'),
                CreditClient.phone.ilike(f'%{search}%')
            )
        )
    
    clients = query.order_by(CreditClient.name).all()
    
    # Filter by status in Python (since it's a computed property)
    if status_filter == 'pendiente':
        clients = [c for c in clients if c.debt_status == 'pendiente']
    elif status_filter == 'pagado':
        clients = [c for c in clients if c.debt_status == 'pagado']
    
    # Summary stats
    total_debt = sum(c.total_debt for c in clients)
    pending_count = sum(1 for c in clients if c.debt_status == 'pendiente')
    
    return render_template('deudas.html', clients=clients, total_debt=total_debt,
                           pending_count=pending_count, search=search, status_filter=status_filter)


@app.route('/debts/new-client', methods=['GET', 'POST'])
@login_required
@admin_only
@admin_access_required
def debt_new_client():
    """Create a new credit client and redirect to their POS view."""
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        phone = request.form.get('phone', '').strip()
        
        if not name or len(name) < 2:
            flash('El nombre del cliente debe tener al menos 2 caracteres.', 'error')
            return redirect(url_for('debts'))
        
        client = CreditClient(
            store_id=current_user.store_id,
            name=name,
            phone=phone if phone else None
        )
        db.session.add(client)
        db.session.commit()
        
        flash(f'Cliente "{name}" creado exitosamente.', 'success')
        return redirect(url_for('debt_client_pos', client_id=client.id))
    
    return redirect(url_for('debts'))


@app.route('/debts/client/<int:client_id>')
@login_required
@admin_only
@admin_access_required
def debt_client_pos(client_id):
    """POS view for a credit client — identical to caja but with client info."""
    client = db.session.get(CreditClient, client_id)
    if not client or client.store_id != current_user.store_id:
        flash('Cliente no encontrado.', 'error')
        return redirect(url_for('debts'))
    
    active_session = get_today_session()
    if not active_session:
        flash('Debes abrir caja primero para realizar ventas fiadas.', 'error')
        return redirect(url_for('session_open'))
    
    categories = Category.query.filter_by(store_id=current_user.store_id, visible_in_pos=True).order_by(Category.display_order).all()
    settings = get_store_settings()
    
    # Get all credit sales for this client with their sale items
    # Eager load the sale relationship to avoid N+1 queries when accessing cs.sale
    credit_sales = CreditSale.query.options(joinedload(CreditSale.sale)).filter_by(client_id=client_id).order_by(CreditSale.created_at.desc()).all()
    payments = CreditPayment.query.filter_by(client_id=client_id).order_by(CreditPayment.payment_date.desc()).all()
    
    return render_template('deudas_caja.html', client=client, categories=categories, 
                           settings=settings, credit_sales=credit_sales, payments=payments)


@app.route('/api/credit-sale', methods=['POST'])
@login_required
def api_credit_sale():
    """Process a sale on credit (fiado) for a specific client."""
    try:
        data = request.get_json()
        
        if not data:
            return jsonify({'success': False, 'message': 'Datos inválidos.'}), 400
        
        client_id = data.get('client_id')
        items = data.get('items', [])
        send_email = data.get('send_email', False)
        email = data.get('email', '').strip()
        
        if not client_id:
            return jsonify({'success': False, 'message': 'Cliente no especificado.'}), 400
        
        client = db.session.get(CreditClient, client_id)
        if not client or client.store_id != current_user.store_id:
            return jsonify({'success': False, 'message': 'Cliente no encontrado.'}), 404
        
        if not items:
            return jsonify({'success': False, 'message': 'El carrito está vacío.'}), 400
        
        # Calculate totals and validate products (same as regular sale)
        sale_items = []
        total = 0
        
        for item in items:
            if item.get('is_custom'):
                custom_name = item.get('custom_name', 'Varios').strip()
                if not custom_name: custom_name = 'Varios'
                custom_price = int(item.get('custom_price', 0))
                if custom_price <= 0:
                    return jsonify({'success': False, 'message': 'Precio inválido para producto personalizado.'}), 400
                
                fallback_cat = Category.query.filter_by(store_id=current_user.store_id).first()
                product = Product(
                    store_id=current_user.store_id,
                    name=f"Varios - {custom_name}" if custom_name != 'Varios' else 'Varios',
                    price=custom_price,
                    category_id=fallback_cat.id,
                    is_active=False,
                    barcode='__CUSTOM__'
                )
                db.session.add(product)
                db.session.flush()
            else:
                product = db.session.get(Product, item.get('product_id'))
                if not product or product.store_id != current_user.store_id or not product.is_active:
                    return jsonify({'success': False, 'message': 'Producto no encontrado o inactivo.'}), 400
            
            if getattr(product, 'sell_by_weight', False) and not item.get('is_custom'):
                weight_grams = item.get('weight_grams', 0)
                if not isinstance(weight_grams, int) or weight_grams < 10:
                    return jsonify({'success': False, 'message': f'Peso inválido para {product.name}.'}), 400
                if weight_grams > 50000:
                    return jsonify({'success': False, 'message': f'Peso máximo 50kg para "{product.name}".'}), 400
                
                if product.weight_unit == 'lb':
                    subtotal = round_to_50(product.price * (weight_grams / 500.0))
                else:
                    subtotal = round_to_50(product.price * (weight_grams / 1000.0))
                
                total += subtotal
                sale_items.append({
                    'product': product, 'quantity': 1, 'unit_price': product.price,
                    'subtotal': subtotal, 'weight_grams': weight_grams, 'weight_unit': product.weight_unit
                })
            else:
                quantity = item.get('quantity', 0)
                if not isinstance(quantity, int) or quantity < 1:
                    return jsonify({'success': False, 'message': f'Cantidad inválida para {product.name}.'}), 400
                # Stock validation
                if not product.sell_by_weight and product.stock is not None:
                    if product.stock <= 0:
                        return jsonify({'success': False, 'message': f'El producto "{product.name}" está agotado.'}), 400
                    if quantity > product.stock:
                        return jsonify({'success': False, 'message': f'Stock insuficiente para "{product.name}". Disponible: {product.stock}'}), 400
                
                subtotal = product.price * quantity
                total += subtotal
                sale_items.append({
                    'product': product, 'quantity': quantity, 'unit_price': product.price,
                    'subtotal': subtotal, 'weight_grams': None, 'weight_unit': None
                })
        
        if total <= 0:
            return jsonify({'success': False, 'message': 'El total no puede ser $0.'}), 400
        
        # Get active session
        active_session = get_today_session()
        if not active_session:
            return jsonify({'success': False, 'message': 'No hay caja abierta.'}), 400
        
        # Create the sale as 'fiado'
        receipt_number = generate_receipt_number()
        
        sale = Sale(
            store_id=current_user.store_id,
            cash_session_id=active_session.id,
            credit_client_id=client_id,
            receipt_number=receipt_number,
            user_id=get_effective_user_id(),
            subtotal=total,
            total=total,
            payment_method='fiado',
            amount_received=0,
            change_given=0,
            payment_ref=f'Fiado: {client.name}',
            status='completada'
        )
        db.session.add(sale)
        db.session.flush()
        
        # Create sale items
        for si in sale_items:
            sale_item = SaleItem(
                sale_id=sale.id,
                product_id=si['product'].id,
                quantity=si['quantity'],
                unit_price=si['unit_price'],
                subtotal=si['subtotal'],
                weight_grams=si.get('weight_grams'),
                weight_unit=si.get('weight_unit')
            )
            db.session.add(sale_item)
        
        # Increment sale_count and decrement stock (skip for custom products)
        for si in sale_items:
            if si.get('is_custom'):
                continue
            prod = si['product']
            prod.sale_count = (prod.sale_count or 0) + si['quantity']
            
            # Decrement stock if applicable
            if not prod.sell_by_weight and prod.stock is not None:
                prod.stock -= si['quantity']
        
        # Create credit sale record
        credit_sale = CreditSale(
            client_id=client_id,
            sale_id=sale.id,
            amount=total,
            balance=total,
            status='pendiente'
        )
        db.session.add(credit_sale)
        
        # Link order if provided
        order_id = data.get('order_id')
        if order_id:
            order = db.session.get(Order, order_id)
            if order and order.store_id == current_user.store_id:
                order.sale_id = sale.id
                order.status = 'completado'
                
        db.session.commit()
        
        # Send invoice email if requested
        if send_email and email:
            try:
                send_invoice_email(email, sale, client, client.total_debt)
            except Exception as mail_err:
                print(f"Non-blocking mail error: {mail_err}")
        
        return jsonify({
            'success': True,
            'message': f'Venta fiada registrada para {client.name}',
            'sale': {
                'id': sale.id,
                'receipt_number': sale.receipt_number,
                'total': sale.total,
                'total_formatted': format_cop(sale.total),
                'client_name': client.name,
                'new_total_debt': client.total_debt
            }
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'message': f'Error: {str(e)}'}), 500


@app.route('/api/credit-payment', methods=['POST'])
@login_required
def api_credit_payment():
    """Record a payment against a client's credit balance."""
    try:
        data = request.get_json()
        
        if not data:
            return jsonify({'success': False, 'message': 'Datos inválidos.'}), 400
        
        client_id = data.get('client_id')
        amount = data.get('amount', 0)
        payment_method = data.get('payment_method', 'efectivo')
        notes = data.get('notes', '')
        
        if not client_id:
            return jsonify({'success': False, 'message': 'Cliente no especificado.'}), 400
        
        client = db.session.get(CreditClient, client_id)
        if not client or client.store_id != current_user.store_id:
            return jsonify({'success': False, 'message': 'Cliente no encontrado.'}), 404
        
        if not isinstance(amount, int) or amount < 100:
            return jsonify({'success': False, 'message': 'El monto mínimo de pago es $100.'}), 400
        
        if amount > client.total_debt:
            return jsonify({'success': False, 'message': f'El monto excede la deuda total ({format_cop(client.total_debt)}).'}), 400
        
        # Record the payment
        payment = CreditPayment(
            client_id=client_id,
            amount=amount,
            payment_method=payment_method,
            notes=notes
        )
        db.session.add(payment)
        
        # Apply payment to oldest unpaid credit sales first (FIFO)
        remaining = amount
        pending_sales = CreditSale.query.filter_by(
            client_id=client_id, status='pendiente'
        ).order_by(CreditSale.created_at.asc()).all()
        
        for cs in pending_sales:
            if remaining <= 0:
                break
            if cs.balance <= remaining:
                remaining -= cs.balance
                cs.balance = 0
                cs.status = 'pagado'
            else:
                cs.balance -= remaining
                remaining = 0
        
        db.session.commit()
        
        return jsonify({
            'success': True,
            'message': f'Pago de {format_cop(amount)} registrado exitosamente.',
            'new_total_debt': client.total_debt,
            'new_total_debt_formatted': format_cop(client.total_debt),
            'debt_status': client.debt_status
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'message': f'Error: {str(e)}'}), 500


@app.route('/debts/client/<int:client_id>/invoice')
@login_required
@admin_only
@admin_access_required
def debt_client_invoice(client_id):
    """Print a complete invoice for all credit purchases of a client."""
    client = db.session.get(CreditClient, client_id)
    if not client or client.store_id != current_user.store_id:
        flash('Cliente no encontrado.', 'error')
        return redirect(url_for('debts'))
    
    settings = get_store_settings()
    # Separate pending vs paid credit sales
    all_credit_sales = CreditSale.query.options(joinedload(CreditSale.sale).joinedload(Sale.items)).filter_by(client_id=client_id).order_by(CreditSale.created_at.asc()).all()
    pending_sales = [cs for cs in all_credit_sales if cs.status == 'pendiente']
    paid_sales = [cs for cs in all_credit_sales if cs.status == 'pagado']
    payments = CreditPayment.query.filter_by(client_id=client_id).order_by(CreditPayment.payment_date.asc()).all()
    
    return render_template('deudas_factura.html', client=client, settings=settings,
                           pending_sales=pending_sales, paid_sales=paid_sales,
                           credit_sales=all_credit_sales, payments=payments,
                           now=datetime.now())



# ====================================================================
# ROUTES - CASHIER MANAGEMENT
# ====================================================================

@app.route('/cashiers')
@login_required
@admin_only
def cashiers():
    """List all cashiers for the current store."""
    store_cashiers = User.query.filter_by(store_id=current_user.store_id, is_admin=False).all()
    return render_template('cajeros.html', cashiers=store_cashiers)


@app.route('/cashiers/activate/<int:cashier_id>', methods=['POST'])
@login_required
@admin_only
def cashier_activate(cashier_id):
    """Activate cashier mode for a specific cashier."""
    cashier = User.query.filter_by(id=cashier_id, store_id=current_user.store_id, is_admin=False).first_or_404()
    if not cashier.is_active_cashier:
        return jsonify({'success': False, 'message': 'Este cajero está desactivado.'}), 400
    
    session['cashier_mode'] = True
    session['active_cashier_id'] = cashier.id
    session['active_cashier_name'] = cashier.name
    
    return jsonify({'success': True, 'message': f'Modo cajero activado para {cashier.name}'})


@app.route('/cashiers/deactivate', methods=['POST'])
@login_required
def cashier_deactivate():
    """Deactivate cashier mode and return to admin mode."""
    session.pop('cashier_mode', None)
    session.pop('active_cashier_id', None)
    session.pop('active_cashier_name', None)
    return jsonify({'success': True, 'message': 'Modo cajero desactivado'})


@app.route('/api/verify-admin-pin', methods=['POST'])
@login_required
def api_verify_admin_pin():
    """Verify admin password to unlock admin mode from cashier mode."""
    data = request.get_json()
    password = data.get('password', '')
    
    if current_user.is_admin and check_password_hash(current_user.password_hash, password):
        return jsonify({'success': True})
    
    return jsonify({'success': False, 'message': 'Contraseña incorrecta'})


@app.route('/cashiers/add', methods=['POST'])
@login_required
@admin_only
def cashier_add():
    """Create a new cashier for the current store."""
    username = request.form.get('username', '').strip()
    password = request.form.get('password', '').strip()
    
    if not username or not password:
        flash('Nombre y contraseña son obligatorios.', 'error')
        return redirect(url_for('cashiers'))
    
    if len(password) < 4:
        flash('La contraseña debe tener al menos 4 caracteres.', 'error')
        return redirect(url_for('cashiers'))
    
    # Check if username already exists in this store
    existing = User.query.filter_by(store_id=current_user.store_id, username=username).first()
    if existing:
        flash(f'Ya existe un cajero con el nombre "{username}".', 'error')
        return redirect(url_for('cashiers'))
    
    cashier = User(
        store_id=current_user.store_id,
        name=username,
        username=username,
        email=f"cashier_{username.lower().replace(' ', '_')}_{current_user.store_id}@mercapp.local",
        is_admin=False,
        is_active_cashier=True
    )
    cashier.set_password(password)
    db.session.add(cashier)
    db.session.commit()
    
    flash(f'Cajero "{username}" creado exitosamente.', 'success')
    return redirect(url_for('cashiers'))


@app.route('/cashiers/<int:cashier_id>/edit', methods=['POST'])
@login_required
@admin_only
def cashier_edit(cashier_id):
    """Edit a cashier's name or password."""
    cashier = db.session.get(User, cashier_id)
    if not cashier or cashier.store_id != current_user.store_id or cashier.is_admin:
        flash('Cajero no encontrado.', 'error')
        return redirect(url_for('cashiers'))
    
    new_name = request.form.get('username', '').strip()
    new_password = request.form.get('password', '').strip()
    
    if new_name and new_name != cashier.username:
        existing = User.query.filter_by(store_id=current_user.store_id, username=new_name).first()
        if existing and existing.id != cashier.id:
            flash(f'Ya existe un cajero con el nombre "{new_name}".', 'error')
            return redirect(url_for('cashiers'))
        cashier.username = new_name
        cashier.name = new_name
    
    if new_password:
        if len(new_password) < 4:
            flash('La contraseña debe tener al menos 4 caracteres.', 'error')
            return redirect(url_for('cashiers'))
        cashier.set_password(new_password)
    
    db.session.commit()
    flash(f'Cajero "{cashier.username}" actualizado.', 'success')
    return redirect(url_for('cashiers'))


@app.route('/cashiers/<int:cashier_id>/toggle', methods=['POST'])
@login_required
@admin_only
def cashier_toggle(cashier_id):
    """Toggle a cashier's active status."""
    cashier = db.session.get(User, cashier_id)
    if not cashier or cashier.store_id != current_user.store_id or cashier.is_admin:
        flash('Cajero no encontrado.', 'error')
        return redirect(url_for('cashiers'))
    
    cashier.is_active_cashier = not cashier.is_active_cashier
    db.session.commit()
    
    status = 'activado' if cashier.is_active_cashier else 'desactivado'
    flash(f'Cajero "{cashier.username}" {status}.', 'success')
    return redirect(url_for('cashiers'))


@app.route('/cashiers/<int:cashier_id>/delete', methods=['POST'])
@login_required
@admin_only
def cashier_delete(cashier_id):
    """Delete a cashier (only if they have no sales)."""
    cashier = db.session.get(User, cashier_id)
    if not cashier or cashier.store_id != current_user.store_id or cashier.is_admin:
        flash('Cajero no encontrado.', 'error')
        return redirect(url_for('cashiers'))
    
    # Check if cashier has any sales
    sale_count = Sale.query.filter_by(user_id=cashier.id).count()
    if sale_count > 0:
        flash(f'No se puede eliminar a "{cashier.username}" porque tiene {sale_count} ventas registradas. Puedes desactivarlo en su lugar.', 'error')
        return redirect(url_for('cashiers'))
    
    db.session.delete(cashier)
    db.session.commit()
    flash(f'Cajero "{cashier.username}" eliminado.', 'success')
    return redirect(url_for('cashiers'))


@app.route('/cashiers/sales')
@login_required
@admin_only
def cashier_sales():
    """View sales history by cashier, organized by day."""
    from datetime import date as date_cls
    
    selected_date = request.args.get('date')
    selected_cashier = request.args.get('cashier_id', type=int)
    
    if selected_date:
        try:
            view_date = datetime.strptime(selected_date, '%Y-%m-%d').date()
        except ValueError:
            view_date = date_cls.today()
    else:
        view_date = date_cls.today()
    
    # Get all cashiers for this store
    store_cashiers = User.query.filter_by(store_id=current_user.store_id, is_admin=False).all()
    
    # Build sales data per cashier for the selected date
    cashier_data = []
    for c in store_cashiers:
        day_start = datetime.combine(view_date, datetime.min.time())
        day_end = datetime.combine(view_date, datetime.max.time())
        
        sales = Sale.query.filter(
            Sale.user_id == c.id,
            Sale.sale_date >= day_start,
            Sale.sale_date <= day_end,
            Sale.status == 'completada'
        ).order_by(Sale.sale_date.desc()).all()
        
        total = sum(s.total for s in sales)
        
        # Get session info
        cash_session = CashSession.query.filter(
            CashSession.user_id == c.id,
            CashSession.opened_at >= day_start,
            CashSession.opened_at <= day_end
        ).first()
        
        cashier_data.append({
            'cashier': c,
            'sales': sales,
            'total': total,
            'sale_count': len(sales),
            'session': cash_session
        })
    
    return render_template('cajeros_ventas.html',
                          cashier_data=cashier_data,
                          view_date=view_date,
                          selected_cashier=selected_cashier,
                          cashiers=store_cashiers)


with app.app_context():
    db.create_all()
    
    # Auto-migrate: add new columns to existing tables (safe for existing data)
    from sqlalchemy import text, inspect
    try:
        inspector = inspect(db.engine)
        
        def _col_exists(table, column):
            if not inspector.has_table(table):
                return False
            columns = [c['name'] for c in inspector.get_columns(table)]
            return column in columns
        
        with db.engine.begin() as conn:
            if not _col_exists('app_license', 'last_time_checked'):
                conn.execute(text("ALTER TABLE app_license ADD COLUMN last_time_checked DATETIME NULL"))
            
            if not _col_exists('producto', 'stock'):
                conn.execute(text("ALTER TABLE producto ADD COLUMN stock INTEGER"))
            
            if not _col_exists('configuracion_tienda', 'scale_mode'):
                conn.execute(text("ALTER TABLE configuracion_tienda ADD COLUMN scale_mode VARCHAR(10) DEFAULT 'manual'"))
            
            if not _col_exists('categoria', 'visible_in_pos'):
                conn.execute(text("ALTER TABLE categoria ADD COLUMN visible_in_pos BOOLEAN DEFAULT 1"))
            
            if not _col_exists('producto', 'sale_count'):
                conn.execute(text("ALTER TABLE producto ADD COLUMN sale_count INTEGER DEFAULT 0"))
            
            if not _col_exists('producto', 'plu_code'):
                conn.execute(text("ALTER TABLE producto ADD COLUMN plu_code VARCHAR(10) NULL"))
            
            # Cashier system columns
            if not _col_exists('usuario', 'username'):
                conn.execute(text("ALTER TABLE usuario ADD COLUMN username VARCHAR(50)"))
            
            if not _col_exists('usuario', 'is_active_cashier'):
                conn.execute(text("ALTER TABLE usuario ADD COLUMN is_active_cashier BOOLEAN DEFAULT 1"))
            
            # Styling settings columns
            if not _col_exists('configuracion_tienda', 'theme_color_primary'):
                conn.execute(text("ALTER TABLE configuracion_tienda ADD COLUMN theme_color_primary VARCHAR(20) DEFAULT 'default'"))
            if not _col_exists('configuracion_tienda', 'theme_color_accent'):
                conn.execute(text("ALTER TABLE configuracion_tienda ADD COLUMN theme_color_accent VARCHAR(20) DEFAULT 'default'"))
            if not _col_exists('configuracion_tienda', 'theme_color_background'):
                conn.execute(text("ALTER TABLE configuracion_tienda ADD COLUMN theme_color_background VARCHAR(20) DEFAULT 'default'"))
            if not _col_exists('configuracion_tienda', 'theme_font_family'):
                conn.execute(text("ALTER TABLE configuracion_tienda ADD COLUMN theme_font_family VARCHAR(50) DEFAULT 'default'"))
            if not _col_exists('configuracion_tienda', 'theme_font_size'):
                conn.execute(text("ALTER TABLE configuracion_tienda ADD COLUMN theme_font_size VARCHAR(15) DEFAULT 'default'"))
            if not _col_exists('configuracion_tienda', 'theme_btn_clear_color'):
                conn.execute(text("ALTER TABLE configuracion_tienda ADD COLUMN theme_btn_clear_color VARCHAR(20) DEFAULT 'default'"))
            if not _col_exists('configuracion_tienda', 'theme_btn_charge_color'):
                conn.execute(text("ALTER TABLE configuracion_tienda ADD COLUMN theme_btn_charge_color VARCHAR(20) DEFAULT 'default'"))
    except Exception as _e:
        print(f"Auto-migration note: {_e}")

    # Initialize License if missing (lock immediately on first run)
    if not AppLicense.query.first():
        initial_license = AppLicense(expiration_date=datetime(2000, 1, 1), last_time_checked=datetime.now())
        db.session.add(initial_license)
        db.session.commit()

# ============================================================
# LICENSING SYSTEM
# ============================================================
@app.before_request
def check_license():
    # Allow static files and the license endpoint itself
    if request.endpoint in ['static', 'license', 'internal_error', 'handle_exception']:
        return
    
    try:
        license_record = AppLicense.query.first()
        if license_record:
            now = datetime.now()
            
            # Anti-tamper: if system clock is older than our last check, user moved time backward
            if license_record.last_time_checked and now < license_record.last_time_checked:
                flash('El reloj del sistema es incorrecto (fecha anterior a la esperada). Por favor ajusta la hora de Windows.', 'error')
                return redirect(url_for('license'))
            
            if now > license_record.expiration_date:
                return redirect(url_for('license'))
                
            # Update last_time_checked every hour to save DB writes but keep track of time
            if not license_record.last_time_checked or (now - license_record.last_time_checked).total_seconds() > 3600:
                license_record.last_time_checked = now
                db.session.commit()
    except Exception:
        pass # If DB isn't initialized yet

@app.route('/licencia', methods=['GET', 'POST'])
def license():
    license_record = AppLicense.query.first()
    if not license_record:
        # Failsafe
        license_record = AppLicense(expiration_date=datetime(2000, 1, 1), last_time_checked=datetime.now())
        db.session.add(license_record)
        db.session.commit()
        
    now = datetime.now()
    is_expired = now > license_record.expiration_date
    is_clock_wrong = license_record.last_time_checked and now < license_record.last_time_checked
    
    if not is_expired and not is_clock_wrong and request.method == 'GET':
        return redirect(url_for('pos'))

    if request.method == 'POST':
        password = request.form.get('password')
        if password == 'Foreroyulian321.2026':
            license_record.expiration_date = datetime.now() + timedelta(days=60)
            db.session.commit()
            flash('Licencia activada por 60 días más.', 'success')
            return redirect(url_for('pos'))
        else:
            flash('Contraseña de desbloqueo incorrecta.', 'error')
            
    return render_template('licencia.html')

@app.route('/api/renovar-licencia', methods=['POST'])
@login_required
def api_renovar_licencia():
    password = request.form.get('password')
    if password == 'Foreroyulian321.2026':
        license_record = AppLicense.query.first()
        if not license_record:
            license_record = AppLicense(expiration_date=datetime.now() + timedelta(days=60))
            db.session.add(license_record)
        else:
            license_record.expiration_date = datetime.now() + timedelta(days=60)
        db.session.commit()
        flash('Licencia renovada exitosamente por 60 días más desde hoy.', 'success')
    else:
        flash('Contraseña de renovación incorrecta.', 'error')
    
    return redirect(url_for('config_hub'))

# ============================================================
# ROUTES - ORDERS (WhatsApp Delivery/Pickup)
# ============================================================

@app.route('/orders')
@login_required
def orders():
    """Manage customer orders."""
    active_orders = Order.query.filter(
        Order.store_id == current_user.store_id,
        Order.status.in_(['pendiente', 'confirmado'])
    ).order_by(Order.created_at.desc()).all()
    
    now = datetime.now()
    history_start = now - timedelta(days=2)
    history_orders = Order.query.filter(
        Order.store_id == current_user.store_id,
        Order.status.in_(['completado', 'cancelado']),
        Order.created_at >= history_start
    ).order_by(Order.created_at.desc()).all()
    
    return render_template('pedidos.html', active_orders=active_orders, history_orders=history_orders)


@app.route('/api/order', methods=['POST'])
@login_required
def api_create_order():
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'message': 'Datos inválidos.'}), 400
            
        items = data.get('items', [])
        customer_name = data.get('customer_name', '').strip()
        customer_phone = data.get('customer_phone', '').strip()
        
        if not items:
            return jsonify({'success': False, 'message': 'El carrito está vacío.'}), 400
        if not customer_name or not customer_phone:
            return jsonify({'success': False, 'message': 'Nombre y teléfono son requeridos.'}), 400
            
        order_type = data.get('order_type', 'domicilio')
        customer_address = data.get('customer_address', '').strip() if order_type == 'domicilio' else None
        
        delivery_cost = int(data.get('delivery_cost', 0))
        payment_method = data.get('payment_method', 'efectivo')
        notes = data.get('notes', '').strip()
        
        subtotal = 0
        order_items = []
        
        for item in items:
            if item.get('is_custom'):
                custom_name = item.get('custom_name', 'Varios').strip()
                if not custom_name: custom_name = 'Varios'
                custom_price = int(item.get('custom_price', 0))
                
                fallback_cat = Category.query.filter_by(store_id=current_user.store_id).first()
                product = Product(
                    store_id=current_user.store_id,
                    name=f"Varios - {custom_name}",
                    price=custom_price,
                    category_id=fallback_cat.id if fallback_cat else 1,
                    is_active=False,
                    barcode='__CUSTOM__'
                )
                db.session.add(product)
                db.session.flush()
            else:
                product = db.session.get(Product, item.get('product_id'))
                if not product or product.store_id != current_user.store_id:
                    return jsonify({'success': False, 'message': 'Producto no encontrado.'}), 400
                    
            if getattr(product, 'sell_by_weight', False) and not item.get('is_custom'):
                weight_grams = item.get('weight_grams', 0)
                if product.weight_unit == 'lb':
                    item_subtotal = round_to_50(product.price * (weight_grams / 500.0))
                else:
                    item_subtotal = round_to_50(product.price * (weight_grams / 1000.0))
                
                subtotal += item_subtotal
                order_items.append(OrderItem(
                    product_id=product.id,
                    quantity=1,
                    unit_price=product.price,
                    subtotal=item_subtotal,
                    weight_grams=weight_grams,
                    weight_unit=product.weight_unit
                ))
            else:
                quantity = item.get('quantity', 0)
                item_subtotal = product.price * quantity
                subtotal += item_subtotal
                
                order_items.append(OrderItem(
                    product_id=product.id,
                    quantity=quantity,
                    unit_price=product.price,
                    subtotal=item_subtotal
                ))
                
        total = subtotal + delivery_cost
        
        order = Order(
            store_id=current_user.store_id,
            user_id=get_effective_user_id(),
            customer_name=customer_name,
            customer_phone=customer_phone,
            customer_address=customer_address,
            order_type=order_type,
            payment_method=payment_method,
            delivery_cost=delivery_cost,
            subtotal=subtotal,
            total=total,
            status='pendiente',
            notes=notes
        )
        db.session.add(order)
        db.session.flush()
        
        for oi in order_items:
            oi.order_id = order.id
            db.session.add(oi)
            
        db.session.commit()
        
        return jsonify({
            'success': True,
            'message': 'Pedido guardado exitosamente.',
            'order_id': order.id,
            'total_formatted': format_cop(total)
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'message': f'Error: {str(e)}'}), 500

@app.route('/api/order/<int:order_id>', methods=['GET'])
@login_required
def api_get_order(order_id):
    """Get order details to load into POS."""
    order = db.session.get(Order, order_id)
    if not order or order.store_id != current_user.store_id:
        return jsonify({'success': False, 'message': 'Pedido no encontrado.'}), 404
        
    items = []
    for item in order.items:
        items.append({
            'product_id': item.product.id,
            'name': item.product.name,
            'barcode': item.product.barcode,
            'price': item.unit_price,
            'price_formatted': format_cop(item.unit_price),
            'quantity': item.quantity,
            'subtotal': item.subtotal,
            'subtotal_formatted': format_cop(item.subtotal),
            'weight_grams': item.weight_grams,
            'weight_unit': item.weight_unit,
            'sell_by_weight': item.product.sell_by_weight,
            'is_custom': item.product.barcode == '__CUSTOM__'
        })
        
    return jsonify({
        'success': True,
        'order': {
            'id': order.id,
            'customer_name': order.customer_name,
            'customer_phone': order.customer_phone,
            'order_type': order.order_type,
            'delivery_cost': order.delivery_cost,
            'subtotal': order.subtotal,
            'total': order.total,
            'payment_method': order.payment_method,
            'notes': order.notes,
            'items': items
        }
    })

@app.route('/api/order/<int:order_id>/status', methods=['POST'])
@login_required
def api_update_order_status(order_id):
    """Update order status and optionally send internal notification message."""
    order = db.session.get(Order, order_id)
    if not order or order.store_id != current_user.store_id:
        return jsonify({'success': False, 'message': 'Pedido no encontrado.'}), 404
        
    data = request.get_json() or {}
    new_status = data.get('status')
    message = data.get('message', '').strip()
    
    if new_status in ['pendiente', 'confirmado', 'completado', 'cancelado']:
        order.status = new_status
        
        if message:
            notif = OrderNotification(order_id=order.id, message=message)
            db.session.add(notif)
            
        db.session.commit()
        return jsonify({'success': True})
        
    return jsonify({'success': False, 'message': 'Estado inválido.'}), 400

# ============================================================
# HARDWARE API (SAT POS & Scale)
# ============================================================
# Hardware imports: solo disponibles en Windows (escritorio)
try:
    import serial
    import serial.tools.list_ports
    import win32print
    import unidecode
    HW_AVAILABLE = True
except ImportError:
    HW_AVAILABLE = False


@app.route('/api/hardware/printers', methods=['GET'])
@login_required
def api_hardware_printers():
    if not HW_AVAILABLE:
        return jsonify({'success': False, 'message': 'Hardware nativo no disponible. Usa impresión por navegador.'}), 501
    try:
        printers = [printer[2] for printer in win32print.EnumPrinters(2)]
        return jsonify({'success': True, 'printers': printers})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/hardware/ports', methods=['GET'])
@login_required
def api_hardware_ports():
    if not HW_AVAILABLE:
        return jsonify({'success': False, 'message': 'Hardware nativo no disponible. Usa Web Serial API.'}), 501
    try:
        ports = []
        for port in serial.tools.list_ports.comports():
            ports.append({
                'device': port.device,
                'description': port.description,
                'hwid': port.hwid
            })
        return jsonify({'success': True, 'ports': ports})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/hardware/open-drawer', methods=['POST'])
@login_required
def api_hardware_open_drawer():
    if not HW_AVAILABLE:
        return jsonify({'success': False, 'message': 'Hardware nativo no disponible. Usa Web Serial API.'}), 501
    data = request.get_json()
    printer_name = data.get('printer_name')
    if not printer_name:
        return jsonify({'success': False, 'message': 'Impresora no especificada.'}), 400
    try:
        hPrinter = win32print.OpenPrinter(printer_name)
        try:
            # ESC p m t1 t2
            cmd = b'\x1B\x70\x00\x19\xFA'
            win32print.StartDocPrinter(hPrinter, 1, ("OpenDrawer", None, "RAW"))
            try:
                win32print.StartPagePrinter(hPrinter)
                win32print.WritePrinter(hPrinter, cmd)
                win32print.EndPagePrinter(hPrinter)
            finally:
                win32print.EndDocPrinter(hPrinter)
            return jsonify({'success': True})
        finally:
            win32print.ClosePrinter(hPrinter)
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/hardware/print', methods=['POST'])
@login_required
def api_hardware_print():
    if not HW_AVAILABLE:
        return jsonify({'success': False, 'message': 'Hardware nativo no disponible. Usa impresión por navegador.'}), 501
    data = request.get_json()
    printer_name = data.get('printer_name')
    if not printer_name:
        return jsonify({'success': False, 'message': 'Impresora no especificada.'}), 400
    
    sale_id = data.get('sale_id')
    sale = db.session.get(Sale, sale_id)
    if not sale:
        return jsonify({'success': False, 'message': 'Venta no encontrada.'}), 404
        
    settings = get_store_settings()
    
    # ── Build raw print data INSIDE request context (DB reads) ──
    try:
        ESC = b'\x1b'
        GS = b'\x1d'
        INIT = ESC + b'@'
        ALIGN_CENTER = ESC + b'a\x01'
        ALIGN_LEFT = ESC + b'a\x00'
        BOLD_ON = ESC + b'E\x01'
        BOLD_OFF = ESC + b'E\x00'
        CUT = GS + b'V\x42\x00'
        
        lines = []
        def add_line(text, center=False, bold=False):
            cmd = b''
            if center: cmd += ALIGN_CENTER
            else: cmd += ALIGN_LEFT
            if bold: cmd += BOLD_ON
            
            safe_text = unidecode.unidecode(text)
            cmd += safe_text.encode('ascii', errors='replace') + b'\n'
            
            if bold: cmd += BOLD_OFF
            lines.append(cmd)
            
        lines.append(INIT)
        add_line(settings.store_name, center=True, bold=True)
        add_line(f"NIT: {settings.nit}", center=True)
        add_line(f"Dir: {settings.direccion}", center=True)
        add_line(f"Tel: {settings.telefono}", center=True)
        add_line("------------------------------------------", center=True)
        add_line(f"Factura: {sale.receipt_number}")
        add_line(f"Fecha: {sale.sale_date.strftime('%Y-%m-%d %H:%M')}")
        add_line(f"Cajero: {sale.cashier.name}")
        add_line("------------------------------------------", center=True)
        
        for item in sale.items:
            name = item.product.name[:22]
            qty = f"{item.quantity}" if not item.weight_grams else f"{item.weight_grams/1000}kg"
            
            # Format COP explicitly
            val2 = item.subtotal
            subt_f = f"${val2:,.0f}".replace(',', '.')
            
            add_line(f"{name:<22} {qty:>6} {subt_f:>10}")
            
        add_line("------------------------------------------", center=True)
        add_line(f"TOTAL:                     {f'${sale.total:,.0f}'.replace(',', '.')}", bold=True)
        add_line(f"Pago:                      {sale.payment_method.capitalize()}")
        add_line(f"Recibido:                  {f'${sale.amount_received:,.0f}'.replace(',', '.')}")
        add_line(f"Cambio:                    {f'${sale.change_given:,.0f}'.replace(',', '.')}")
        add_line("------------------------------------------", center=True)
        add_line(settings.mensaje_ticket, center=True)
        add_line(" ", center=True)
        add_line(" ", center=True)
        lines.append(CUT)
        
        raw_data = b''.join(lines)
    except Exception as e:
        return jsonify({'success': False, 'message': f'Error preparando ticket: {str(e)}'}), 500
    
    # ── Send to printer in BACKGROUND THREAD (does NOT block Waitress) ──
    import threading
    def _send_to_printer(pname, data_bytes):
        try:
            hPrinter = win32print.OpenPrinter(pname)
            try:
                win32print.StartDocPrinter(hPrinter, 1, ("ImpresionPOS", None, "RAW"))
                try:
                    win32print.StartPagePrinter(hPrinter)
                    win32print.WritePrinter(hPrinter, data_bytes)
                    win32print.EndPagePrinter(hPrinter)
                finally:
                    win32print.EndDocPrinter(hPrinter)
            finally:
                win32print.ClosePrinter(hPrinter)
        except Exception as ex:
            app.logger.error(f"Background print error: {ex}")
    
    threading.Thread(target=_send_to_printer, args=(printer_name, raw_data), daemon=True).start()
    return jsonify({'success': True})

@app.route('/api/hardware/print-summary', methods=['POST'])
@login_required
def api_hardware_print_summary():
    if not HW_AVAILABLE:
        return jsonify({'success': False, 'message': 'Hardware nativo no disponible.'}), 501
    
    data = request.get_json()
    printer_name = data.get('printer_name')
    if not printer_name:
        return jsonify({'success': False, 'message': 'Impresora no especificada.'}), 400
        
    date_from_str = data.get('date_from', '')
    date_to_str = data.get('date_to', '')
    method_filter = data.get('method', '')
    
    query = Sale.query.filter_by(store_id=current_user.store_id, status='completada')
    
    label_fecha = "Resumen General"
    
    if date_from_str:
        try:
            df = datetime.strptime(date_from_str, '%Y-%m-%d')
            query = query.filter(Sale.sale_date >= df)
            label_fecha = f"Desde: {date_from_str}"
        except ValueError:
            pass
            
    if date_to_str:
        try:
            dt = datetime.strptime(date_to_str, '%Y-%m-%d')
            dt = dt.replace(hour=23, minute=59, second=59)
            query = query.filter(Sale.sale_date <= dt)
            label_fecha += f" Hasta: {date_to_str}"
        except ValueError:
            pass
            
    if method_filter:
        query = query.filter_by(payment_method=method_filter)
        label_fecha += f" ({method_filter})"
        
    if not date_from_str and not date_to_str:
        label_fecha = f"Hoy: {datetime.now().strftime('%Y-%m-%d')}"
        today = datetime.now()
        df = datetime(today.year, today.month, today.day)
        query = query.filter(Sale.sale_date >= df)
        
    sales = query.all()
    
    # Calculate totals
    cash = sum(s.total for s in sales if s.payment_method == 'efectivo')
    transfer = sum(s.total for s in sales if s.payment_method == 'transferencia')
    card = sum(s.total for s in sales if s.payment_method == 'tarjeta')
    total = sum(s.total for s in sales)
    count = len(sales)
    
    settings = get_store_settings()
    
    try:
        hPrinter = win32print.OpenPrinter(printer_name)
        try:
            ESC = b'\x1b'
            GS = b'\x1d'
            INIT = ESC + b'@'
            ALIGN_CENTER = ESC + b'a\x01'
            ALIGN_LEFT = ESC + b'a\x00'
            BOLD_ON = ESC + b'E\x01'
            BOLD_OFF = ESC + b'E\x00'
            CUT = GS + b'V\x42\x00'
            
            lines = []
            def add_line(text, center=False, bold=False):
                cmd = b''
                if center: cmd += ALIGN_CENTER
                else: cmd += ALIGN_LEFT
                if bold: cmd += BOLD_ON
                
                safe_text = unidecode.unidecode(text)
                cmd += safe_text.encode('ascii', errors='replace') + b'\n'
                
                if bold: cmd += BOLD_OFF
                lines.append(cmd)
                
            lines.append(INIT)
            add_line(settings.store_name, center=True, bold=True)
            add_line("RESUMEN DE VENTAS", center=True, bold=True)
            add_line("------------------------------------------", center=True)
            add_line(label_fecha, center=True)
            add_line(f"Generado: {datetime.now().strftime('%H:%M:%S')}", center=True)
            add_line("------------------------------------------", center=True)
            
            add_line(f"Cant. Facturas: {count}")
            add_line(" ")
            
            def fmt_val(v):
                return f"${v:,.0f}".replace(',', '.')
                
            add_line(f"Efectivo:      {fmt_val(cash):>15}", bold=True)
            add_line(f"Transferencia: {fmt_val(transfer):>15}")
            add_line(f"Tarjeta:       {fmt_val(card):>15}")
            add_line("------------------------------------------", center=True)
            add_line(f"TOTAL VENTAS:  {fmt_val(total):>15}", bold=True)
            add_line("------------------------------------------", center=True)
            add_line(" ", center=True)
            add_line(" ", center=True)
            
            lines.append(CUT)
            
            raw_data = b''.join(lines)
            
            win32print.StartDocPrinter(hPrinter, 1, ("ImpresionPOS_Z", None, "RAW"))
            try:
                win32print.StartPagePrinter(hPrinter)
                win32print.WritePrinter(hPrinter, raw_data)
                win32print.EndPagePrinter(hPrinter)
            finally:
                win32print.EndDocPrinter(hPrinter)
            return jsonify({'success': True})
        finally:
            win32print.ClosePrinter(hPrinter)
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/hardware/print-debt', methods=['POST'])
@login_required
def api_hardware_print_debt():
    if not HW_AVAILABLE:
        return jsonify({'success': False, 'message': 'Hardware nativo no disponible. Usa impresión por navegador.'}), 501
    data = request.get_json()
    printer_name = data.get('printer_name')
    if not printer_name:
        return jsonify({'success': False, 'message': 'Impresora no especificada.'}), 400
    
    client_id = data.get('client_id')
    client = db.session.get(CreditClient, client_id)
    if not client:
        return jsonify({'success': False, 'message': 'Cliente no encontrado.'}), 404
        
    settings = get_store_settings()
    credit_sales = CreditSale.query.filter_by(client_id=client_id).order_by(CreditSale.created_at.asc()).all()
    payments = CreditPayment.query.filter_by(client_id=client_id).order_by(CreditPayment.payment_date.asc()).all()
    
    try:
        hPrinter = win32print.OpenPrinter(printer_name)
        try:
            ESC = b'\x1b'
            GS = b'\x1d'
            INIT = ESC + b'@'
            ALIGN_CENTER = ESC + b'a\x01'
            ALIGN_LEFT = ESC + b'a\x00'
            BOLD_ON = ESC + b'E\x01'
            BOLD_OFF = ESC + b'E\x00'
            CUT = GS + b'V\x42\x00'
            
            lines = []
            def add_line(text, center=False, bold=False):
                cmd = b''
                if center: cmd += ALIGN_CENTER
                else: cmd += ALIGN_LEFT
                if bold: cmd += BOLD_ON
                
                safe_text = unidecode.unidecode(text)
                cmd += safe_text.encode('ascii', errors='replace') + b'\n'
                
                if bold: cmd += BOLD_OFF
                lines.append(cmd)
                
            lines.append(INIT)
            add_line(settings.store_name, center=True, bold=True)
            add_line("ESTADO DE CUENTA - FIADO", center=True, bold=True)
            add_line("--------------------------------", center=True)
            add_line(f"Cliente: {client.name}")
            if client.phone:
                add_line(f"Tel: {client.phone}")
            add_line(f"Fecha: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
            add_line("--------------------------------", center=True)
            
            for cs in credit_sales:
                add_line(f"{cs.created_at.strftime('%d/%m')} Fac:{cs.sale.receipt_number}")
                for item in cs.sale.items:
                    name = item.product.name if item.product else 'Producto'
                    val2 = item.subtotal
                    subt_f = f"${val2:,.0f}".replace(',', '.')
                    add_line(f"  {name}")
                    add_line(f"    {subt_f}")
                add_line(f"  Total Compra: {f'${cs.amount:,.0f}'.replace(',', '.')}")
                if cs.balance > 0 and cs.balance != cs.amount:
                    add_line(f"  Pendiente:    {f'${cs.balance:,.0f}'.replace(',', '.')}")
                add_line(" ")
                
            if payments:
                add_line("PAGOS REGISTRADOS", center=True, bold=True)
                for p in payments:
                    add_line(f"{p.payment_date.strftime('%d/%m')} {p.payment_method.capitalize()}")
                    add_line(f"  Monto:       -{f'${p.amount:,.0f}'.replace(',', '.')}")
                add_line(" ")
            
            add_line("--------------------------------", center=True)
            add_line(f"Total Comprado:  {f'${client.total_purchased:,.0f}'.replace(',', '.')}")
            add_line(f"Total Pagado:    {f'${client.total_paid:,.0f}'.replace(',', '.')}")
            add_line("--------------------------------", center=True)
            add_line(f"SALDO PENDIENTE: {f'${client.total_debt:,.0f}'.replace(',', '.')}", bold=True)
            add_line("--------------------------------", center=True)
            
            add_line("Documento informativo.", center=True)
            add_line(" ", center=True)
            add_line(" ", center=True)
            add_line(" ", center=True)
            lines.append(CUT)
            
            raw_data = b''.join(lines)
            
            win32print.StartDocPrinter(hPrinter, 1, ("ImpresionEstadoCuenta", None, "RAW"))
            try:
                win32print.StartPagePrinter(hPrinter)
                win32print.WritePrinter(hPrinter, raw_data)
                win32print.EndPagePrinter(hPrinter)
            finally:
                win32print.EndDocPrinter(hPrinter)
            return jsonify({'success': True})
        finally:
            win32print.ClosePrinter(hPrinter)
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/hardware/weight', methods=['GET'])
@login_required
def api_hardware_weight():
    if not HW_AVAILABLE:
        return jsonify({'success': False, 'message': 'Hardware nativo no disponible. Usa Web Serial API.'}), 501
    port = request.args.get('port')
    if not port:
        return jsonify({'success': False, 'message': 'Puerto no especificado.'}), 400
    
    weight = read_weight_from_port(port)
    if weight is not None:
        return jsonify({'success': True, 'weight_grams': weight})
    else:
        return jsonify({'success': False, 'message': 'No se pudo leer peso del puerto.'}), 500


@app.route('/api/hardware/detect-scale', methods=['GET'])
@login_required
def api_hardware_detect_scale():
    """Attempt to auto-detect which port has the scale connected."""
    if not HW_AVAILABLE:
        return jsonify({'success': False, 'message': 'Hardware nativo no disponible. Usa Web Serial API.'}), 501
    available_ports = serial.tools.list_ports.comports()
    
    if not available_ports:
        return jsonify({'success': False, 'message': 'No se detectaron puertos COM. Verifica que el cable serial esté conectado.'})
    
    # Prioritize ports with common serial adapter names
    ordered_ports = sorted(available_ports, 
                           key=lambda p: any(x in p.description.lower() for x in ['usb', 'serial', 'ch34', 'prolific', 'cp21', 'ftdi', 'com']), 
                           reverse=True)
    
    debug_log = []
    for p in ordered_ports:
        msg = f"Probando {p.device} ({p.description})"
        print(f"DEBUG BASCULA: {msg}")
        debug_log.append(msg)
        weight = read_weight_from_port(p.device, timeout=1.5)
        if weight is not None:
            return jsonify({
                'success': True, 
                'port': p.device, 
                'description': p.description,
                'weight_test': weight,
                'debug': debug_log
            })
    
    # Log to file for client debugging
    try:
        with open(os.path.join(LOGS_DIR, 'scale_debug.log'), 'a', encoding='utf-8') as f:
            f.write(f"\n[{datetime.now()}] Auto-detect failed.\n")
            f.write(f"  Ports tried: {[p.device + ' (' + p.description + ')' for p in ordered_ports]}\n")
    except: pass
            
    return jsonify({
        'success': False, 
        'message': f'No se detectó báscula en {len(ordered_ports)} puerto(s): {", ".join(p.device for p in ordered_ports)}. Verifica la conexión y que la báscula esté encendida.',
        'ports_found': [{'device': p.device, 'description': p.description} for p in ordered_ports]
    })


@app.route('/api/hardware/scale-debug', methods=['GET'])
@login_required
def api_hardware_scale_debug():
    """Deep diagnostic for scale connection — tries all ports with all baud rates and logs raw data."""
    if not HW_AVAILABLE:
        return jsonify({'success': False, 'message': 'Hardware nativo no disponible.'}), 501
    
    import time as _time
    available_ports = serial.tools.list_ports.comports()
    results = []
    
    for p in available_ports:
        port_result = {'device': p.device, 'description': p.description, 'hwid': p.hwid, 'bauds': {}}
        
        for baud in [9600, 4800, 2400, 19200]:
            baud_result = {'raw_data': [], 'error': None, 'bytes_waiting': 0}
            ser = None
            try:
                ser = serial.Serial(p.device, baudrate=baud, timeout=2,
                                    bytesize=serial.EIGHTBITS,
                                    parity=serial.PARITY_NONE,
                                    stopbits=serial.STOPBITS_ONE)
                ser.reset_input_buffer()
                
                # Send trigger commands that many scales respond to
                for trigger in [b'\x05', b'P\r\n', b'W\r\n', b'\r\n']:
                    ser.write(trigger)
                    _time.sleep(0.1)
                
                _time.sleep(0.8)
                baud_result['bytes_waiting'] = ser.in_waiting
                
                # Read everything available
                raw_bytes = ser.read(ser.in_waiting or 256)
                if raw_bytes:
                    baud_result['raw_data'] = raw_bytes.decode('ascii', errors='replace').split('\n')
                    baud_result['raw_hex'] = raw_bytes.hex()
                
                ser.close()
            except Exception as e:
                baud_result['error'] = str(e)
                if ser and ser.is_open: ser.close()
            
            port_result['bauds'][str(baud)] = baud_result
        
        results.append(port_result)
    
    # Save debug log
    try:
        with open(os.path.join(LOGS_DIR, 'scale_debug.log'), 'a', encoding='utf-8') as f:
            f.write(f"\n{'='*60}\n[{datetime.now()}] DEEP SCALE DIAGNOSTIC\n")
            f.write(json.dumps(results, indent=2, ensure_ascii=False))
            f.write('\n')
    except: pass
    
    return jsonify({
        'success': True,
        'ports_count': len(available_ports),
        'results': results
    })


def read_weight_from_port(port, timeout=2):
    """Helper to read weight from a specific COM port.
    Supports SAT CS30 format: +00123.45 kg\\r\\n or similar ASCII weight strings."""
    ser = None
    import time as _time
    
    try:
        for baud in [9600, 4800, 2400]:
            try:
                ser = serial.Serial(port, baudrate=baud, timeout=timeout,
                                    bytesize=serial.EIGHTBITS,
                                    parity=serial.PARITY_NONE,
                                    stopbits=serial.STOPBITS_ONE)
                
                ser.reset_input_buffer()
                
                # Send common trigger commands (ENQ, Print, Weight request)
                # Many scales need a trigger to send data if not in continuous mode
                try:
                    ser.write(b'\x05')      # ENQ - standard inquiry
                    _time.sleep(0.1)
                    ser.write(b'P\r\n')     # Print command
                    _time.sleep(0.1)
                except: pass
                
                # Wait for scale to respond (scales can be slow)
                _time.sleep(0.5)
                
                # Read all available data over multiple attempts
                raw_lines = []
                max_attempts = 20
                for attempt in range(max_attempts):
                    waiting = ser.in_waiting
                    if waiting > 0:
                        chunk = ser.read(waiting)
                        decoded = chunk.decode('ascii', errors='ignore')
                        lines = [l.strip() for l in decoded.split('\n') if l.strip()]
                        raw_lines.extend(lines)
                        if len(raw_lines) >= 3:
                            break
                    elif attempt > 5 and raw_lines:
                        break  # Have some data and nothing more coming
                    _time.sleep(0.15)
                
                ser.close()
                
                if not raw_lines:
                    continue
                
                # Log raw data for debugging
                try:
                    with open(os.path.join(LOGS_DIR, 'scale_debug.log'), 'a', encoding='utf-8') as f:
                        f.write(f"[{datetime.now()}] Port:{port} Baud:{baud} Raw:{raw_lines}\n")
                except: pass
                    
                # Parse weight from SAT CS30 typical formats:
                # "+00001.234 kg"  /  "- 0.500 kg"  /  "ST,+  1.234 kg"  /  "1.500"
                for l in reversed(raw_lines):
                    # Full format with unit: captures sign, number, and unit
                    match = re.search(r'[+-]?\s*(\d+\.?\d*)\s*(kg|g|lb)?', l, re.IGNORECASE)
                    if match:
                        val_str = match.group(1)
                        unit = (match.group(2) or '').lower()
                        val = float(val_str)
                        
                        # Skip zero readings only if we have other lines to try
                        if val == 0 and len(raw_lines) > 1:
                            continue
                        
                        # Convert to grams based on detected unit
                        if unit == 'g':
                            grams = int(val)
                        elif unit == 'lb':
                            grams = int(val * 453.592)
                        elif unit == 'kg' or val < 100:
                            # If unit is kg OR the number is small (likely kg)
                            grams = int(val * 1000)
                        else:
                            # Large number without unit — assume grams
                            grams = int(val)
                        
                        return grams
                        
            except serial.SerialException as e:
                if ser and ser.is_open: ser.close()
                # Access denied usually means another app has the port
                if 'access' in str(e).lower() or 'denied' in str(e).lower():
                    try:
                        with open(os.path.join(LOGS_DIR, 'scale_debug.log'), 'a', encoding='utf-8') as f:
                            f.write(f"[{datetime.now()}] ACCESO DENEGADO en {port}: {e}\n")
                    except: pass
                continue
            except Exception as e:
                if ser and ser.is_open: ser.close()
                continue
    except Exception as e:
        try:
            with open(os.path.join(LOGS_DIR, 'scale_debug.log'), 'a', encoding='utf-8') as f:
                f.write(f"[{datetime.now()}] ERROR GENERAL: {e}\n")
        except: pass
    finally:
        if ser and ser.is_open: ser.close()
    return None


# ============================================================
# WEB SERIAL API CONFIG (Para navegadores Chrome/Edge)
# ============================================================

@app.route('/api/hardware/web-serial-config', methods=['GET'])
@login_required
def api_web_serial_config():
    """Return configuration for Web Serial API (browser-based hardware).
    The actual serial communication happens client-side via JavaScript.
    This endpoint provides the scale parsing config and drawer ESC/POS commands."""
    return jsonify({
        'success': True,
        'scale': {
            'baud_rates': [9600, 4800, 2400],
            'data_bits': 8,
            'stop_bits': 1,
            'parity': 'none',
            'weight_pattern': r'([0-9]+\.[0-9]+|[0-9]+)',
            'unit_hint': 'kg'
        },
        'drawer': {
            'command': [27, 112, 0, 25, 250],  # ESC p 0 25 250 as byte array
            'description': 'ESC/POS cash drawer kick command'
        },
        'printer': {
            'init': [27, 64],           # ESC @
            'align_center': [27, 97, 1],  # ESC a 1
            'align_left': [27, 97, 0],   # ESC a 0
            'bold_on': [27, 69, 1],      # ESC E 1
            'bold_off': [27, 69, 0],     # ESC E 0
            'cut': [29, 86, 66, 0]       # GS V B 0
        },
        'hw_native_available': HW_AVAILABLE
    })



# ====================================================================
# CUSTOMER STOREFRONT (B2C) ROUTES
# ====================================================================

@app.route('/c/login', methods=['GET', 'POST'])
def customer_login():
    if current_user.is_authenticated and isinstance(current_user, Customer):
        return redirect(url_for('customer_stores'))
        
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        
        customer = Customer.query.filter_by(email=email).first()
        if customer and check_password_hash(customer.password_hash, password):
            login_user(customer)
            return redirect(url_for('customer_stores'))
        else:
            flash('Correo o contraseña incorrectos.', 'error')
            
    return render_template('customer_login.html')

@app.route('/c/register', methods=['GET', 'POST'])
def customer_register():
    if current_user.is_authenticated and isinstance(current_user, Customer):
        return redirect(url_for('customer_stores'))
        
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        phone = request.form.get('phone', '').strip()
        address = request.form.get('address', '').strip()
        password = request.form.get('password', '')
        
        if Customer.query.filter_by(email=email).first():
            flash('El correo ya está registrado.', 'error')
            return redirect(url_for('customer_register'))
            
        new_customer = Customer(
            name=name,
            email=email,
            phone=phone,
            address=address,
            password_hash=generate_password_hash(password)
        )
        db.session.add(new_customer)
        db.session.commit()
        
        login_user(new_customer)
        return redirect(url_for('customer_stores'))
        
    return render_template('customer_register.html')

@app.route('/c/logout')
@login_required
def customer_logout():
    logout_user()
    return redirect(url_for('login'))

@app.route('/c/stores')
@login_required
def customer_stores():
    if not isinstance(current_user, Customer):
        return redirect(url_for('login'))
    stores = Store.query.all()
    return render_template('customer_stores.html', stores=stores)

@app.route('/c/store/<int:store_id>')
@login_required
def customer_store(store_id):
    if not isinstance(current_user, Customer):
        return redirect(url_for('login'))
    store = db.session.get(Store, store_id)
    if not store:
        abort(404)
    
    categories = Category.query.filter_by(store_id=store_id).all()
    products = Product.query.filter_by(store_id=store_id, is_active=True).all()
    
    return render_template('customer_catalog.html', store=store, categories=categories, products=products)

@app.before_request
def restrict_customer_access():
    # If the user is logged in as a Customer, they can ONLY access /c/ routes, /api/c/ routes, static files, or logout
    if current_user.is_authenticated and isinstance(current_user, Customer):
        if not request.path.startswith('/c/') and not request.path.startswith('/api/c/') and not request.path.startswith('/static/') and request.path != '/logout':
            return redirect(url_for('customer_stores'))
            
    # If the user is logged in as an Admin/Cashier, they can't access /c/ or /api/c/ routes
    if current_user.is_authenticated and isinstance(current_user, User):
        if (request.path.startswith('/c/') or request.path.startswith('/api/c/')) and request.path not in ('/c/login', '/c/register', '/c/logout'):
            return redirect(url_for('pos'))


@app.route('/api/c/order', methods=['POST'])
@login_required
def api_customer_order():
    if not isinstance(current_user, Customer):
        return jsonify({'success': False, 'error': 'No autorizado'}), 403
        
    data = request.get_json()
    if not data:
        return jsonify({'success': False, 'error': 'Datos vacíos'}), 400
        
    store_id = data.get('store_id')
    items = data.get('items', [])
    order_type = data.get('order_type', 'domicilio')
    payment_method = data.get('payment_method', 'efectivo')
    
    store = db.session.get(Store, store_id)
    if not store:
        return jsonify({'success': False, 'error': 'Tienda no encontrada'}), 404
        
    if not items:
        return jsonify({'success': False, 'error': 'El carrito está vacío'}), 400
        
    subtotal = 0
    order_items = []
    
    for item in items:
        product_id = item.get('id')
        qty = float(item.get('qty', 1))
        
        product = db.session.get(Product, product_id)
        if not product or not product.is_active or product.store_id != store_id:
            return jsonify({'success': False, 'error': f'Producto no disponible'}), 400
            
        item_subtotal = int(product.price * qty)
        subtotal += item_subtotal
        
        weight_grams = None
        weight_unit = None
        if product.sell_by_weight:
            weight_grams = int(qty * 1000) if product.weight_unit == 'kg' else int(qty * 500)
            weight_unit = product.weight_unit
            
        order_item = OrderItem(
            product_id=product.id,
            quantity=qty,
            unit_price=product.price,
            subtotal=item_subtotal,
            weight_grams=weight_grams,
            weight_unit=weight_unit
        )
        order_items.append(order_item)
        
    total = subtotal
    
    order = Order(
        store_id=store_id,
        customer_id=current_user.id,
        customer_name=current_user.name,
        customer_phone=current_user.phone,
        customer_address=current_user.address if order_type == 'domicilio' else '',
        order_type=order_type,
        payment_method=payment_method,
        delivery_cost=0,
        subtotal=subtotal,
        total=total,
        status='pendiente',
        items=order_items
    )
    
    db.session.add(order)
    db.session.commit()
    
    return jsonify({'success': True, 'order_id': order.id})


@app.route('/c/orders')
@login_required
def customer_orders():
    if not isinstance(current_user, Customer):
        return redirect(url_for('login'))
        
    orders = Order.query.filter_by(customer_id=current_user.id).order_by(Order.created_at.desc()).all()
    return render_template('customer_orders.html', orders=orders)


@app.route('/api/c/order/<int:order_id>/cancel', methods=['POST'])
@login_required
def api_customer_cancel_order(order_id):
    if not isinstance(current_user, Customer):
        return jsonify({'success': False, 'error': 'No autorizado'}), 403
        
    order = db.session.get(Order, order_id)
    if not order or order.customer_id != current_user.id:
        return jsonify({'success': False, 'error': 'Pedido no encontrado'}), 404
        
    if order.status != 'pendiente':
        return jsonify({'success': False, 'error': 'Solo se pueden cancelar pedidos pendientes'}), 400
        
    order.status = 'cancelado'
    db.session.commit()
    return jsonify({'success': True})


@app.route('/api/c/order/<int:order_id>/read-notifications', methods=['POST'])
@login_required
def api_customer_read_notifications(order_id):
    if not isinstance(current_user, Customer):
        return jsonify({'success': False, 'error': 'No autorizado'}), 403
        
    order = db.session.get(Order, order_id)
    if not order or order.customer_id != current_user.id:
        return jsonify({'success': False, 'error': 'Pedido no encontrado'}), 404
        
    unread_notifs = OrderNotification.query.filter_by(order_id=order_id, is_read=False).all()
    for n in unread_notifs:
        n.is_read = True
    db.session.commit()
    return jsonify({'success': True})


if __name__ == '__main__':
    app.run(debug=True, port=5000)
