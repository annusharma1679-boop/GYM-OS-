
from flask import Flask, render_template, request, redirect, url_for, flash
import sqlite3
from datetime import date, timedelta
from pathlib import Path

app = Flask(__name__)
app.secret_key = "fitmanager-dev-key"

DB_PATH = Path(__file__).with_name("gym.db")


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def add_months(start_date, months):
    month_index = start_date.month - 1 + months
    year = start_date.year + month_index // 12
    month = month_index % 12 + 1

    import calendar
    day = min(start_date.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def plan_months(plan):
    plans = {
        "Monthly": 1,
        "Quarterly": 3,
        "Half-Yearly": 6,
        "Yearly": 12
    }
    return plans.get(plan)


def init_db():
    conn = get_db()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            phone TEXT NOT NULL,
            joining_date TEXT NOT NULL,
            plan TEXT NOT NULL,
            fees REAL NOT NULL,
            expiry_date TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS memberships (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            member_id INTEGER NOT NULL,
            plan TEXT NOT NULL,
            fees REAL NOT NULL,
            start_date TEXT NOT NULL,
            expiry_date TEXT NOT NULL,
            created_at TEXT NOT NULL,
            pending_override REAL,
            FOREIGN KEY (member_id) REFERENCES members(id)
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            member_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            payment_mode TEXT NOT NULL,
            payment_date TEXT NOT NULL,
            FOREIGN KEY (member_id) REFERENCES members(id)
        )
    """)

    # Safe migration for existing databases.
    membership_columns = [
        row["name"]
        for row in conn.execute(
            "PRAGMA table_info(memberships)"
        ).fetchall()
    ]

    if "pending_override" not in membership_columns:
        conn.execute("""
            ALTER TABLE memberships
            ADD COLUMN pending_override REAL
        """)

    payment_columns = [
        row["name"]
        for row in conn.execute(
            "PRAGMA table_info(payments)"
        ).fetchall()
    ]

    if "membership_id" not in payment_columns:
        conn.execute("""
            ALTER TABLE payments
            ADD COLUMN membership_id INTEGER
        """)

    # Migrate old members into memberships only once.
    old_members = conn.execute("""
        SELECT * FROM members
        WHERE id NOT IN (
            SELECT member_id FROM memberships
        )
    """).fetchall()

    for member in old_members:
        cursor = conn.execute("""
            INSERT INTO memberships
            (member_id, plan, fees, start_date, expiry_date, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            member["id"],
            member["plan"],
            member["fees"],
            member["joining_date"],
            member["expiry_date"],
            member["joining_date"]
        ))

        conn.execute("""
            UPDATE payments
            SET membership_id = ?
            WHERE member_id = ? AND membership_id IS NULL
        """, (cursor.lastrowid, member["id"]))

    conn.commit()
    conn.close()


@app.route("/")
def home():
    conn = get_db()
    today = date.today().isoformat()

    members = conn.execute("""
        SELECT
            m.*,
            ms.id AS membership_id,
            ms.plan AS current_plan,
            ms.fees AS current_fees,
            ms.start_date AS current_start_date,
            ms.expiry_date AS current_expiry_date,
            COALESCE(SUM(p.amount), 0) AS paid_amount,
            COALESCE(
                ms.pending_override,
                MAX(ms.fees - COALESCE(SUM(p.amount), 0), 0)
            ) AS pending_amount
        FROM members m
        LEFT JOIN memberships ms ON ms.id = (
            SELECT MAX(id)
            FROM memberships
            WHERE member_id = m.id
        )
        LEFT JOIN payments p ON p.membership_id = ms.id
        GROUP BY m.id
        ORDER BY m.id DESC
    """).fetchall()

    total_members = len(members)

    active_members = sum(
        1 for m in members
        if m["current_expiry_date"] and m["current_expiry_date"] >= today
    )

    expired_members = total_members - active_members

    total_fees = sum(m["current_fees"] or 0 for m in members)

    total_pending = sum(
        max(m["pending_amount"] or 0, 0)
        for m in members
    )

    total_collected = conn.execute("""
        SELECT COALESCE(SUM(amount), 0)
        FROM payments
    """).fetchone()[0]

    payments = conn.execute("""
        SELECT p.*, m.name, m.phone
        FROM payments p
        JOIN members m ON p.member_id = m.id
        ORDER BY p.id DESC
    """).fetchall()

    renewals = conn.execute("""
        SELECT ms.*, m.name, m.phone
        FROM memberships ms
        JOIN members m ON ms.member_id = m.id
        ORDER BY ms.id DESC
    """).fetchall()

    conn.close()

    return render_template(
        "index.html",
        members=members,
        payments=payments,
        renewals=renewals,
        total_members=total_members,
        active_members=active_members,
        expired_members=expired_members,
        total_fees=total_fees,
        total_collected=total_collected,
        total_pending=total_pending,
        today=today
    )


