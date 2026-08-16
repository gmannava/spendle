from __future__ import annotations

import hashlib
import re
import sqlite3
from difflib import SequenceMatcher
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

import pandas as pd

DB_PATH = Path("spendle.db")

CATEGORY_TREE = {
    "Dining": ["Breakfast", "Lunch", "Dinner", "Snacks", "Coffee", "Food Delivery"],
    "Groceries": ["Supermarket", "Online Grocery", "Household Grocery"],
    "Bills & Utilities": ["Electricity", "Water", "Gas", "Internet", "Mobile", "OTT/Subscriptions"],
    "Housing": ["Rent", "Maintenance", "Repairs", "Society/Association"],
    "Transport": ["Fuel", "Taxi/Ride Sharing", "Public Transport", "Parking", "Vehicle Maintenance"],
    "Shopping": ["Clothing", "Electronics", "Home", "Online Shopping", "Personal"],
    "Health": ["Pharmacy", "Doctor", "Hospital", "Fitness"],
    "Travel": ["Flights", "Hotels", "Travel"],
    "Financial": ["Insurance", "Bank Charges", "EMI", "Investments"],
    "Income": ["Income"],
    "Transfers": ["Transfers"],
    "Refunds": ["Refunds"],
    "Cash withdrawals": ["Cash withdrawals"],
    "Uncategorized": ["Uncategorized"],
}

MERCHANT_RULES = [
    (r"zomato|swiggy|uber eats|doordash", "Dining", "Food Delivery"),
    (r"starbucks|coffee|cafe|chai", "Dining", "Coffee"),
    (r"restaurant|hotel .* dining|pizza|burger|kfc|mcdonald", "Dining", "Dinner"),
    (r"bigbasket|blinkit|zepto|instamart", "Groceries", "Online Grocery"),
    (r"dmart|reliance fresh|supermarket|grocery|spencer", "Groceries", "Supermarket"),
    (r"netflix|prime video|hotstar|spotify|youtube", "Bills & Utilities", "OTT/Subscriptions"),
    (r"electricity|bescom|tata power|adani electricity", "Bills & Utilities", "Electricity"),
    (r"jio|airtel|vodafone|vi prepaid", "Bills & Utilities", "Mobile"),
    (r"act fibernet|broadband|internet", "Bills & Utilities", "Internet"),
    (r"uber|ola|rapido", "Transport", "Taxi/Ride Sharing"),
    (r"indian oil|iocl|hpcl|bharat petroleum|fuel", "Transport", "Fuel"),
    (r"amazon|flipkart|myntra|ajio", "Shopping", "Online Shopping"),
    (r"pharmacy|apollo|medplus|1mg", "Health", "Pharmacy"),
    (r"insurance|lic |hdfc ergo|policybazaar", "Financial", "Insurance"),
    (r"emi|loan repayment", "Financial", "EMI"),
    (r"atm|cash withdrawal", "Cash withdrawals", "Cash withdrawals"),
    (r"salary|payroll", "Income", "Income"),
    (r"refund|reversal", "Refunds", "Refunds"),
    (r"upi.*(?:transfer|to self)|neft|imps|rtgs", "Transfers", "Transfers"),
]

# These are intentionally suggestions rather than automatic rules: they give the
# user a useful starting point for merchants that are less universally reliable.
SUGGESTION_HINTS = [
    (r"cult[ .]?fit|gym|yoga|pilates|fitness", "Health", "Fitness", "Merchant looks like a fitness provider"),
    (r"third wave|blue tokai|sleepy owl|coffee day", "Dining", "Coffee", "Merchant looks like a coffee shop"),
    (r"nature'?s basket|reliance smart|more supermarket|supermart", "Groceries", "Supermarket", "Merchant looks like a supermarket"),
    (r"barbeque nation|domino'?s|subway|biryani|restaurant", "Dining", "Dinner", "Merchant looks like a restaurant"),
    (r"irctc|makemytrip|cleartrip|goibibo", "Travel", "Travel", "Merchant looks like a travel booking provider"),
    (r"indigo|air india|vistara|spicejet|airlines", "Travel", "Flights", "Merchant looks like an airline"),
    (r"urban company|ikea|pepperfry|home centre", "Shopping", "Home", "Merchant looks like a home provider"),
]

