import datetime
import functools
import logging
import math
import re
import secrets
import threading
from decimal import Decimal

import mysql.connector
import yagmail
from flask import Flask, flash, jsonify, redirect, render_template, request, session, url_for
from markupsafe import escape
from werkzeug.security import check_password_hash, generate_password_hash

from config import ADMIN_EMAIL, ADMIN_PASSWORD, APP_CONFIG, DB_CONFIG, EMAIL_CONFIG, OTP_CONFIG

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("recess_bites")

app = Flask(__name__)
app.secret_key = APP_CONFIG["secret_key"]
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)

EMAIL_USER = EMAIL_CONFIG["user"]
EMAIL_PASSWORD = EMAIL_CONFIG["password"]

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PENDING_SIGNUPS = {}
PENDING_LOCK = threading.Lock()
MAX_OTP_ATTEMPTS = 5


# =============================================================================
# DATABASE & EMAIL HELPERS
# =============================================================================

def get_db_connection():
    """Get a MySQL connection to Canteen_Database."""
    try:
        return mysql.connector.connect(**DB_CONFIG)
    except Exception as exc:
        logger.error("Database connection error: %s", exc)
        return None


def init_db():
    """Create Canteen_Database and required tables if they do not exist."""
    server_cfg = {k: v for k, v in DB_CONFIG.items() if k != "database"}
    db_name = DB_CONFIG["database"]
    if not re.match(r"^[A-Za-z0-9_]+$", db_name):
        raise ValueError("Invalid database name")

    conn = None
    try:
        conn = mysql.connector.connect(**server_cfg)
        cursor = conn.cursor()
        cursor.execute(f"CREATE DATABASE IF NOT EXISTS `{db_name}`")
        conn.close()

        conn = mysql.connector.connect(**DB_CONFIG)
        cursor = conn.cursor()
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS userdata (
                Email VARCHAR(255) PRIMARY KEY,
                fName VARCHAR(100) NOT NULL,
                lName VARCHAR(100) NOT NULL,
                user_password VARCHAR(255) NOT NULL,
                Balance DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
                Point DECIMAL(10, 2) NOT NULL DEFAULT 0.00
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS menu (
                No INT AUTO_INCREMENT PRIMARY KEY,
                Item VARCHAR(255) NOT NULL UNIQUE,
                Price DECIMAL(10, 2) NOT NULL,
                Available VARCHAR(10) NOT NULL DEFAULT 'Yes'
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id INT AUTO_INCREMENT PRIMARY KEY,
                Email VARCHAR(255) NOT NULL,
                Item VARCHAR(255) NOT NULL,
                Price DECIMAL(10, 2) NOT NULL,
                Quantity INT NOT NULL,
                Time DATETIME NOT NULL
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS transaction (
                id INT AUTO_INCREMENT PRIMARY KEY,
                email VARCHAR(255) NOT NULL,
                transaction_date DATETIME NOT NULL,
                amount DECIMAL(10, 2) NOT NULL,
                transaction_type VARCHAR(50) NOT NULL,
                description VARCHAR(255) NOT NULL,
                status VARCHAR(50) NOT NULL DEFAULT 'Completed'
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS sale (
                No INT PRIMARY KEY,
                Item VARCHAR(255) NOT NULL,
                Quantity INT NOT NULL DEFAULT 0,
                revenue DECIMAL(10, 2) NOT NULL DEFAULT 0.00
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS complaint (
                id INT AUTO_INCREMENT PRIMARY KEY,
                Name VARCHAR(255) NOT NULL,
                Complaint TEXT NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'Pending'
            )
            """
        )

        # Ensure legacy complaint tables gain id and status columns if missing
        cursor.execute("SHOW COLUMNS FROM complaint")
        complaint_cols = {row[0] for row in cursor.fetchall()}
        if "id" not in complaint_cols:
            cursor.execute("ALTER TABLE complaint ADD COLUMN id INT AUTO_INCREMENT PRIMARY KEY FIRST")
        if "status" not in complaint_cols:
            cursor.execute("ALTER TABLE complaint ADD COLUMN status VARCHAR(20) NOT NULL DEFAULT 'Pending'")

        conn.commit()
        logger.info("Database schema verified successfully.")
    except Exception as exc:
        logger.warning("Could not initialize database automatically: %s", exc)
    finally:
        if conn:
            conn.close()


def send_email(to_email, subject, content):
    """Send an email using yagmail when email credentials are configured."""
    if not EMAIL_USER or not EMAIL_PASSWORD or "*" in EMAIL_USER or "*" in EMAIL_PASSWORD:
        logger.warning("Email credentials are not configured; skipping email to %s", to_email)
        return False
    try:
        smtp_kwargs = {}
        if EMAIL_CONFIG.get("smtp_server") and "*" not in EMAIL_CONFIG["smtp_server"]:
            smtp_kwargs["host"] = EMAIL_CONFIG["smtp_server"]
        if EMAIL_CONFIG.get("smtp_port"):
            smtp_kwargs["port"] = EMAIL_CONFIG["smtp_port"]
        yag = yagmail.SMTP(EMAIL_USER, EMAIL_PASSWORD, **smtp_kwargs)
        yag.send(to=to_email, subject=subject, contents=content)
        return True
    except Exception as exc:
        logger.error("Email error: %s", exc)
        return False


# =============================================================================
# CSRF & AUTH HELPERS
# =============================================================================

def get_csrf_token():
    """Return the per-session CSRF token, creating one if absent."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


@app.context_processor
def inject_csrf_token():
    return {"csrf_token": get_csrf_token}


@app.before_request
def protect_csrf():
    if request.method == "POST":
        expected = session.get("_csrf_token")
        provided = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not expected or not provided or not secrets.compare_digest(str(expected), str(provided)):
            if request.is_json or request.path in {
                "/place-order",
                "/deposit",
                "/withdraw",
                "/transfer",
                "/redeem-points",
                "/admin/delete-complaint",
                "/admin/resolve-complaint",
            }:
                return jsonify({"success": False, "message": "Invalid or missing security token. Please refresh the page."}), 403
            flash("Invalid or expired form session. Please try again.", "error")
            return redirect(request.referrer or url_for("index")), 403


def reset_session_preserving_csrf():
    """Clear auth state while keeping the CSRF token intact."""
    csrf = session.get("_csrf_token")
    session.clear()
    session["_csrf_token"] = csrf or secrets.token_urlsafe(32)


def user_required(view):
    """Require an authenticated non-admin user session."""
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if "user_email" not in session or session.get("is_admin"):
            if request.is_json or request.path in {
                "/place-order",
                "/balance",
                "/deposit",
                "/withdraw",
                "/transfer",
                "/redeem-points",
            }:
                return jsonify({"success": False, "error": "Authentication required", "message": "Please login first"}), 401
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    """Require an authenticated admin session."""
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("is_admin"):
            if request.is_json or request.path in {"/admin/delete-complaint", "/admin/resolve-complaint"}:
                return jsonify({"success": False, "message": "Unauthorized access"}), 403
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def parse_positive_float(raw, max_value=None):
    """Parse a finite positive float or return None if invalid."""
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val <= 0:
        return None
    if max_value is not None and val > max_value:
        return None
    return round(val, 2)


def _prune_expired_signups():
    now = datetime.datetime.utcnow()
    expired = [tok for tok, info in PENDING_SIGNUPS.items() if info["expires_at"] <= now]
    for tok in expired:
        PENDING_SIGNUPS.pop(tok, None)


# =============================================================================
# PUBLIC & AUTH ROUTES
# =============================================================================

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not email or not password:
            flash("Please enter both email and password.", "error")
            return render_template("login.html")

        # Admin check (only active when ADMIN_PASSWORD is configured)
        if (
            ADMIN_PASSWORD
            and secrets.compare_digest(email, ADMIN_EMAIL.strip().lower())
            and secrets.compare_digest(password, ADMIN_PASSWORD)
        ):
            reset_session_preserving_csrf()
            session["user_email"] = email
            session["is_admin"] = True
            return redirect(url_for("admin_dashboard"))

        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "error")
            return render_template("login.html")

        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT Email, fName, lName, user_password FROM userdata WHERE Email = %s",
                (email,),
            )
            user = cursor.fetchone()
            if not user:
                flash("Invalid credentials.", "error")
                return render_template("login.html")

            stored_pw = user[3] or ""
            is_valid = False
            if stored_pw.startswith(("pbkdf2:", "scrypt:")):
                is_valid = check_password_hash(stored_pw, password)
            elif secrets.compare_digest(stored_pw, password):
                # Transparently upgrade legacy plaintext password to a hashed password
                is_valid = True
                cursor.execute(
                    "UPDATE userdata SET user_password = %s WHERE Email = %s",
                    (generate_password_hash(password), user[0]),
                )
                conn.commit()

            if is_valid:
                reset_session_preserving_csrf()
                session["user_email"] = user[0]
                session["user_name"] = f"{user[1]} {user[2]}"
                session["is_admin"] = False
                return redirect(url_for("user_dashboard"))

            flash("Invalid credentials.", "error")
            return render_template("login.html")
        except Exception as exc:
            logger.error("Login error: %s", exc)
            flash("Login failed. Please try again.", "error")
            return render_template("login.html")
        finally:
            conn.close()

    return render_template("login.html")


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        fname = request.form.get("fname", "").strip()
        lname = request.form.get("lname", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not fname or not lname:
            flash("First and last name are required.", "error")
            return render_template("signup.html")

        if not EMAIL_REGEX.match(email):
            flash("Please enter a valid email address.", "error")
            return render_template("signup.html")

        if len(password) < 8:
            flash("Password must be at least 8 characters.", "error")
            return render_template("signup.html")

        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "error")
            return render_template("signup.html")

        try:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM userdata WHERE Email = %s", (email,))
            if cursor.fetchone():
                flash("Account already exists, please login.", "error")
                return redirect(url_for("login"))
        finally:
            conn.close()

        otp_range = OTP_CONFIG["otp_max"] - OTP_CONFIG["otp_min"] + 1
        otp = str(OTP_CONFIG["otp_min"] + secrets.randbelow(otp_range))

        otp_content = (
            f"Your Recess Bites verification OTP is {otp}. "
            f"It is valid for {OTP_CONFIG['otp_validity_minutes']} minutes.\n\n"
            "Please do not reply to this automated email."
        )

        if not send_email(email, "Email Verification OTP - Recess Bites", otp_content):
            flash("Error sending OTP email. Please check email settings or try again later.", "error")
            return render_template("signup.html")

        signup_token = secrets.token_urlsafe(24)
        expires_at = datetime.datetime.utcnow() + datetime.timedelta(
            minutes=OTP_CONFIG["otp_validity_minutes"]
        )
        with PENDING_LOCK:
            _prune_expired_signups()
            PENDING_SIGNUPS[signup_token] = {
                "fname": fname,
                "lname": lname,
                "email": email,
                "password_hash": generate_password_hash(password),
                "otp": otp,
                "expires_at": expires_at,
                "attempts": 0,
            }

        session["signup_token"] = signup_token
        return redirect(url_for("verify_otp"))

    return render_template("signup.html")


@app.route("/verify-otp", methods=["GET", "POST"])
def verify_otp():
    signup_token = session.get("signup_token")
    if not signup_token:
        flash("Invalid or expired OTP session. Please sign up again.", "error")
        return redirect(url_for("signup"))

    with PENDING_LOCK:
        _prune_expired_signups()
        pending = PENDING_SIGNUPS.get(signup_token)

    if not pending:
        session.pop("signup_token", None)
        flash("OTP expired. Please sign up again.", "error")
        return redirect(url_for("signup"))

    if request.method == "POST":
        entered_otp = request.form.get("otp", "").strip()
        if not entered_otp.isdigit():
            flash("Please enter a valid numeric OTP.", "error")
            return render_template("otp.html")

        with PENDING_LOCK:
            pending = PENDING_SIGNUPS.get(signup_token)
            if not pending or pending["expires_at"] <= datetime.datetime.utcnow():
                PENDING_SIGNUPS.pop(signup_token, None)
                session.pop("signup_token", None)
                flash("OTP expired. Please sign up again.", "error")
                return redirect(url_for("signup"))

            if not secrets.compare_digest(entered_otp, pending["otp"]):
                pending["attempts"] += 1
                if pending["attempts"] >= MAX_OTP_ATTEMPTS:
                    PENDING_SIGNUPS.pop(signup_token, None)
                    session.pop("signup_token", None)
                    flash("Too many invalid OTP attempts. Please sign up again.", "error")
                    return redirect(url_for("signup"))
                flash("Invalid OTP. Please try again.", "error")
                return render_template("otp.html")

            signup_data = PENDING_SIGNUPS.pop(signup_token)

        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "error")
            return render_template("otp.html")

        try:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO userdata (Email, fName, lName, user_password, Balance, Point)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    signup_data["email"],
                    signup_data["fname"],
                    signup_data["lname"],
                    signup_data["password_hash"],
                    Decimal("0.00"),
                    Decimal("0.00"),
                ),
            )
            conn.commit()
        except Exception as exc:
            conn.rollback()
            logger.error("Account creation error: %s", exc)
            flash("Could not create account. Please try again.", "error")
            return redirect(url_for("signup"))
        finally:
            conn.close()

        reset_session_preserving_csrf()
        session["user_email"] = signup_data["email"]
        session["user_name"] = f"{signup_data['fname']} {signup_data['lname']}"
        session["is_admin"] = False

        flash("Account created successfully!", "success")
        return redirect(url_for("user_dashboard"))

    return render_template("otp.html")


