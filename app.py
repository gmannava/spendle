from __future__ import annotations

import calendar
from datetime import date

import pandas as pd
import plotly.express as px
import streamlit as st

from spendle_core import CATEGORY_TREE, detect_columns, import_preview_df, import_transactions, imports_df, normalize, read_statement, reset_database, setup_db, suggest_uncategorized, transactions_df, update_transaction

st.set_page_config(page_title="Spendle", page_icon="₹", layout="wide")
setup_db()

st.markdown("""<style>
 .stApp { background: #fbfcfa; } .block-container { max-width: 1350px; padding-top: 2.2rem; }
 [data-testid='stMetric'] { background:#fff; border:1px solid #e7ebe5; padding:18px; border-radius:14px; }
 .spendle-brand {font-size:2.25rem;font-weight:750;letter-spacing:-.06em;color:#173c31} .muted {color:#69736c}
</style>""", unsafe_allow_html=True)

def money(value): return f"₹{value:,.0f}"

def filtered_data(df):
    with st.sidebar:
        st.markdown("### Filters")
        if df.empty: return df
        min_d, max_d = df.txn_date.min().date(), df.txn_date.max().date()
        dates = st.date_input("Transaction period", (min_d, max_d), min_value=min_d, max_value=max_d)
        cats = st.multiselect("Categories", sorted(df.category.unique()))
        people = st.multiselect("Family members", sorted(df.family_member.unique()))
        accounts = st.multiselect("Accounts / sources", sorted(df.account.fillna("").unique()))
    result = df.copy()
    if len(dates) == 2: result = result[result.txn_date.dt.date.between(dates[0], dates[1])]
    if cats: result = result[result.category.isin(cats)]
    if people: result = result[result.family_member.isin(people)]
    if accounts: result = result[result.account.isin(accounts)]
    return result

def go_to_upload():
    st.session_state["page"] = "Upload"


def reset_and_go_to_upload():
    removed = reset_database()
    st.session_state["confirm_reset"] = False
    st.session_state["page"] = "Upload"
    st.session_state["reset_message"] = f"Removed {removed:,} transactions. Start with a fresh upload."


def no_data():
    st.info("Upload a CSV or XLSX statement to start building your spending picture.")
    st.button("Go to Upload", type="primary", on_click=go_to_upload)

def dashboard(df):
    st.markdown('<div class="spendle-brand">Spendle</div><div class="muted">Your household spending, explained.</div>', unsafe_allow_html=True)
    if df.empty: return no_data()
    data = filtered_data(df)
    spend = data[data.direction == "debit"].copy()
    if spend.empty: return st.info("No debit transactions match these filters.")
    latest_month = spend.txn_date.max().to_period("M")
    this = spend[spend.txn_date.dt.to_period("M") == latest_month].amount.sum()
    prev = spend[spend.txn_date.dt.to_period("M") == latest_month - 1].amount.sum()
    recurring = recurring_expenses(spend).amount.sum()
    c1,c2,c3,c4 = st.columns(4)
    c1.metric("Total spending", money(spend.amount.sum()))
    c2.metric(f"{latest_month.strftime('%B')} spending", money(this), f"{((this-prev)/prev*100):+.0f}% vs last month" if prev else "No prior month")
    c3.metric("Recurring monthly spend", money(recurring))
    c4.metric("Merchants", f"{spend.merchant.nunique():,}")
    monthly = spend.assign(month=spend.txn_date.dt.to_period("M").astype(str)).groupby("month", as_index=False).amount.sum()
    bycat = spend.groupby("category", as_index=False).amount.sum().sort_values("amount", ascending=False)
    a,b = st.columns((1.35, 1))
    with a: st.plotly_chart(px.bar(monthly, x="month", y="amount", title="Monthly spending trend", labels={"amount":"Spend (₹)","month":"Month"}, color_discrete_sequence=["#2c7765"]), use_container_width=True)
    with b: st.plotly_chart(px.pie(bycat, names="category", values="amount", hole=.6, title="Spending by category", color_discrete_sequence=px.colors.qualitative.Set2), use_container_width=True)
    c,d = st.columns((1,1))
    with c:
        top = spend.groupby("merchant", as_index=False).amount.sum().nlargest(8,"amount").sort_values("amount")
        st.plotly_chart(px.bar(top, x="amount", y="merchant", orientation="h", title="Top merchants", labels={"amount":"Spend (₹)","merchant":""}, color_discrete_sequence=["#e59847"]), use_container_width=True)
    with d:
        person = spend.groupby("family_member", as_index=False).amount.sum()
        st.plotly_chart(px.bar(person, x="family_member", y="amount", title="Family member spending", labels={"amount":"Spend (₹)","family_member":""}, color_discrete_sequence=["#7567b5"]), use_container_width=True)
    st.markdown("### Key insights & things to watch")
    for insight in build_insights(spend): st.write(f"• {insight}")
    rec = recurring_expenses(spend)
    if not rec.empty:
        st.markdown("### Regular expenses")
        st.dataframe(rec[["merchant","category","amount","occurrences","last_seen"]], hide_index=True, use_container_width=True,
                     column_config={"amount":st.column_config.NumberColumn("Estimated monthly", format="₹%.0f"),"last_seen":st.column_config.DateColumn("Last seen")})

