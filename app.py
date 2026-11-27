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

# 1. 配置 15 檔金融股
FIN_MAP = {
    "2801.TW": "彰銀",
    "2812.TW": "台中銀",
    "2834.TW": "臺企銀",
    "2880.TW": "華南金",
    "2881.TW": "富邦金",
    "2882.TW": "國泰金",
    "2883.TW": "凱基金",
    "2884.TW": "玉山金",
    "2885.TW": "元大金",
    "2886.TW": "兆豐金",
    "2887.TW": "台新金",
    "2890.TW": "永豐金",
    "2891.TW": "中信金",
    "2892.TW": "第一金",
    "5880.TW": "合庫金",
}

# 網頁基礎設定
try:
    st.set_page_config(page_title="金融股殖利率監控", layout="wide")
except Exception:
    pass

st.title("🏦 金融股五年平均「息+利」總殖利率監控")


def _roc_to_iso_date(roc_str: str) -> str | None:
    """將民國日期（如 115/11/26 或 1151126）轉為 YYYY-MM-DD"""
    cleaned = str(roc_str).strip().replace("/", "").replace("-", "")
    if len(cleaned) == 7 and cleaned.isdigit():
        year = int(cleaned[:3]) + 1911
        return f"{year:04d}-{cleaned[3:5]}-{cleaned[5:7]}"
    return None


def _parse_float(val) -> float | None:
    """安全轉浮點數，遇到 -- / X / 空值回傳 None"""
    if val is None:
        return None
    s = str(val).replace(",", "").strip()
    if s in ("", "--", "X", "None", "nan", "NaN"):
        return None
    try:
        num = float(s)
        return num if num > 0 else None
    except ValueError:
        return None


def _get_twse_latest_map(codes: list[str]) -> dict[str, tuple[float, str]]:
    """從證交所取得最新上市收盤價與交易日 -> {code: (price, 'YYYY-MM-DD')}"""
    out: dict[str, tuple[float, str]] = {}
    url = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    try:
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()
        rows = resp.json()
        by_code = {
            str(r.get("Code", "")).strip(): r
            for r in rows
            if str(r.get("Code", "")).strip() in codes
        }

        now_tw = datetime.now(TZ_TW)
        ym = now_tw.strftime("%Y%m01")

        for code in codes:
            row = by_code.get(code)
            price = _parse_float(row.get("ClosingPrice")) if row else None
            p_date = _roc_to_iso_date(row.get("Date", "")) if row else None

            # 若當日尚未收盤或 API 未附 Date，改抓單檔當月日成交明細取得最近交易日收盤價
            if price is None or not p_date:
                detail_url = (
                    f"https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"
                    f"?date={ym}&stockNo={code}&response=json"
                )
                d_resp = requests.get(detail_url, timeout=10)
                d_resp.raise_for_status()
                d_rows = d_resp.json().get("data") or []
                for item in reversed(d_rows):
                    if len(item) > 6:
                        d_iso = _roc_to_iso_date(item[0])
                        d_price = _parse_float(item[6])
                        if d_iso and d_price is not None:
                            p_date = d_iso
                            price = d_price
                            break

            if price is not None and p_date:
                out[code] = (round(price, 2), p_date)
    except Exception as e:
        print(f"[TWSE] 抓價例外：{e}")
    return out


def _get_yf_latest_price_and_date(yf_code: str, ticker: yf.Ticker) -> tuple[float | None, str | None]:
    """備援：用 yfinance 日線（1mo / 1d）取最近有效交易日收盤價與日期"""
    try:
        hist = ticker.history(period="1mo", interval="1d", auto_adjust=False)
        if hist is None or hist.empty or "Close" not in hist.columns:
            return None, None
        close_s = hist["Close"].dropna()
        if close_s.empty:
            return None, None
        price = _parse_float(close_s.iloc[-1])
        idx = close_s.index[-1]
        if getattr(idx, "tzinfo", None) is not None:
            p_date = idx.tz_convert(TZ_TW).strftime("%Y-%m-%d")
        else:
            p_date = pd.Timestamp(idx).strftime("%Y-%m-%d")
        if price is not None:
            return round(price, 2), p_date
    except Exception as e:
        print(f"[yfinance] {yf_code} 抓價例外：{e}")
    return None, None


def _get_five_year_avg_dividends(ticker: yf.Ticker) -> tuple[float, float]:
    """計算近 5 年平均現金股利與股票股利（元/股）"""
    avg_cash = 0.0
    avg_stock = 0.0
    actions = ticker.actions
    if actions is not None and not actions.empty:
        if "Dividends" in actions.columns:
            div_s = actions[actions["Dividends"] > 0]["Dividends"]
            if not div_s.empty:
                avg_cash = float(div_s.tail(5).mean())
        if "Stock Splits" in actions.columns:
            split_s = actions[actions["Stock Splits"] > 0]["Stock Splits"]
            if not split_s.empty:
                # 若 split 欄為配股倍數（如 1.05 代表配 0.5 元股票股利），轉為每股配股元數
                stock_per_share = (split_s.tail(5) - 1.0) * 10.0
                stock_per_share = stock_per_share[stock_per_share > 0]
                if not stock_per_share.empty:
                    avg_stock = float(stock_per_share.mean())
    return round(avg_cash, 2), round(avg_stock, 2)


# 設定快取：1 小時
@st.cache_data(ttl=3600)
def get_data_65():
    results = []
    status_text = st.empty()

    now_tw = datetime.now(TZ_TW)
    today_str = now_tw.strftime("%Y-%m-%d")
    market_closed
