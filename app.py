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

# 加上手動清快取按鈕，方便隨時測試最新抓價
col_btn, col_info = st.columns([1, 4])
with col_btn:
    if st.button("🔄 立即重新抓價"):
        st.cache_data.clear()
        st.rerun()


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


def _get_twse_all_map(codes: list[str]) -> dict[str, tuple[float, str]]:
    """一次抓全市場日收盤資料（短逾時，避免卡住）"""
    out: dict[str, tuple[float, str]] = {}
    url = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        resp = requests.get(url, headers=headers, timeout=6)
        resp.raise_for_status()
        rows = resp.json()
        if not isinstance(rows, list):
            return out
        for r in rows:
            code = str(r.get("Code", "")).strip()
            if code not in codes:
                continue
            price = _parse_float(r.get("ClosingPrice"))
            p_date = _roc_to_iso_date(r.get("Date", ""))
            if price is not None and p_date:
                out[code] = (round(price, 2), p_date)
    except Exception as e:
        print(f"[TWSE ALL] 略過：{e}")
    return out


def _get_yf_batch_history(yf_codes: list[str]) -> dict[str, tuple[float, str]]:
    """一次批次抓 15 檔日線（1mo / 1d），比逐檔呼叫快很多"""
    out: dict[str, tuple[float, str]] = {}
    if not yf_codes:
        return out
    try:
        df_hist = yf.download(
            tickers=yf_codes,
            period="1mo",
            interval="1d",
            group_by="ticker",
            auto_adjust=False,
            progress=False,
            threads=True,
            timeout=10,
        )
        if df_hist is None or df_hist.empty:
            return out

        for yf_code in yf_codes:
            try:
                if isinstance(df_hist.columns, pd.MultiIndex):
                    if yf_code not in df_hist.columns.get_level_values(0):
                        continue
                    sub = df_hist[yf_code]
                else:
                    sub = df_hist

                if "Close" not in sub.columns:
                    continue
                close_s = sub["Close"].dropna()
                if close_s.empty:
                    continue

                price = _parse_float(close_s.iloc[-1])
                idx = close_s.index[-1]
                if getattr(idx, "tzinfo", None) is not None:
                    p_date = idx.tz_convert(TZ_TW).strftime("%Y-%m-%d")
                else:
                    p_date = pd.Timestamp(idx).strftime("%Y-%m-%d")

                if price is not None:
                    out[yf_code] = (round(price, 2), p_date)
            except Exception:
                continue
    except Exception as e:
        print(f"[yfinance batch] 略過：{e}")
    return out


def _get_five_year_avg_dividends(ticker: yf.Ticker) -> tuple[float, float]:
    """計算近 5 年平均現金股利與股票股利（元/股）"""
    avg_cash = 0.0
    avg_stock = 0.0
    try:
        actions = ticker.actions
        if actions is not None and not actions.empty:
            if "Dividends" in actions.columns:
                div_s = actions[actions["Dividends"] > 0]["Dividends"]
                if not div_s.empty:
                    avg_cash = float(div_s.tail(5).mean())
            if "Stock Splits" in actions.columns:
                split_s = actions[actions["Stock Splits"] > 0]["Stock Splits"]
                if not split_s.empty:
                    stock_per_share = (split_s.tail(5) - 1.0) * 10.0
                    stock_per_share = stock_per_share[stock_per_share > 0]
                    if not stock_per_share.empty:
                        avg_stock = float(stock_per_share.mean())
    except Exception:
        pass
    return round(avg_cash, 2), round(avg_stock, 2)


# 設定快取：1 小時
@st.cache_data(ttl=3600, show_spinner=False)
def get_data_65():
    results = []
    status_text = st.empty()

    now_tw = datetime.now(TZ_TW)
    today_str = now_tw.strftime("%Y-%m-%d")
    market_closed_today = now_tw.time() >= time(13, 30)

    yf_codes = list(FIN_MAP.keys())
    codes_no_tw = [k.replace(".TW", "") for k in yf_codes]

    status_text.text("⏳ 正在批次抓取最新交易日股價...")
    twse_map = _get_twse_all_map(codes_no_tw)
    yf_map = _get_yf_batch_history(yf_codes)

    total_count = len(FIN_MAP)
    for i, (code, name) in enumerate(FIN_MAP.items()):
        code_num = code.replace(".TW", "")
        try:
            status_text.text(f"⏳ 正在整理第 {i+1}/{total_count} 檔：{name} ({code})...")

            twse_price, twse_date = twse_map.get(code_num, (None, None))
            yf_price, yf_date = yf_map.get(code, (None, None))

            # 優先取當天（收盤後）或日期較新的交易日；若當天尚未收盤/無資料則自動退回最近交易日
            price, p_date = twse_price, twse_date
            if price is None or (
                yf_price is not None
                and yf_date is not None
                and (
                    p_date is None
                    or yf_date > p_date
                    or (market_closed_today and yf_date == today_str)
                )
            ):
                price, p_date = yf_price, yf_date

            # 若兩者都沒抓到，最後才單檔 fallback 一次
            if price is None or price <= 0:
                t_single = yf.Ticker(code)
                hist = t_single.history(period="1mo", interval="1d", auto_adjust=False)
                if hist is not None and not hist.empty and "Close" in hist.columns:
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
                "股票代號": code_num,
                "中文名稱": name,
                "目前股價": round(price, 2),
                "股價日期": p_date or "最近交易日",
                "五年平均現金": avg_cash,
                "五年平均配股": avg_stock,
                "總殖利率(%)": round(total_yield, 2),
            })
            py_time.sleep(0.05)
        except Exception as e:
            print(f"[{code}] 處理失敗：{e}")
            continue

    status_text.empty()
    return pd.DataFrame(results)


# 執行數據抓取
df = get_data_65()

# 設定門檻
threshold = 5.2

# --- 1. 網頁顯示邏輯 ---
if not df.empty:
    now_tw_str = datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M:%S")
    latest_trade_date = df["股價日期"].max() if "股價日期" in df.columns else "未知"

    with col_info:
        st.write(f"✅ 程式執行時間：{now_tw_str}｜最新股價交易日：**{latest_trade_date}**")

    st.caption("說明：優先抓取當天（13