@app.route("/add_member", methods=["POST"])
def add_member():
    name = request.form.get("name", "").strip()
    phone = request.form.get("phone", "").strip()
    joining_date = request.form.get("joining_date", "")
    plan = request.form.get("plan", "")
    fees = request.form.get("fees", "")
    expiry_date = request.form.get("expiry_date", "")

    if not all([name, phone, joining_date, plan, fees, expiry_date]):
        flash("Please fill all the fields.", "error")
        return redirect(url_for("home"))

    if not phone.isdigit() or len(phone) != 10:
        flash("Enter a valid 10-digit mobile number.", "error")
        return redirect(url_for("home"))

    try:
        fees = float(fees)
        start = date.fromisoformat(joining_date)
        end = date.fromisoformat(expiry_date)

        if fees <= 0 or end < start:
            raise ValueError

    except (ValueError, TypeError):
        flash("Check the fees and membership dates.", "error")
        return redirect(url_for("home"))

    conn = get_db()

    existing = conn.execute(
        "SELECT id FROM members WHERE phone = ?",
        (phone,)
    ).fetchone()

    if existing:
        conn.close()
        flash("This mobile number already exists.", "error")
        return redirect(url_for("home"))

    cursor = conn.execute("""
        INSERT INTO members
        (name, phone, joining_date, plan, fees, expiry_date)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (name, phone, joining_date, plan, fees, expiry_date))

    member_id = cursor.lastrowid

    conn.execute("""
        INSERT INTO memberships
        (member_id, plan, fees, start_date, expiry_date, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        member_id, plan, fees,
        joining_date, expiry_date, joining_date
    ))

    conn.commit()
    conn.close()

    flash("Member added successfully!", "success")
    return redirect(url_for("home"))


