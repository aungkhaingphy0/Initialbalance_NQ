#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import sys
import pandas as pd
import pytz
import yfinance as yf
from datetime import time
from dateutil import tz

# ---------------------------
# Core helpers
# ---------------------------
def parse_session(sess_str: str):
    """Parse 'HHMM-HHMM' -> (time_start, time_end)."""
    try:
        start_str, end_str = sess_str.split("-")
        s_h, s_m = int(start_str[:2]), int(start_str[2:])
        e_h, e_m = int(end_str[:2]), int(end_str[2:])
        return time(s_h, s_m), time(e_h, e_m)
    except Exception as e:
        raise ValueError(f"Invalid session '{sess_str}'. Use 'HHMM-HHMM' (e.g., 0930-1200)") from e

def session_bounds_for_date(d: pd.Timestamp, sess_start: time, sess_end: time, tzinfo):
    """Build tz-aware start/end timestamps for a given local date d."""
    start_dt = d.replace(hour=sess_start.hour, minute=sess_start.minute, second=0, microsecond=0)
    end_dt   = d.replace(hour=sess_end.hour, minute=sess_end.minute, second=0, microsecond=0)
    if end_dt <= start_dt:
        end_dt = end_dt + pd.Timedelta(days=1)
    if start_dt.tzinfo is None:
        start_dt = tzinfo.localize(start_dt.to_pydatetime())
    if end_dt.tzinfo is None:
        end_dt = tzinfo.localize(end_dt.to_pydatetime())
    return pd.Timestamp(start_dt), pd.Timestamp(end_dt)

def compute_ib_for_session(df_sess: pd.DataFrame, sess_start_ts: pd.Timestamp, ib_minutes: int):
    """Compute IB high/low/range for the first ib_minutes of this session."""
    if df_sess.empty:
        return None
    ib_end_ts = sess_start_ts + pd.Timedelta(minutes=ib_minutes)
    df_ib = df_sess[(df_sess.index >= sess_start_ts) & (df_sess.index <= ib_end_ts)]
    if df_ib.empty:
        return None
    ib_high = float(df_ib['High'].max())
    ib_low  = float(df_ib['Low'].min())
    return ib_high, ib_low, ib_high - ib_low

def roll_avg(series: pd.Series, window: int):
    if len(series) == 0:
        return pd.Series(dtype=float)
    return series.rolling(window=window, min_periods=1).mean()

# ---------------------------
# Tiny interactive helpers
# ---------------------------
def ask_choice(prompt, options, default_index=0):
    print(prompt)
    for i, o in enumerate(options, 1):
        print(f"  {i}) {o}")
    while True:
        raw = input(f"Choose [1-{len(options)}] (default {default_index+1}): ").strip()
        if raw == "":
            return options[default_index]
        if raw.isdigit():
            idx = int(raw) - 1
            if 0 <= idx < len(options):
                return options[idx]
        print("Invalid selection.")

def ask_int(prompt, default, minv=None, maxv=None):
    while True:
        raw = input(f"{prompt} (default {default}): ").strip()
        if raw == "":
            return int(default)
        try:
            v = int(raw)
            if minv is not None and v < minv: raise ValueError(f">= {minv}")
            if maxv is not None and v > maxv: raise ValueError(f"<= {maxv}")
            return v
        except Exception as e:
            print(f"x {e}")

def ask_float(prompt, default, minv=None, maxv=None):
    while True:
        raw = input(f"{prompt} (default {default}): ").strip()
        if raw == "":
            return float(default)
        try:
            v = float(raw)
            if minv is not None and v < minv: raise ValueError(f">= {minv}")
            if maxv is not None and v > maxv: raise ValueError(f"<= {maxv}")
            return v
        except Exception as e:
            print(f"x {e}")

def yes_no(prompt, default_yes=True):
    d = "Y/n" if default_yes else "y/N"
    while True:
        raw = input(f"{prompt} [{d}]: ").strip().lower()
        if raw == "": return default_yes
        if raw in ("y","yes"): return True
        if raw in ("n","no"):  return False
        print("Please answer y or n.")