def recurring_expenses(spend):
    if spend.empty: return pd.DataFrame()
    work = spend.copy(); work["month"] = work.txn_date.dt.to_period("M")
    grouped = work.groupby(["merchant","category"], as_index=False).agg(amount=("amount","median"), occurrences=("month","nunique"), last_seen=("txn_date","max"))
    return grouped[grouped.occurrences >= 2].sort_values("amount", ascending=False)

def build_insights(spend):
    insights=[]; work=spend.copy(); work["month"]=work.txn_date.dt.to_period("M")
    current=work.month.max(); cur=work[work.month==current]; hist=work[work.month<current]
    if len(hist.month.unique()) >= 2:
        cur_cat=cur.groupby("category").amount.sum()
        avg=hist.groupby(["month","category"]).amount.sum().groupby("category").mean()
        changes=((cur_cat-avg)/avg.replace(0, pd.NA)*100).dropna().sort_values(ascending=False)
        if not changes.empty and changes.iloc[0] > 20: insights.append(f"{changes.index[0]} spend is {changes.iloc[0]:.0f}% above your earlier monthly average this month.")
    median=work.amount.median()
    large=cur[cur.amount > max(median*5, 5000)].nlargest(1,"amount")
    if not large.empty: insights.append(f"{large.iloc[0].merchant}: {money(large.iloc[0].amount)} is significantly larger than your typical transaction.")
    rec=recurring_expenses(work)
    if not rec.empty: insights.append(f"You have about {money(rec.amount.sum())}/month in recurring expenses across {len(rec)} merchants.")
    unc=(work.category=="Uncategorized").sum()
    if unc: insights.append(f"{unc} transaction{'s' if unc != 1 else ''} still need categorisation; correcting one teaches Spendle future matches.")
    return insights or ["Keep uploading statements to unlock comparisons, recurring-expense detection, and alerts."]