ALIASES = {
    "date": ["date", "transaction date", "txn date", "value date", "posted date"],
    "description": ["description", "narration", "particulars", "transaction details", "remarks", "merchant"],
    "amount": ["amount", "transaction amount", "txn amount"],
    "debit": ["debit", "withdrawal", "dr", "debits"],
    "credit": ["credit", "deposit", "cr", "credits"],
    "account": ["account", "account name", "account number", "card", "card number", "cardholder", "holder", "source"],
    "merchant": ["merchant", "payee", "vendor", "narration"],
    "family_member": ["family member", "family_member", "cardholder", "account holder", "holder"],
    "transaction_type": ["transaction type", "transaction_type", "type", "txn type"],
    "transaction_id": ["transaction id", "transaction_id", "txn id", "reference number", "reference no"],
}


def connect():
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def setup_db():
    with connect() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS imports (
          id INTEGER PRIMARY KEY, filename TEXT, imported_at TEXT, total_rows INTEGER,
          added_rows INTEGER, skipped_rows INTEGER, ambiguous_rows INTEGER
        );
        CREATE TABLE IF NOT EXISTS transactions (
          id INTEGER PRIMARY KEY, import_id INTEGER, txn_date TEXT, merchant TEXT,
          description TEXT, amount REAL, direction TEXT, category TEXT, subcategory TEXT,
          family_member TEXT, account TEXT, fingerprint TEXT UNIQUE, raw_data TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS merchant_rules (
          merchant_key TEXT PRIMARY KEY, category TEXT, subcategory TEXT, family_member TEXT
        );
        """)


def read_statement(uploaded_file) -> pd.DataFrame:
    data = uploaded_file.getvalue()
    if uploaded_file.name.lower().endswith(".csv"):
        return pd.read_csv(BytesIO(data), dtype=str, encoding_errors="replace")
    return pd.read_excel(BytesIO(data), dtype=str)


def detect_columns(df: pd.DataFrame) -> dict[str, str | None]:
    clean = {str(c).lower().strip(): c for c in df.columns}
    result = {}
    for field, choices in ALIASES.items():
        result[field] = next((clean[c] for c in choices if c in clean), None)
    if not result["description"]:
        result["description"] = df.columns[1] if len(df.columns) > 1 else df.columns[0]
    if not result["date"]:
        for col in df.columns:
            if pd.to_datetime(df[col], errors="coerce", dayfirst=True).notna().mean() > 0.6:
                result["date"] = col
                break
    return result


def clean_amount(value) -> float:
    if value is None or pd.isna(value): return 0.0
    text = str(value).replace(",", "").replace("₹", "").replace("Rs.", "").strip()
    negative = "(" in text and ")" in text
    text = re.sub(r"[^0-9.\-]", "", text)
    try: return -abs(float(text)) if negative else float(text)
    except ValueError: return 0.0


def merchant_from(description: str) -> str:
    text = re.sub(r"(?i)upi[-/ ]|pos[-/ ]|card[-/ ]|purchase[-/ ]|payment[-/ ]", " ", description)
    text = re.sub(r"\b\d{6,}\b|[^a-zA-Z0-9 &.-]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    words = text.split()
    return " ".join(words[:4]).title() if words else "Unknown merchant"


def merchant_key(merchant: str) -> str:
    return re.sub(r"[^a-z0-9]", "", merchant.lower())[:50]


def categorise(merchant: str, description: str, amount: float, direction: str, rules: dict, transaction_type=""):
    key = merchant_key(merchant)
    if key in rules:
        r = rules[key]
        return r["category"], r["subcategory"], r["family_member"] or "Household / Shared"
    kind = str(transaction_type).lower()
    if "investment" in kind:
        return "Financial", "Investments", "Household / Shared"
    if "refund" in kind:
        return "Refunds", "Refunds", "Household / Shared"
    if "income" in kind:
        return "Income", "Income", "Household / Shared"
    if direction == "credit":
        return ("Refunds", "Refunds", "Household / Shared") if "refund" in description.lower() else ("Income", "Income", "Household / Shared")
    text = f"{merchant} {description}".lower()
    for pattern, category, subcategory in MERCHANT_RULES:
        if re.search(pattern, text): return category, subcategory, "Household / Shared"
    return "Uncategorized", "Uncategorized", "Household / Shared"


def normalize(df: pd.DataFrame, mapping: dict, account_override="") -> pd.DataFrame:
    dates = pd.to_datetime(df[mapping["date"]], errors="coerce", dayfirst=True) if mapping.get("date") else pd.Series(pd.NaT, index=df.index)
    descriptions = df[mapping["description"]].fillna("").astype(str)
    debit = df[mapping["debit"]].map(clean_amount) if mapping.get("debit") else pd.Series(0.0, index=df.index)
    credit = df[mapping["credit"]].map(clean_amount) if mapping.get("credit") else pd.Series(0.0, index=df.index)
    raw_amount = df[mapping["amount"]].map(clean_amount) if mapping.get("amount") else pd.Series(0.0, index=df.index)
    # Statements with separate debit/credit columns need the positive value from
    # either column; a single signed amount column is the final fallback.
    amounts = debit.abs().where(debit.abs() > 0, credit.abs())
    amounts = amounts.where(amounts > 0, raw_amount.abs())
    direction = pd.Series("debit", index=df.index)
    direction = direction.mask(credit.abs() > 0, "credit")
    direction = direction.mask((raw_amount < 0) & (credit.abs() == 0), "credit")
    accounts = df[mapping["account"]].fillna("").astype(str) if mapping.get("account") else pd.Series(account_override, index=df.index)
    supplied_merchants = df[mapping["merchant"]].fillna("").astype(str) if mapping.get("merchant") else pd.Series("", index=df.index)
    members = df[mapping["family_member"]].fillna("Household / Shared").astype(str) if mapping.get("family_member") else pd.Series("Household / Shared", index=df.index)
    kinds = df[mapping["transaction_type"]].fillna("").astype(str) if mapping.get("transaction_type") else pd.Series("", index=df.index)
    txn_ids = df[mapping["transaction_id"]].fillna("").astype(str) if mapping.get("transaction_id") else pd.Series("", index=df.index)
    kind_lower = kinds.str.lower()
    direction = direction.mask(kind_lower.str.contains("income|refund|credit", regex=True), "credit")
    direction = direction.mask(kind_lower.str.contains("expense|investment|debit", regex=True), "debit")
    output = pd.DataFrame({"txn_date": dates.dt.date.astype(str), "description": descriptions, "amount": amounts,
                           "direction": direction, "account": accounts, "family_member": members, "transaction_type": kinds, "transaction_id": txn_ids})
    output = output[(output.txn_date != "NaT") & (output.description.str.len() > 0) & (output.amount > 0)].copy()
    output["merchant"] = supplied_merchants.where(supplied_merchants.str.strip().ne(""), output.description.map(merchant_from))
    return output


def import_transactions(normalized: pd.DataFrame, filename: str) -> dict:
    setup_db()
    with connect() as con:
        rules = {r["merchant_key"]: r for r in con.execute("SELECT * FROM merchant_rules")}
        cur = con.execute("INSERT INTO imports(filename, imported_at, total_rows, added_rows, skipped_rows, ambiguous_rows) VALUES (?, ?, ?, 0, 0, 0)",
                          (filename, datetime.now().isoformat(timespec="seconds"), len(normalized)))
        import_id = cur.lastrowid
        added = skipped = ambiguous = 0
        for _, row in normalized.iterrows():
            cat, sub, member = categorise(row.merchant, row.description, row.amount, row.direction, rules, row.transaction_type)
            if str(row.family_member).strip() and str(row.family_member).lower() not in {"nan", "none"}:
                member = row.family_member.strip()
            # Prefer a statement-provided identifier. Otherwise use a stable
            # composite fingerprint suitable for generic bank exports.
            identity = str(row.transaction_id).strip()
            fingerprint_source = f"id|{identity}|{row.account}" if identity else f"row|{row.txn_date}|{row.amount:.2f}|{row.direction}|{merchant_key(row.merchant)}|{row.account}"
            fingerprint = hashlib.sha256(fingerprint_source.encode()).hexdigest()
            # Same-day, same-value rows with a different merchant/account often
            # come from overlapping statement exports. Keep them, but surface the
            # count to the user rather than silently deciding they are duplicates.
            possible_match = con.execute(
                "SELECT 1 FROM transactions WHERE txn_date=? AND amount=? AND direction=? AND fingerprint<>? LIMIT 1",
                (row.txn_date, float(row.amount), row.direction, fingerprint),
            ).fetchone()
            if possible_match:
                ambiguous += 1
            try:
                con.execute("""INSERT INTO transactions(import_id,txn_date,merchant,description,amount,direction,category,subcategory,family_member,account,fingerprint,raw_data)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", (import_id,row.txn_date,row.merchant,row.description,row.amount,row.direction,cat,sub,member,row.account,fingerprint,row.description))
                added += 1
            except sqlite3.IntegrityError: skipped += 1
        con.execute("UPDATE imports SET added_rows=?, skipped_rows=?, ambiguous_rows=? WHERE id=?", (added, skipped, ambiguous, import_id))
    return {"total": len(normalized), "added": added, "skipped": skipped, "ambiguous": ambiguous}


def transactions_df() -> pd.DataFrame:
    setup_db()
    with connect() as con: return pd.read_sql_query("SELECT * FROM transactions ORDER BY txn_date DESC, id DESC", con, parse_dates=["txn_date"])


def imports_df() -> pd.DataFrame:
    setup_db()
    with connect() as con:
        return pd.read_sql_query(
            "SELECT id, filename, imported_at, total_rows, added_rows, skipped_rows, ambiguous_rows FROM imports ORDER BY id DESC",
            con,
            parse_dates=["imported_at"],
        )


def import_preview_df(import_id: int) -> pd.DataFrame:
    setup_db()
    with connect() as con:
        return pd.read_sql_query(
            """SELECT txn_date, merchant, description, amount, direction, category, subcategory, family_member, account
               FROM transactions WHERE import_id=? ORDER BY txn_date DESC, id DESC""",
            con,
            params=(int(import_id),),
            parse_dates=["txn_date"],
        )


def reset_database() -> int:
    """Remove all locally stored Spendle imports, transactions, and learned rules."""
    setup_db()
    with connect() as con:
        count = con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        con.execute("DELETE FROM transactions")
        con.execute("DELETE FROM imports")
        con.execute("DELETE FROM merchant_rules")
    return count


def suggest_uncategorized(transactions: pd.DataFrame) -> pd.DataFrame:
    """Return one explainable best-effort category candidate per uncategorized debit."""
    columns = ["id", "merchant", "description", "amount", "suggested_category", "suggested_subcategory", "confidence", "reason"]
    if transactions.empty:
        return pd.DataFrame(columns=columns)
    unknown = transactions[(transactions.category == "Uncategorized") & (transactions.direction == "debit")]
    known = transactions[(transactions.category != "Uncategorized") & (transactions.direction == "debit")]
    candidates = []
    for _, row in unknown.iterrows():
        text = f"{row.merchant} {row.description}".lower()
        suggestion = None
        for pattern, category, subcategory, reason in SUGGESTION_HINTS:
            if re.search(pattern, text):
                suggestion = (category, subcategory, "High", reason)
                break
        if suggestion is None and not known.empty:
            best_score, best = 0.0, None
            for _, reference in known.iterrows():
                # Merchant similarity is more meaningful than amount/date when
                # proposing a classification; descriptions provide a fallback.
                target = merchant_key(str(row.merchant)) or merchant_key(str(row.description))
                source = merchant_key(str(reference.merchant)) or merchant_key(str(reference.description))
                score = SequenceMatcher(None, target, source).ratio()
                if score > best_score:
                    best_score, best = score, reference
            if best is not None and best_score >= 0.62:
                confidence = "High" if best_score >= 0.82 else "Medium"
                suggestion = (best.category, best.subcategory, confidence, f"Similar to your classified merchant “{best.merchant}”")
        if suggestion:
            candidates.append({
                "id": row.id, "merchant": row.merchant, "description": row.description, "amount": row.amount,
                "suggested_category": suggestion[0], "suggested_subcategory": suggestion[1],
                "confidence": suggestion[2], "reason": suggestion[3],
            })
    return pd.DataFrame(candidates, columns=columns)


def update_transaction(txn_id, category, subcategory, family_member, remember=True):
    with connect() as con:
        row = con.execute("SELECT merchant FROM transactions WHERE id=?", (int(txn_id),)).fetchone()
        con.execute("UPDATE transactions SET category=?, subcategory=?, family_member=? WHERE id=?", (category, subcategory, family_member, int(txn_id)))
        if remember and row:
            con.execute("INSERT OR REPLACE INTO merchant_rules VALUES (?,?,?,?)", (merchant_key(row["merchant"]), category, subcategory, family_member))
