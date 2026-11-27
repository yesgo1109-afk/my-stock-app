from datetime import datetime, time
from email.mime.text import MIMEText
import os
import smtplib
import time as py_time
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st
import yfinance as yf

TZ_TW = ZoneInfo("Asia/Taipei")

FIN_MAP = {
    "2801.TW": "Chang Hwa Bank",
    "2812.TW": "Taichung Bank",
    "2834.TW": "Taiwan Business Bank",
    "2880.TW": "Hua Nan FHC",
    "2881.TW": "Fubon FHC",
    "2882.TW": "Cathay FHC",
    "2883.TW": "KGI FHC",
    "2884.TW": "E.SUN FHC",
    "2885.TW": "Yuanta FHC",
    "2886.TW": "Mega FHC",
    "2887.TW": "Taishin FHC",
    "2890.TW": "SinoPac FHC",
    "2891.TW": "CTBC FHC",
    "2892.TW": "First FHC",
    "5880.TW": "Taiwan Cooperative FHC",
}

try:
    st.set_page_config(page_title="Yield Monitor", layout="wide")
except Exception:
    pass

st.title("5-Year Avg Dividend Yield Monitor")

col_btn, col_info = st.columns([1, 4])
with col_btn:
    if st.button("Refresh Now"):
        st.cache_data.clear()
        st.rerun()


def _roc_to_iso_date(roc_str):
    s = str(roc_str).strip().replace("/", "").replace("-", "")
    if len(s) == 7 and s.isdigit():
        y = int(s[:3]) + 1911
        return f"{y:04d}-{s[3:5]}-{s[5:7]}"
    return None


def _parse_float(val):
    if val is None:
        return None
    s = str(val).replace(",", "").strip()
    if s in ("", "--", "X", "None", "nan", "NaN"):
        return None
    try:
        v = float(s)
        return v if v > 0 else None
    except ValueError:
        return None


def _get_twse_all_map(codes):
    out = {}
    url = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    try:
        resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=6)
        resp.raise_for_status()
        rows = resp.json()
        if not isinstance(rows, list):
            return out
        for r in rows:
            c = str(r.get("Code", "")).strip()
            if c not in codes:
                continue
            p = _parse_float(r.get("ClosingPrice"))
            d = _roc_to_iso_date(r.get("Date", ""))
            if p is not None and d:
                out[c] = (round(p, 2), d)
    except Exception as e:
        print(f"[TWSE] {e}")
    return out


def _get_yf_batch_history(yf_codes):
    out = {}
    if not yf_codes:
        return out
    try:
        df_h = yf.download(
            tickers=yf_codes,
            period="1mo",
            interval="1d",
            group_by="ticker",
            auto_adjust=False,
            progress=False,
            threads=True,
            timeout=10,
        )
        if df_h is None or df_h.empty:
            return out
        for yc in yf_codes:
            try:
                sub = df_h[yc] if isinstance(df_h.columns, pd.MultiIndex) else df_h
                if "Close" not in sub.columns:
                    continue
                cs = sub["Close"].dropna()
                if cs.empty:
                    continue
                p = _parse_float(cs.iloc[-1])
                idx = cs.index[-1]
                d = (
                    idx.tz_convert(TZ_TW).strftime("%Y-%m-%d")
                    if getattr(idx, "tzinfo", None) is not None
                    else pd.Timestamp(idx).strftime("%Y-%m-%d")
                )
                if p is not None:
                    out[yc] = (round(p, 2), d)
            except Exception:
                continue
    except Exception as e:
        print(f"[YF] {e}")
    return out


def _get_five_year_avg_dividends(ticker):
    avg_cash = 0.0
    avg_stock = 0.0
    try:
        act = ticker.actions
        if act is not None and not act.empty:
            if "Dividends" in act.columns:
                ds = act[act["Dividends"] > 0]["Dividends"]
                if not ds.empty:
                    avg_cash = float(ds.tail(5).mean())
            if "Stock Splits" in act.columns:
                ss = act[act["Stock Splits"] > 0]["Stock Splits"]
                if not ss.empty:
                    sp = (ss.tail(5) - 1.0) * 10.0
                    sp = sp[sp > 0]
                    if not sp.empty:
                        avg_stock = float(sp.mean())
    except Exception:
        pass
    return round(avg_cash, 2), round(avg_stock, 2)
    @st.cache_data(ttl=3600, show_spinner=False)