def upload_page():
    st.title("Upload a statement")
    st.caption("Drop in a CSV or XLSX file. Spendle detects common columns and adds only new transactions.")
    if message := st.session_state.pop("upload_message", None):
        st.toast(message, icon="✅")
    if "upload_nonce" not in st.session_state:
        st.session_state["upload_nonce"] = 0

    def start_another_import():
        st.session_state["upload_nonce"] += 1
        st.session_state.pop("completed_upload_key", None)
        st.session_state.pop("show_import_history_after_upload", None)
        st.session_state.pop("preview_import_id", None)

    def show_import_history():
        history = imports_df()
        if history.empty:
            return
        st.markdown("### Import history")
        st.caption("Each import remains available locally. Preview only includes transactions newly added by that import.")
        active_preview = st.session_state.get("preview_import_id")
        for _, item in history.iterrows():
            import_id = int(item.id)
            with st.container(border=True):
                details, action = st.columns((4, 1))
                with details:
                    st.markdown(f"**{item.filename}**")
                    st.caption(
                        f"Imported {item.imported_at:%d %b %Y, %H:%M} · "
                        f"{item.added_rows:,} added · {item.skipped_rows:,} duplicates skipped · "
                        f"{item.ambiguous_rows:,} possible overlaps"
                    )
                with action:
                    if active_preview == import_id:
                        if st.button("Close preview", key=f"close_import_{import_id}"):
                            st.session_state.pop("preview_import_id", None)
                            st.rerun()
                    elif st.button("Preview", key=f"preview_import_{import_id}"):
                        st.session_state["preview_import_id"] = import_id
                        st.rerun()
                if active_preview == import_id:
                    preview = import_preview_df(import_id)
                    if preview.empty:
                        st.info("This import did not add new transactions; its rows were already present.")
                    else:
                        st.dataframe(
                            preview, hide_index=True, use_container_width=True,
                            column_config={"txn_date": st.column_config.DateColumn("Date"), "amount": st.column_config.NumberColumn("Amount", format="₹%.2f")},
                        )

    # This explicit state avoids relying on Streamlit retaining the uploaded-file
    # object across reruns, and guarantees a successful import lands here.
    if st.session_state.get("show_import_history_after_upload"):
        st.button("Add another statement", type="primary", on_click=start_another_import)
        st.success("Statement imported successfully.")
        show_import_history()
        return

    file=st.file_uploader("Bank or credit-card statement", type=["csv","xlsx"], key=f"statement_upload_{st.session_state['upload_nonce']}")
    if not file:
        show_import_history()
        return
    upload_key = f"{st.session_state['upload_nonce']}:{file.name}:{file.size}"
    if st.session_state.get("completed_upload_key") == upload_key:
        st.success(f"{file.name} has been imported successfully.")
        show_import_history()
        st.button("Add another statement", type="primary", on_click=start_another_import)
        return
    try: raw=read_statement(file)
    except Exception as e: return st.error(f"Couldn’t read this file: {e}")
    mapping=detect_columns(raw)
    preview_section = st.container()
    labels={
        "date":"Transaction date", "description":"Description / narration", "amount":"Transaction amount",
        "debit":"Debit amount", "credit":"Credit amount", "account":"Account / cardholder",
        "merchant":"Merchant", "family_member":"Family member", "transaction_type":"Transaction type", "transaction_id":"Transaction ID",
    }
    detected_count = sum(value is not None for value in mapping.values())
    st.success(f"Found {len(raw):,} rows. Spendle automatically identified {detected_count} useful columns.")
    st.markdown("#### Detected import mapping")
    st.caption("These are source columns Spendle will use to understand this statement—not filters.")
    mapping_preview = pd.DataFrame({
        "Spendle uses this for": [labels[key] for key in labels],
        "Column found in your file": [mapping.get(key) or "Not found" for key in labels],
    })
    st.dataframe(mapping_preview, hide_index=True, use_container_width=True)
    options=[None]+list(raw.columns)
    selected = mapping.copy()
    with st.expander("Change detected mapping (only if something is wrong)"):
        st.caption("Choose the source column that matches each Spendle field. Leave a field as “Not available” when your statement does not contain it.")
        cols=st.columns(2)
        upload_key = f"{file.name}_{file.size}"
        for i,key in enumerate(labels):
            index=options.index(mapping[key]) if mapping.get(key) in options else 0
            selected[key]=cols[i%2].selectbox(
                f"{labels[key]} → source column", options, index=index,
                format_func=lambda x: "Not available" if x is None else str(x), key=f"map_{upload_key}_{key}",
            )
    with preview_section:
        st.markdown("#### Preview")
        st.caption("First 8 rows from your uploaded statement.")
        st.dataframe(raw.head(8), use_container_width=True, hide_index=True)
        if st.button("Import statement", type="primary"):
            if not selected["date"] or not selected["description"] or not (selected["amount"] or selected["debit"] or selected["credit"]): return st.error("Choose a date, description, and at least one amount column.")
            summary=import_transactions(normalize(raw,selected),file.name)
            st.session_state["completed_upload_key"] = upload_key
            st.session_state["show_import_history_after_upload"] = True
            st.session_state["upload_message"] = f"{file.name} imported successfully · {summary['added']:,} transactions added"
            st.rerun()