@app.route("/add_payment", methods=["POST"])
def add_payment():
    try:
        member_id = int(request.form.get("member_id", ""))
        amount = float(request.form.get("amount", ""))

        pending_value = request.form.get("pending_amount", "").strip()

        if not pending_value:
            raise ValueError

        pending_amount = float(pending_value)

        payment_mode = request.form.get("payment_mode", "")

        payment_date = date.fromisoformat(
            request.form.get("payment_date", "")
        )

        if (
            amount <= 0
            or pending_amount < 0
            or payment_mode not in ["Cash", "UPI"]
        ):
            raise ValueError

    except (ValueError, TypeError):
        flash("Please enter valid payment details.", "error")
        return redirect(url_for("home"))


    conn = get_db()

    membership = conn.execute("""
        SELECT id, fees
        FROM memberships
        WHERE member_id = ?
        ORDER BY id DESC
        LIMIT 1
    """, (member_id,)).fetchone()

    if not membership:
        conn.close()
        flash("Membership not found.", "error")
        return redirect(url_for("home"))

    # Prevent payment from exceeding the pending amount.
    if amount > pending_amount:
        conn.close()
        flash("Payment cannot be greater than pending amount.", "error")
        return redirect(url_for("home"))

    already_paid = conn.execute("""
        SELECT COALESCE(SUM(amount), 0)
        FROM payments
        WHERE membership_id = ?
    """, (membership["id"],)).fetchone()[0]

    # Check that the displayed pending amount is still current.
    saved_override = conn.execute("""
        SELECT pending_override
        FROM memberships
        WHERE id = ?
    """, (membership["id"],)).fetchone()[0]

    actual_pending = (
        saved_override
        if saved_override is not None
        else max(membership["fees"] - already_paid, 0)
    )

    if abs(actual_pending - pending_amount) > 0.009:
        conn.close()
        flash("Pending amount has changed. Refresh and try again.", "error")
        return redirect(url_for("home"))

    remaining_pending = round(pending_amount - amount, 2)

    conn.execute("""
        INSERT INTO payments
        (member_id, membership_id, amount, payment_mode, payment_date)
        VALUES (?, ?, ?, ?, ?)
    """, (
        member_id,
        membership["id"],
        amount,
        payment_mode,
        payment_date.isoformat()
    ))

    # Save manually adjusted pending balance after this payment.
    conn.execute("""
        UPDATE memberships
        SET pending_override = ?
        WHERE id = ?
    """, (remaining_pending, membership["id"]))

    conn.commit()
    conn.close()

    flash(
        f"Payment recorded! Remaining pending: ₹{remaining_pending:.2f}",
        "success"
    )
    return redirect(url_for("home"))


@app.route("/renew_member", methods=["POST"])
def renew_member():
    try:
        member_id = int(request.form.get("member_id", ""))
        plan = request.form.get("plan", "")
        fees = float(request.form.get("fees", ""))

        if fees <= 0:
            raise ValueError

        months = plan_months(plan)
        if not months:
            raise ValueError

    except (ValueError, TypeError):
        flash("Please enter valid renewal details.", "error")
        return redirect(url_for("home"))

    conn = get_db()

    member = conn.execute(
        "SELECT * FROM members WHERE id = ?",
        (member_id,)
    ).fetchone()

    if not member:
        conn.close()
        flash("Member not found.", "error")
        return redirect(url_for("home"))

    current = conn.execute("""
        SELECT expiry_date
        FROM memberships
        WHERE member_id = ?
        ORDER BY id DESC
        LIMIT 1
    """, (member_id,)).fetchone()

    today = date.today()

    if current:
        old_expiry = date.fromisoformat(current["expiry_date"])
        start_date = (
            old_expiry + timedelta(days=1)
            if old_expiry >= today
            else today
        )
    else:
        start_date = today

    expiry_date = add_months(start_date, months) - timedelta(days=1)

    conn.execute("""
        INSERT INTO memberships
        (member_id, plan, fees, start_date, expiry_date, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        member_id,
        plan,
        fees,
        start_date.isoformat(),
        expiry_date.isoformat(),
        today.isoformat()
    ))

    conn.execute("""
        UPDATE members
        SET plan = ?, fees = ?, joining_date = ?, expiry_date = ?
        WHERE id = ?
    """, (
        plan,
        fees,
        start_date.isoformat(),
        expiry_date.isoformat(),
        member_id
    ))

    conn.commit()
    conn.close()

    flash(
        f"Membership renewed! New expiry date: {expiry_date.isoformat()}",
        "success"
    )
    return redirect(url_for("home"))


@app.route("/delete_member/<int:member_id>", methods=["POST"])
def delete_member(member_id):
    conn = get_db()

    conn.execute(
        "DELETE FROM payments WHERE member_id = ?",
        (member_id,)
    )

    conn.execute(
        "DELETE FROM memberships WHERE member_id = ?",
        (member_id,)
    )

    conn.execute(
        "DELETE FROM members WHERE id = ?",
        (member_id,)
    )

    conn.commit()
    conn.close()

    flash("Member and associated records deleted.", "success")
    return redirect(url_for("home"))


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