@app.route("/logout")
def logout():
    reset_session_preserving_csrf()
    return redirect(url_for("index"))


# =============================================================================
# USER DASHBOARD & COMMERCE ROUTES
# =============================================================================

@app.route("/user-dashboard")
@user_required
def user_dashboard():
    return render_template("chose.html")


@app.route("/menu")
@user_required
def show_menu():
    conn = get_db_connection()
    if not conn:
        flash("Database connection error.", "error")
        return redirect(url_for("user_dashboard"))

    try:
        cursor = conn.cursor()
        cursor.execute("SELECT No, Item, Price, Available FROM menu ORDER BY No")
        menu_items = cursor.fetchall()
        return render_template("menu.html", menu_items=menu_items)
    finally:
        conn.close()


@app.route("/place-order", methods=["POST"])
@user_required
def place_order():
    data = request.get_json(silent=True) or {}
    cart_items = data.get("cart", [])

    if not isinstance(cart_items, list) or not cart_items:
        return jsonify({"success": False, "message": "Cart is empty"}), 400

    conn = get_db_connection()
    if not conn:
        return jsonify({"success": False, "message": "Database connection error"}), 500

    try:
        cursor = conn.cursor()
        validated_items = []
        total_bill = Decimal("0.00")

        # Validate every item against authoritative menu prices & availability
        for raw_item in cart_items:
            if not isinstance(raw_item, dict):
                return jsonify({"success": False, "message": "Invalid cart item format"}), 400
            try:
                qty = int(raw_item.get("quantity", 0))
            except (TypeError, ValueError):
                return jsonify({"success": False, "message": "Invalid item quantity"}), 400
            if qty <= 0 or qty > 50:
                return jsonify({"success": False, "message": "Quantity must be between 1 and 50"}), 400

            item_id = raw_item.get("id")
            if item_id is not None:
                cursor.execute("SELECT No, Item, Price, Available FROM menu WHERE No = %s", (item_id,))
            else:
                cursor.execute(
                    "SELECT No, Item, Price, Available FROM menu WHERE Item = %s",
                    (str(raw_item.get("name", "")),),
                )
            menu_row = cursor.fetchone()
            if not menu_row:
                return jsonify({"success": False, "message": "One or more selected items no longer exist"}), 400
            if menu_row[3] != "Yes":
                return jsonify({"success": False, "message": f"{menu_row[1]} is currently unavailable"}), 400

            db_price = Decimal(str(menu_row[2]))
            line_total = db_price * qty
            total_bill += line_total
            validated_items.append(
                {
                    "id": menu_row[0],
                    "name": menu_row[1],
                    "price": db_price,
                    "quantity": qty,
                    "line_total": line_total,
                }
            )

        # Atomic balance deduction
        cursor.execute(
            "UPDATE userdata SET Balance = Balance - %s WHERE Email = %s AND Balance >= %s",
            (total_bill, session["user_email"], total_bill),
        )
        if cursor.rowcount != 1:
            cursor.execute("SELECT Balance FROM userdata WHERE Email = %s", (session["user_email"],))
            row = cursor.fetchone()
            conn.rollback()
            if not row:
                return jsonify({"success": False, "message": "Account not found"}), 404
            return jsonify(
                {
                    "success": False,
                    "message": f"Insufficient balance. Required: ₹{total_bill:.2f}, Available: ₹{row[0]:.2f}",
                }
            ), 400

        now = datetime.datetime.now()
        for item in validated_items:
            cursor.execute(
                "INSERT INTO orders (Email, Item, Price, Quantity, Time) VALUES (%s, %s, %s, %s, %s)",
                (session["user_email"], item["name"], item["price"], item["quantity"], now),
            )
            cursor.execute(
                "UPDATE sale SET Quantity = Quantity + %s, revenue = revenue + %s WHERE No = %s",
                (item["quantity"], item["line_total"], item["id"]),
            )

        cursor.execute(
            """
            INSERT INTO transaction (email, transaction_date, amount, transaction_type, description, status)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                session["user_email"],
                now,
                -total_bill,
                "Order",
                f"Order placed - {len(validated_items)} items",
                "Completed",
            ),
        )

        points_earned = Decimal("0.00")
        if total_bill >= Decimal("100.00"):
            points_earned = (total_bill * Decimal("0.10")).quantize(Decimal("0.01"))
            cursor.execute(
                "UPDATE userdata SET Point = Point + %s WHERE Email = %s",
                (points_earned, session["user_email"]),
            )

        cursor.execute("SELECT fName, lName FROM userdata WHERE Email = %s", (session["user_email"],))
        user_details = cursor.fetchone()
        user_name = f"{user_details[0]} {user_details[1]}" if user_details else session["user_email"]

        conn.commit()

        # Build and send email receipt only after commit succeeds
        receipt_lines = [
            "=" * 43,
            "         Recess Bites Canteen",
            "             Official Receipt",
            "=" * 43,
            f"Customer: {user_name}",
            f"Email: {session['user_email']}",
            f"Date: {now.strftime('%d-%m-%Y %H:%M:%S')}",
            "-" * 43,
            f"{'Item':<15}{'Qty':<6}{'Price':<8}{'Total':<8}",
            "-" * 43,
        ]
        for item in validated_items:
            receipt_lines.append(
                f"{item['name']:<15}{item['quantity']:<6}₹{item['price']:<7}₹{item['line_total']:<7}"
            )
        receipt_lines.append("-" * 43)
        receipt_lines.append(f"{'Grand Total:':<27} ₹{total_bill:.2f}")
        if points_earned > 0:
            receipt_lines.append(f"You Earned RB Points: {points_earned}")
        receipt_lines.extend(["=" * 43, "        Thank you! Visit Again", "=" * 43])

        receipt_html = f"<pre>{escape(chr(10).join(receipt_lines))}</pre>"
        email_sent = send_email(
            session["user_email"],
            f"Recess Bites - Order Receipt (Total: ₹{total_bill:.2f})",
            receipt_html,
        )
        email_note = "Receipt sent to your email." if email_sent else "Order saved (email receipt unavailable)."

        if points_earned > 0:
            return jsonify(
                {
                    "success": True,
                    "message": f"Order placed successfully! Total: ₹{total_bill:.2f}. You earned {points_earned} RB points! {email_note}",
                    "points_earned": float(points_earned),
                }
            )
        return jsonify(
            {
                "success": True,
                "message": f"Order placed successfully! Total: ₹{total_bill:.2f}. {email_note}",
            }
        )
    except Exception as exc:
        conn.rollback()
        logger.error("Order processing error: %s", exc)
        return jsonify({"success": False, "message": "Error processing order. Please try again."}), 500
    finally:
        conn.close()


@app.route("/balance")
@user_required
def check_balance():
    conn = get_db_connection()
    if not conn:
        return jsonify({"error": "Database connection error"}), 500

    try:
        cursor = conn.cursor()
        cursor.execute("SELECT Balance, Point FROM userdata WHERE Email = %s", (session["user_email"],))
        result = cursor.fetchone()
        if not result:
            return jsonify({"error": "Account not found"}), 404
        return jsonify({"balance": float(result[0]), "points": float(result[1])})
    finally:
        conn.close()


@app.route("/deposit", methods=["POST"])
@user_required
def deposit_money():
    data = request.get_json(silent=True) or {}
    amount = parse_positive_float(data.get("amount"), max_value=50000)
    if amount is None:
        return jsonify({"success": False, "message": "Enter a valid amount between ₹0.01 and ₹50,000"}), 400

    conn = get_db_connection()
    if not conn:
        return jsonify({"success": False, "message": "Database connection error"}), 500

    try:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE userdata SET Balance = Balance + %s WHERE Email = %s",
            (Decimal(str(amount)), session["user_email"]),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return jsonify({"success": False, "message": "Account not found"}), 404

        cursor.execute(
            """
            INSERT INTO transaction (email, transaction_date, amount, transaction_type, description, status)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                session["user_email"],
                datetime.datetime.now(),
                Decimal(str(amount)),
                "Deposit",
                f"Money deposited: ₹{amount:.2f}",
                "Completed",
            ),
        )
        cursor.execute("SELECT Balance FROM userdata WHERE Email = %s", (session["user_email"],))
        row = cursor.fetchone()
        conn.commit()
        return jsonify(
            {
                "success": True,
                "message": f"₹{amount:.2f} deposited successfully!",
                "new_balance": float(row[0]),
            }
        )
    except Exception as exc:
        conn.rollback()
        logger.error("Deposit error: %s", exc)
        return jsonify({"success": False, "message": "Error processing deposit."}), 500
    finally:
        conn.close()