def transactions_page(df):
    st.title("Transactions")
    if df.empty: return no_data()
    search=st.text_input("Search merchants or descriptions")
    data=filtered_data(df)
    if search: data=data[data.merchant.str.contains(search,case=False,na=False)|data.description.str.contains(search,case=False,na=False)]
    st.caption(f"{len(data):,} transactions")
    show=data[["id","txn_date","merchant","description","amount","direction","category","subcategory","family_member","account"]].copy()
    st.dataframe(show, hide_index=True, use_container_width=True, column_config={"amount":st.column_config.NumberColumn("Amount",format="₹%.2f"),"txn_date":st.column_config.DateColumn("Date")})
    suggestions = suggest_uncategorized(df)
    if not suggestions.empty:
        st.markdown("### Suggested classifications")
        st.caption("Suggestions are based on merchant clues and transactions you have already classified. Review them before applying.")
        st.dataframe(
            suggestions.drop(columns=["id"]), hide_index=True, use_container_width=True,
            column_config={"amount": st.column_config.NumberColumn("Amount", format="₹%.2f")},
        )
        suggested_id = st.selectbox(
            "Apply a suggestion to", suggestions.id.tolist(), key="suggestion_transaction",
            format_func=lambda i: f"{suggestions.loc[suggestions.id == i, 'merchant'].iloc[0]} · {money(suggestions.loc[suggestions.id == i, 'amount'].iloc[0])}",
        )
        suggested = suggestions[suggestions.id == suggested_id].iloc[0]
        if st.button("Apply suggested classification", key="apply_suggestion"):
            current = df[df.id == suggested_id].iloc[0]
            update_transaction(suggested_id, suggested.suggested_category, suggested.suggested_subcategory, current.family_member, remember=True)
            st.success("Suggestion applied and remembered for future transactions from this merchant.")
            st.rerun()
    st.markdown("### Correct a transaction")
    choice=st.selectbox("Transaction", data.id.tolist(), format_func=lambda i: f"{data.loc[data.id==i,'txn_date'].iloc[0].date()} · {data.loc[data.id==i,'merchant'].iloc[0]} · {money(data.loc[data.id==i,'amount'].iloc[0])}")
    row=data[data.id==choice].iloc[0]; a,b,c=st.columns(3)
    cat=a.selectbox("Category",list(CATEGORY_TREE),index=list(CATEGORY_TREE).index(row.category) if row.category in CATEGORY_TREE else 0)
    sub=b.selectbox("Subcategory",CATEGORY_TREE[cat],index=CATEGORY_TREE[cat].index(row.subcategory) if row.subcategory in CATEGORY_TREE[cat] else 0)
    member=c.text_input("Family member",value=row.family_member)
    remember=st.checkbox("Use this choice for future transactions from this merchant",value=True)
    if st.button("Save correction"):
        update_transaction(choice,cat,sub,member or "Household / Shared",remember); st.success("Saved. Your categorisation rule is now remembered."); st.rerun()

def insights_page(df):
    st.title("Insights")
    if df.empty: return no_data()
    spend=filtered_data(df); spend=spend[spend.direction=="debit"]
    for x in build_insights(spend): st.info(x)
    if not spend.empty:
        trend=spend.assign(month=spend.txn_date.dt.to_period("M").astype(str)).groupby(["month","category"],as_index=False).amount.sum()
        st.plotly_chart(px.bar(trend,x="month",y="amount",color="category",title="Category trend over time",labels={"amount":"Spend (₹)","month":"Month"}),use_container_width=True)
        rec=recurring_expenses(spend)
        st.subheader("Recurring expenses")
        if rec.empty:
            st.info("No recurring expenses detected yet. Upload transactions from at least two months to help Spendle identify regular payments.")
        else:
            st.dataframe(rec,hide_index=True,use_container_width=True)

with st.sidebar:
    st.markdown("## ₹ Spendle")
    page=st.radio("Navigate",["Dashboard","Transactions","Insights","Upload"],key="page",label_visibility="collapsed")
    st.divider()
    with st.expander("Reset local data"):
        st.caption("Permanently deletes all imported statements, transactions, and learned merchant corrections from this device.")
        confirm_reset = st.checkbox("I understand this cannot be undone", key="confirm_reset")
        st.button("Reset database", type="secondary", disabled=not confirm_reset, on_click=reset_and_go_to_upload)
    st.caption("Local-first • INR default")

if message := st.session_state.pop("reset_message", None):
    st.toast(message)

df=transactions_df()
if page=="Dashboard": dashboard(df)
elif page=="Transactions": transactions_page(df)
elif page=="Insights": insights_page(df)
else: upload_page()