# ---------------------------
# Main
# ---------------------------
def main():
    print("\n=== NQ IB — NY AM Session (default 09:30–12:00 America/New_York) ===\n")

    ticker = "NQ=F"
    print(f"Ticker: {ticker} (Yahoo Finance)")

    ib_choice = ask_choice("IB duration (minutes)?", ["15","30","60"], default_index=2)
    ib_minutes = int(ib_choice)

    roll_len = ask_int("Rolling average length (sessions)", default=5, minv=2, maxv=200)

    preset = ask_choice(
        "Session preset?",
        ["NY AM (09:30-12:00 America/New_York)",
         "Full RTH (09:30-16:00 America/New_York)",
         "Custom"],
        default_index=0
    )

    if preset.startswith("NY AM"):
        session = "0930-1200"; timezone = "America/New_York"
    elif preset.startswith("Full RTH"):
        session = "0930-1600"; timezone = "America/New_York"
    else:
        session  = input("Session HHMM-HHMM (default 0930-1200): ").strip() or "0930-1200"
        timezone = input("Timezone (IANA, default America/New_York): ").strip() or "America/New_York"

    period   = ask_choice("Yahoo download period?", ["10d","30d","60d","90d"], default_index=1)
    interval = ask_choice("Bar interval?", ["1m","2m","5m","15m"], default_index=2)

    narrow_thr = ask_float("Narrow threshold (× avg)", default=0.50, minv=0.1, maxv=2.0)
    wide_thr   = ask_float("Wide threshold (× avg)",  default=0.70, minv=0.1, maxv=3.0)

    save_csv = yes_no("Save results to CSV?", default_yes=False)
    csv_path = ""
    if save_csv:
        csv_path = input(f"CSV path (default ib_NQ_{ib_minutes}m_AM.csv): ").strip() or f"ib_NQ_{ib_minutes}m_AM.csv"

    # ---------------------------
    # Data fetch
    # ---------------------------
    print("\nDownloading data...")
    df = yf.download(ticker, period=period, interval=interval, auto_adjust=False, prepost=True, progress=False)
    if df.empty:
        print("No data returned. Try a shorter period or 5m interval.")
        sys.exit(1)

    try:
        local_tz = pytz.timezone(timezone)
    except Exception:
        print("Invalid timezone.")
        sys.exit(1)

    df = df.tz_convert(local_tz)

    # Build per-local-date sessions
    sess_start_t, sess_end_t = parse_session(session)
    local_dates = pd.to_datetime(df.index.date).unique()

    rows = []
    for d in local_dates:
        d_local = pd.Timestamp(d).tz_localize(local_tz)
        sess_start_ts, sess_end_ts = session_bounds_for_date(d_local, sess_start_t, sess_end_t, local_tz)
        df_sess = df[(df.index >= sess_start_ts) & (df.index <= sess_end_ts)]
        if df_sess.empty:
            continue
        ib = compute_ib_for_session(df_sess, sess_start_ts, ib_minutes)
        if ib is None:
            continue
        ib_high, ib_low, ib_range = ib
        rows.append({
            "date": d_local.date().isoformat(),
            "session_start": sess_start_ts.isoformat(),
            "session_end":   sess_end_ts.isoformat(),
            "ib_minutes": ib_minutes,
            "ib_high": ib_high,
            "ib_low":  ib_low,
            "ib_range": ib_range
        })

    if not rows:
        print("No sessions computed. Check session hours, timezone, or interval/period.")
        sys.exit(1)

    out = pd.DataFrame(rows).sort_values("date").reset_index(drop=True)
    out["ib_avg_roll"]  = roll_avg(out["ib_range"], roll_len)
    out["ib_avg_prevN"] = out["ib_range"].rolling(roll_len).mean().shift(1)

    base_avg = out["ib_avg_prevN"].where(~out["ib_avg_prevN"].isna(), out["ib_avg_roll"])
    out["ratio_vs_avg"] = out["ib_range"] / base_avg

    def classify(r):
        if pd.isna(r): return "n/a"
        if r < narrow_thr: return "NARROW"
        if r > wide_thr:   return "WIDE"
        return "NORMAL"

    out["class"] = out["ratio_vs_avg"].apply(classify)

    out = out[[
        "date","ib_minutes","ib_high","ib_low","ib_range",
        "ib_avg_prevN","ib_avg_roll","ratio_vs_avg","class",
        "session_start","session_end"
    ]]

    # ---------------------------
    # Output
    # ---------------------------
    pd.set_option("display.width", 160)
    pd.set_option("display.max_columns", None)
    print("\n=== NY AM Results ===\n")
    print(out.to_string(index=False, formatters={
        "ib_high":       lambda x: f"{x:.2f}",
        "ib_low":        lambda x: f"{x:.2f}",
        "ib_range":      lambda x: f"{x:.2f}",
        "ib_avg_prevN":  lambda x: "n/a" if pd.isna(x) else f"{x:.2f}",
        "ib_avg_roll":   lambda x: f"{x:.2f}",
        "ratio_vs_avg":  lambda x: "n/a" if pd.isna(x) else f"{x*100:.1f}%"
    }))

    if save_csv:
        out.to_csv(csv_path, index=False)
        print(f"\nSaved CSV -> {csv_path}")

    # Clean, safe final line (no nested f-strings)
    last = out.iloc[-1]
    avg_prevN = "n/a" if pd.isna(last["ib_avg_prevN"]) else f"{last['ib_avg_prevN']:.2f}"
    ratio_pct = "n/a" if pd.isna(last["ratio_vs_avg"]) else f"{last['ratio_vs_avg']*100:.1f}%"

    print("\nLatest session:")
    print(
        f"  {last['date']} | IB {int(last['ib_minutes'])}m Range: {last['ib_range']:.2f} | "
        f"PrevN Avg: {avg_prevN} | Ratio: {ratio_pct} | Class: {last['class']}"
    )

if __name__ == "__main__":
    main()