@app.route("/withdraw", methods=["POST"])
@user_required
def withdraw_money():
    data = request.get_json(silent=True) or {}
    amount = parse_positive_float(data.get("amount"), max_value=50000)
    if amount is None:
        return jsonify({"success": False, "message": "Enter a valid positive amount"}), 400

    conn = get_db_connection()
    if not conn:
        return jsonify({"success": False, "message": "Database connection error"}), 500

    try:
        cursor = conn.cursor()
        amt_dec = Decimal(str(amount))
        cursor.execute(
            "UPDATE userdata SET Balance = Balance - %s WHERE Email = %s AND Balance >= %s",
            (amt_dec, session["user_email"], amt_dec),
        )
        if cursor.rowcount != 1:
            cursor.execute("SELECT Balance FROM userdata WHERE Email = %s", (session["user_email"],))
            row = cursor.fetchone()
            conn.rollback()
            if not row:
                return jsonify({"success": False, "message": "Account not found"}), 404
            return jsonify({"success": False, "message": f"Insufficient balance. Available: ₹{row[0]:.2f}"}), 400

        cursor.execute(
            """
            INSERT INTO transaction (email, transaction_date, amount, transaction_type, description, status)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                session["user_email"],
                datetime.datetime.now(),
                -amt_dec,
                "Withdrawal",
                f"Money withdrawn: ₹{amount:.2f}",
                "Completed",
            ),
        )
        cursor.execute("SELECT Balance FROM userdata WHERE Email = %s", (session["user_email"],))
        row = cursor.fetchone()
        conn.commit()
        return jsonify(
            {
                "success": True,
                "message": f"₹{amount:.2f} withdrawn successfully!",
                "new_balance": float(row[0]),
            }
        )
    except Exception as exc:
        conn.rollback()
        logger.error("Withdrawal error: %s", exc)
        return jsonify({"success": False, "message": "Error processing withdrawal."}), 500
    finally:
        conn.close()


@app.route("/transfer", methods=["POST"])
@user_required
def transfer_money():
    data = request.get_json(silent=True) or {}
    recipient_email = str(data.get("recipient_email", "")).strip().lower()
    amount = parse_positive_float(data.get("amount"), max_value=50000)

    if not recipient_email or not EMAIL_REGEX.match(recipient_email):
        return jsonify({"success": False, "message": "Valid recipient email is required"}), 400
    if amount is None:
        return jsonify({"success": False, "message": "Enter a valid positive amount"}), 400
    if recipient_email == session["user_email"].lower():
        return jsonify({"success": False, "message": "Cannot transfer to yourself"}), 400

    conn = get_db_connection()
    if not conn:
        return jsonify({"success": False, "message": "Database connection error"}), 500

    try:
        cursor = conn.cursor()
        cursor.execute("SELECT Email FROM userdata WHERE Email = %s", (recipient_email,))
        recipient_row = cursor.fetchone()
        if not recipient_row:
            return jsonify({"success": False, "message": "Recipient email not found"}), 404

        amt_dec = Decimal(str(amount))
        cursor.execute(
            "UPDATE userdata SET Balance = Balance - %s WHERE Email = %s AND Balance >= %s",
            (amt_dec, session["user_email"], amt_dec),
        )
        if cursor.rowcount != 1:
            cursor.execute("SELECT Balance FROM userdata WHERE Email = %s", (session["user_email"],))
            row = cursor.fetchone()
            conn.rollback()
            if not row:
                return jsonify({"success": False, "message": "Account not found"}), 404
            return jsonify({"success": False, "message": f"Insufficient balance. Available: ₹{row[0]:.2f}"}), 400

        cursor.execute(
            "UPDATE userdata SET Balance = Balance + %s WHERE Email = %s",
            (amt_dec, recipient_row[0]),
        )

        now = datetime.datetime.now()
        cursor.execute(
            """
            INSERT INTO transaction (email, transaction_date, amount, transaction_type, description, status)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                session["user_email"],
                now,
                -amt_dec,
                "Transfer_Out",
                f"Transferred to {recipient_row[0]}",
                "Completed",
            ),
        )
        cursor.execute(
            """
            INSERT INTO transaction (email, transaction_date, amount, transaction_type, description, status)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                recipient_row[0],
                now,
                amt_dec,
                "Transfer_In",
                f"Received from {session['user_email']}",
                "Completed",
            ),
        )

        cursor.execute("SELECT Balance FROM userdata WHERE Email = %s", (session["user_email"],))
        new_balance = cursor.fetchone()[0]
        conn.commit()
        return jsonify(
            {
                "success": True,
                "message": f"₹{amount:.2f} transferred to {recipient_row[0]} successfully!",
                "new_balance": float(new_balance),
            }
        )
    except Exception as exc:
        conn.rollback()
        logger.error("Transfer error: %s", exc)
        return jsonify({"success": False, "message": "Error processing transfer."}), 500
    finally:
        conn.close()


@app.route("/order-history")
@user_required
def order_history():
    conn = get_db_connection()
    if not conn:
        flash("Database connection error.", "error")
        return redirect(url_for("user_dashboard"))

    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT Email, Item, Price, Quantity, Time FROM orders WHERE Email = %s ORDER BY Time DESC",
            (session["user_email"],),
        )
        orders = cursor.fetchall()
        return render_template("order_history.html", orders=orders)
    finally:
        conn.close()


@app.route("/transaction-history")
@user_required
def transaction_history():
    conn = get_db_connection()
    if not conn:
        flash("Database connection error.", "error")
        return redirect(url_for("user_dashboard"))

    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT email, transaction_date, amount FROM transaction WHERE email = %s ORDER BY transaction_date DESC",
            (session["user_email"],),
        )
        transactions = cursor.fetchall()
        return render_template("transaction_history.html", transactions=transactions)
    finally:
        conn.close()


@app.route("/reward-points")
@user_required
def reward_points():
    conn = get_db_connection()
    if not conn:
        flash("Database connection error.", "error")
        return redirect(url_for("user_dashboard"))

    try:
        cursor = conn.cursor()
        cursor.execute("SELECT Point FROM userdata WHERE Email = %s", (session["user_email"],))
        row = cursor.fetchone()
        points = float(row[0] or 0) if row else 0
        return render_template("reward_points.html", points=points)
    finally:
        conn.close()


@app.route("/redeem-points", methods=["POST"])
@user_required
def redeem_points():
    data = request.get_json(silent=True) or {}
    points_to_redeem = parse_positive_float(data.get("points"))
    if points_to_redeem is None:
        return jsonify({"success": False, "message": "Points must be greater than 0"}), 400

    conn = get_db_connection()
    if not conn:
        return jsonify({"success": False, "message": "Database connection error"}), 500

    try:
        cursor = conn.cursor()
        pts_dec = Decimal(str(points_to_redeem))
        cursor.execute(
            "UPDATE userdata SET Point = Point - %s, Balance = Balance + %s WHERE Email = %s AND Point >= %s",
            (pts_dec, pts_dec, session["user_email"], pts_dec),
        )
        if cursor.rowcount != 1:
            cursor.execute("SELECT Point FROM userdata WHERE Email = %s", (session["user_email"],))
            row = cursor.fetchone()
            conn.rollback()
            if not row:
                return jsonify({"success": False, "message": "Account not found"}), 404
            return jsonify({"success": False, "message": f"Insufficient points. Available: {row[0]}"}), 400

        cursor.execute(
            """
            INSERT INTO transaction (email, transaction_date, amount, transaction_type, description, status)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                session["user_email"],
                datetime.datetime.now(),
                pts_dec,
                "Deposit",
                f"Points redeemed: {points_to_redeem} points to ₹{points_to_redeem:.2f}",
                "Completed",
            ),
        )
        cursor.execute("SELECT Point, Balance FROM userdata WHERE Email = %s", (session["user_email"],))
        result = cursor.fetchone()
        conn.commit()
        return jsonify(
            {
                "success": True,
                "message": f"{points_to_redeem} points redeemed for ₹{points_to_redeem:.2f}!",
                "new_points": float(result[0]),
                "new_balance": float(result[1]),
            }
        )
    except Exception as exc:
        conn.rollback()
        logger.error("Redeem points error: %s", exc)
        return jsonify({"success": False, "message": "Error redeeming points."}), 500
    finally:
        conn.close()