def get_data_65():
    results = []
    status_text = st.empty()

    now_tw = datetime.now(TZ_TW)
    today_str = now_tw.strftime("%Y-%m-%d")
    closed_today = now_tw.time() >= time(13, 30)

    yf_codes = list(FIN_MAP.keys())
    codes_no_tw = [k.replace(".TW", "") for k in yf_codes]

    status_text.text("Fetching prices...")
    twse_map = _get_twse_all_map(codes_no_tw)
    yf_map = _get_yf_batch_history(yf_codes)

    total = len(FIN_MAP)
    for i, (code, name) in enumerate(FIN_MAP.items()):
        c_num = code.replace(".TW", "")
        try:
            status_text.text(f"Syncing {i+1}/{total}: {c_num}")

            tp, td = twse_map.get(c_num, (None, None))
            yp, yd = yf_map.get(code, (None, None))

            price, p_date = tp, td
            if price is None or (
                yp is not None
                and yd is not None
                and (
                    p_date is None
                    or yd > p_date
                    or (closed_today and yd == today_str)
                )
            ):
                price, p_date = yp, yd

            if price is None or price <= 0:
                t_s = yf.Ticker(code)
                hist = t_s.history(period="1mo", interval="1d", auto_adjust=False)
                if hist is not None and not hist.empty:
                    s = hist["Close"].dropna()
                    if not s.empty:
                        price = _parse_float(s.iloc[-1])
                        idx = s.index[-1]
                        p_date = (
                            idx.tz_convert(TZ_TW).strftime("%Y-%m-%d")
                            if getattr(idx, "tzinfo", None) is not None
                            else pd.Timestamp(idx).strftime("%Y-%m-%d")
                        )

            if price is None or price <= 0:
                continue

            ticker = yf.Ticker(code)
            avg_cash, avg_stock = _get_five_year_avg_dividends(ticker)
            total_yield = ((avg_cash + avg_stock) / price) * 100

            results.append({
                "Code": c_num,
                "Name": name,
                "Price": round(price, 2),
                "Trade Date": p_date or "Latest",
                "Avg Cash": avg_cash,
                "Avg Stock": avg_stock,
                "Total Yield (%)": round(total_yield, 2),
            })
            py_time.sleep(0.05)
        except Exception as e:
            print(f"[{code}] {e}")
            continue

    status_text.empty()
    return pd.DataFrame(results)
    df = get_data_65()
threshold = 5.2

if not df.empty:
    now_str = datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M:%S")
    latest_d = df["Trade Date"].max() if "Trade Date" in df.columns else "N/A"

    with col_info:
        st.write(f"Updated: {now_str} | Trade Date: {latest_d}")

    df_disp = df.copy()
    df_disp.index = range(1, len(df_disp) + 1)

    fmt = {
        "Price": "{:.2f}",
        "Avg Cash": "{:.2f}",
        "Avg Stock": "{:.2f}",
        "Total Yield (%)": "{:.2f}",
    }

    col_cfg = {
        "Code": st.column_config.TextColumn("Code", width=80),
        "Name": st.column_config.TextColumn("Name", width=160),
        "Price": st.column_config.NumberColumn("Price", width=90, format="%.2f"),
        "Trade Date": st.column_config.TextColumn("Trade Date", width=110),
        "Avg Cash": st.column_config.NumberColumn("Avg Cash", width=100, format="%.2f"),
        "Avg Stock": st.column_config.NumberColumn("Avg Stock", width=100, format="%.2f"),
        "Total Yield (%)": st.column_config.NumberColumn("Total Yield (%)", width=120, format="%.2f"),
    }

    st.dataframe(
        df_disp.style.map(
            lambda x: "background-color: #FFCCCC" if isinstance(x, float) and x >= threshold else "",
            subset=["Total Yield (%)"],
        ).format(fmt),
        column_config=col_cfg,
        use_container_width=False,
    )

    targets = df[df["Total Yield (%)"] >= threshold]
    if not targets.empty:
        st.success(f"Found {len(targets)} stocks >= {threshold}%")
else:
    st.error("No data available. Click Refresh Now.")

if os.getenv("GITHUB_ACTIONS") == "true":
    if not df.empty:
        targets = df[df["Total Yield (%)"] >= threshold]
        if not targets.empty:
            user = os.getenv("MAIL_USER")
            password = os.getenv("MAIL_PASSWORD")
            to = os.getenv("MAIL_TO")
            if user and password:
                try:
                    body = f"Yield Alert:\n\n{targets.to_string()}"
                    msg = MIMEText(body)
                    msg["Subject"] = f"Yield Alert: {len(targets)} stocks"
                    msg["From"] = user
                    msg["To"] = to
                    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as srv:
                        srv.login(user, password)
                        srv.send_message(msg)
                    print("Email sent.")
                except Exception as e:
                    print(f"Email error: {e}")
