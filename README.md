# Spendle

Spendle is a local-first Streamlit app that turns CSV and XLSX bank or credit-card statements into understandable spending trends, categories, recurring expenses, and explainable alerts.

## Run it

```bash
uv sync
uv run streamlit run app.py
```

All imported data is stored locally in `spendle.db` (which is excluded from git).

## Statement support

Upload generic CSV or XLSX statements. Spendle detects common date, description, amount, debit, credit, account/cardholder and balance columns. You can review the detected mapping before import and correct any transaction classification from the Transactions page; future matching merchants will use your correction.