@app.route("/feedback", methods=["GET", "POST"])
@user_required
def feedback():
    if request.method == "POST":
        overall_rating = request.form.get("overall_rating", "").strip()
        food_quality_rating = request.form.get("food_quality_rating", "").strip()
        service_speed_rating = request.form.get("service_speed_rating", "").strip()
        cleanliness_rating = request.form.get("cleanliness_rating", "").strip()
        staff_behavior_rating = request.form.get("staff_behavior_rating", "").strip()
        complaint_type = request.form.get("complaint_type", "").strip()
        priority = request.form.get("priority", "").strip()
        staff_name = request.form.get("staff_name", "").strip()
        complaint_text = request.form.get("complaint", "").strip()
        contact_preference = request.form.get("contact_preference", "No").strip()

        if not complaint_type or not priority or len(complaint_text) < 10:
            flash("Please fill in type, priority, and a description (at least 10 characters).", "error")
            return render_template("feedback.html")

        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "error")
            return render_template("feedback.html")

        try:
            cursor = conn.cursor()
            current_time = datetime.datetime.now()
            feedback_details = [
                f"Feedback from: {session['user_email']}",
                f"Date: {current_time.strftime('%d-%m-%Y %H:%M:%S')}",
                f"Type: {complaint_type}",
                f"Priority: {priority}",
            ]
            if overall_rating:
                feedback_details.append(f"Overall Rating: {overall_rating}/5 stars")

            ratings = []
            if food_quality_rating:
                ratings.append(f"Food Quality: {food_quality_rating}/5")
            if service_speed_rating:
                ratings.append(f"Service Speed: {service_speed_rating}/5")
            if cleanliness_rating:
                ratings.append(f"Cleanliness: {cleanliness_rating}/5")
            if staff_behavior_rating:
                ratings.append(f"Staff Behavior: {staff_behavior_rating}/5")
            if ratings:
                feedback_details.append(f"Category Ratings: {', '.join(ratings)}")
            if staff_name:
                feedback_details.append(f"Staff Member: {staff_name}")

            feedback_details.append(f"Contact Preference: {contact_preference}")
            clean_complaint_text = " ".join(complaint_text.split())
            feedback_details.append(f"Description: {clean_complaint_text}")

            cursor.execute(
                "INSERT INTO complaint (Name, Complaint, status) VALUES (%s, %s, %s)",
                (staff_name or complaint_type, "\n".join(feedback_details), "Pending"),
            )
            conn.commit()

            if priority == "High":
                flash("High priority feedback received! Our management team will address this urgently.", "success")
            elif priority == "Medium":
                flash("Thank you for your feedback! We will review this issue.", "success")
            else:
                flash("Thank you for your valuable feedback!", "success")
        except Exception as exc:
            conn.rollback()
            logger.error("Feedback submission error: %s", exc)
            flash("Error submitting feedback. Please try again.", "error")
        finally:
            conn.close()

    return render_template("feedback.html")


# =============================================================================
# ADMIN ROUTES
# =============================================================================

@app.route("/admin-dashboard")
@admin_required
def admin_dashboard():
    return render_template("admin/dashboard.html")


@app.route("/admin/total-sales")
@admin_required
def admin_total_sales():
    conn = get_db_connection()
    if not conn:
        flash("Database connection error.", "error")
        return redirect(url_for("admin_dashboard"))

    try:
        cursor = conn.cursor()
        cursor.execute("SELECT No, Item, Quantity, revenue FROM sale ORDER BY revenue DESC")
        sales = cursor.fetchall()
        cursor.execute("SELECT SUM(revenue) FROM sale")
        total = cursor.fetchone()[0] or 0
        return render_template("admin/total-sale.html", sales=sales, total=total)
    finally:
        conn.close()


@app.route("/admin/all-users")
@admin_required
def admin_all_users():
    conn = get_db_connection()
    if not conn:
        flash("Database connection error.", "error")
        return redirect(url_for("admin_dashboard"))

    try:
        cursor = conn.cursor()
        cursor.execute("SELECT Email, fName, lName, Balance, Point FROM userdata")
        users = cursor.fetchall()
        return render_template("admin/all-user.html", users=users)
    finally:
        conn.close()


@app.route("/admin/change-balance", methods=["GET", "POST"])
@admin_required
def admin_change_balance():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        try:
            new_balance = float(request.form.get("balance", ""))
        except (TypeError, ValueError):
            flash("Please enter a valid numeric balance.", "error")
            return render_template("admin/change-balance.html")

        if not math.isfinite(new_balance) or new_balance < 0:
            flash("Balance must be 0 or greater.", "error")
            return render_template("admin/change-balance.html")

        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "error")
            return render_template("admin/change-balance.html")

        try:
            cursor = conn.cursor()
            cursor.execute("SELECT Balance FROM userdata WHERE Email = %s", (email,))
            user = cursor.fetchone()
            if not user:
                flash("User not found.", "error")
                return render_template("admin/change-balance.html")

            bal_dec = Decimal(str(round(new_balance, 2)))
            diff = bal_dec - Decimal(str(user[0]))
            cursor.execute("UPDATE userdata SET Balance = %s WHERE Email = %s", (bal_dec, email))
            cursor.execute(
                """
                INSERT INTO transaction (email, transaction_date, amount, transaction_type, description, status)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    email,
                    datetime.datetime.now(),
                    diff,
                    "Admin_Adjustment",
                    f"Balance updated by admin to ₹{bal_dec:.2f}",
                    "Completed",
                ),
            )
            conn.commit()
            flash(f"Balance updated for {email} to ₹{bal_dec:.2f}.", "success")
        except Exception as exc:
            conn.rollback()
            logger.error("Balance update error: %s", exc)
            flash("Error updating balance.", "error")
        finally:
            conn.close()

    return render_template("admin/change-balance.html")


@app.route("/admin/complaints")
@admin_required
def admin_complaints():
    conn = get_db_connection()
    if not conn:
        flash("Database connection error.", "error")
        return redirect(url_for("admin_dashboard"))

    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id, Name, Complaint, status FROM complaint ORDER BY id DESC")
        raw_complaints = cursor.fetchall()

        processed_complaints = []
        for cid, name, full_text, status in raw_complaints:
            text = full_text or ""
            if "Description: " in text:
                desc_start = text.find("Description: ") + len("Description: ")
                description = text[desc_start:].strip()
            else:
                description = text.strip()
            processed_complaints.append((cid, name, text, description, status or "Pending"))

        return render_template("admin/complaints.html", complaints=processed_complaints)
    finally:
        conn.close()


@app.route("/admin/resolve-complaint", methods=["POST"])
@admin_required
def admin_resolve_complaint():
    data = request.get_json(silent=True) or {}
    try:
        complaint_id = int(data.get("complaint_id", 0))
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "Invalid complaint ID"}), 400
    if complaint_id <= 0:
        return jsonify({"success": False, "message": "Complaint ID is required"}), 400

    conn = get_db_connection()
    if not conn:
        return jsonify({"success": False, "message": "Database connection error"}), 500

    try:
        cursor = conn.cursor()
        cursor.execute("UPDATE complaint SET status = 'Resolved' WHERE id = %s", (complaint_id,))
        if cursor.rowcount == 0:
            conn.rollback()
            return jsonify({"success": False, "message": "Complaint not found"}), 404
        conn.commit()
        return jsonify({"success": True, "message": "Complaint marked as resolved!"})
    except Exception as exc:
        conn.rollback()
        logger.error("Resolve complaint error: %s", exc)
        return jsonify({"success": False, "message": "Error updating complaint."}), 500
    finally:
        conn.close()


@app.route("/admin/delete-complaint", methods=["POST"])
@admin_required
def admin_delete_complaint():
    data = request.get_json(silent=True) or {}
    try:
        complaint_id = int(data.get("complaint_id", 0))
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "Invalid complaint ID"}), 400
    if complaint_id <= 0:
        return jsonify({"success": False, "message": "Complaint ID is required"}), 400

    conn = get_db_connection()
    if not conn:
        return jsonify({"success": False, "message": "Database connection error"}), 500

    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM complaint WHERE id = %s", (complaint_id,))
        if cursor.rowcount == 0:
            conn.rollback()
            return jsonify({"success": False, "message": "Complaint not found"}), 404
        conn.commit()
        return jsonify({"success": True, "message": "Complaint deleted successfully"})
    except Exception as exc:
        conn.rollback()
        logger.error("Delete complaint error: %s", exc)
        return jsonify({"success": False, "message": "Error deleting complaint."}), 500
    finally:
        conn.close()


@app.route("/admin/delete-user", methods=["GET", "POST"])
@admin_required
def admin_delete_user():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        if not email:
            flash("Please enter an email address.", "error")
            return render_template("admin/delete-user.html")

        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "error")
            return render_template("admin/delete-user.html")

        try:
            cursor = conn.cursor()
            cursor.execute("SELECT fName, lName FROM userdata WHERE Email = %s", (email,))
            user = cursor.fetchone()
            if not user:
                flash("User not found.", "error")
                return render_template("admin/delete-user.html")

            cursor.execute("DELETE FROM orders WHERE Email = %s", (email,))
            cursor.execute("DELETE FROM transaction WHERE email = %s", (email,))
            cursor.execute("DELETE FROM complaint WHERE Complaint LIKE %s", (f"Feedback from: {email}%",))
            cursor.execute("DELETE FROM userdata WHERE Email = %s", (email,))
            conn.commit()

            send_email(
                email,
                "Account Deleted - Recess Bites",
                "Your account has been permanently deleted by the administrator.",
            )
            flash(f"User {email} ({user[0]} {user[1]}) has been successfully deleted.", "success")
        except Exception as exc:
            conn.rollback()
            logger.error("Delete user error: %s", exc)
            flash("Error deleting user.", "error")
        finally:
            conn.close()

    return render_template("admin/delete-user.html")


@app.route("/admin/edit-menu", methods=["GET", "POST"])
@admin_required
def admin_edit_menu():
    conn = get_db_connection()
    if not conn:
        flash("Database connection error.", "error")
        return redirect(url_for("admin_dashboard"))

    try:
        cursor = conn.cursor()

        if request.method == "POST":
            action = request.form.get("action")
            item_id = request.form.get("item_id")

            if action == "update" and item_id:
                new_name = request.form.get("new_name", "").strip()
                new_price_raw = request.form.get("new_price", "").strip()
                new_availability = request.form.get("new_availability", "").strip()

                try:
                    if new_price_raw:
                        parsed_price = parse_positive_float(new_price_raw)
                        if parsed_price is None:
                            flash("Price must be a valid positive number.", "error")
                            cursor.execute("SELECT No, Item, Price, Available FROM menu ORDER BY No")
                            return render_template("admin/edit-menu.html", menu_items=cursor.fetchall())
                        cursor.execute(
                            "UPDATE menu SET Price = %s WHERE No = %s",
                            (Decimal(str(parsed_price)), item_id),
                        )

                    if new_name:
                        cursor.execute("UPDATE menu SET Item = %s WHERE No = %s", (new_name, item_id))
                        cursor.execute("UPDATE sale SET Item = %s WHERE No = %s", (new_name, item_id))

                    if new_availability in {"Yes", "No"}:
                        cursor.execute(
                            "UPDATE menu SET Available = %s WHERE No = %s",
                            (new_availability, item_id),
                        )

                    conn.commit()
                    flash("Menu item updated successfully!", "success")
                except Exception as exc:
                    conn.rollback()
                    logger.error("Error updating menu: %s", exc)
                    flash("Error updating menu item.", "error")

            elif action == "add":
                item_name = request.form.get("item_name", "").strip()
                item_price_raw = request.form.get("item_price", "").strip()
                parsed_price = parse_positive_float(item_price_raw)

                if not item_name or parsed_price is None:
                    flash("Please provide a valid item name and positive price.", "error")
                else:
                    try:
                        cursor.execute(
                            "INSERT INTO menu (Item, Price, Available) VALUES (%s, %s, %s)",
                            (item_name, Decimal(str(parsed_price)), "Yes"),
                        )
                        cursor.execute("SELECT LAST_INSERT_ID()")
                        new_id = cursor.fetchone()[0]
                        cursor.execute(
                            "INSERT INTO sale (No, Item, Quantity, revenue) VALUES (%s, %s, %s, %s)",
                            (new_id, item_name, 0, Decimal("0.00")),
                        )
                        conn.commit()
                        flash(f'New menu item "{item_name}" added successfully!', "success")
                    except Exception as exc:
                        conn.rollback()
                        logger.error("Error adding menu item: %s", exc)
                        flash("Error adding menu item (name may already exist).", "error")

        cursor.execute("SELECT No, Item, Price, Available FROM menu ORDER BY No")
        menu_items = cursor.fetchall()
        return render_template("admin/edit-menu.html", menu_items=menu_items)
    finally:
        conn.close()


@app.route("/admin/specific-user", methods=["GET", "POST"])
@admin_required
def admin_specific_user():
    user_data = None
    user_orders = None
    user_transactions = None

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        if not email:
            flash("Please enter an email address.", "error")
            return render_template("admin/specific-user.html")

        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "error")
            return render_template("admin/specific-user.html")

        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT Email, fName, lName, Balance, Point FROM userdata WHERE Email = %s",
                (email,),
            )
            user_data = cursor.fetchone()
            if user_data:
                cursor.execute(
                    "SELECT Email, Item, Price, Quantity, Time FROM orders WHERE Email = %s ORDER BY Time DESC LIMIT 10",
                    (email,),
                )
                user_orders = cursor.fetchall()
                cursor.execute(
                    "SELECT transaction_date, amount, transaction_type, description FROM transaction WHERE email = %s ORDER BY transaction_date DESC LIMIT 10",
                    (email,),
                )
                user_transactions = cursor.fetchall()
            else:
                flash("User not found.", "error")
        finally:
            conn.close()

    return render_template(
        "admin/specific-user.html",
        user_data=user_data,
        user_orders=user_orders,
        user_transactions=user_transactions,
    )


if __name__ == "__main__":
    from config import print_startup_info, validate_config

    if validate_config():
        init_db()
        print_startup_info()
        print("\nStarting Recess Bites Server...\n")
        app.run(
            debug=APP_CONFIG["debug"],
            host=APP_CONFIG["host"],
            port=APP_CONFIG["port"],
        )
    else:
        print("Configuration validation failed. Please check your setup.")
