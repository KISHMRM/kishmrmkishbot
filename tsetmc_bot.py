#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Daily TSETMC fund shareholder-change report."""
import io
import os
import re
import sys
import time
import zipfile
from datetime import datetime
from typing import Optional

import jdatetime
import requests
from openpyxl import load_workbook

BASE = "https://cdn.tsetmc.com/api"
EXCEL_URL = os.getenv(
    "TSETMC_EXCEL_URL",
    f"{BASE}/Shareholder/GetShareHolderChanges/true",
)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Referer": "https://tsetmc.com/",
}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)

def norm(value) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    return (s.replace("ي", "ی").replace("ك", "ک")
             .replace("\u200c", "").replace("\t", " "))

def as_int(value) -> Optional[int]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(str(value).replace(",", "").replace("٬", "").strip())
    except (TypeError, ValueError):
        return None

def get_excel_bytes() -> bytes:
    response = SESSION.get(EXCEL_URL, timeout=60)
    response.raise_for_status()
    body = response.content
    if not body.startswith(b"PK"):
        preview = body[:300].decode("utf-8", errors="replace")
        raise RuntimeError(
            "خروجی اکسل TSETMC دریافت نشد؛ پاسخ سرور فایل XLSX نیست. "
            f"Content-Type={response.headers.get('Content-Type')}; "
            f"پاسخ آغازین: {preview}"
        )
    if not zipfile.is_zipfile(io.BytesIO(body)):
        raise RuntimeError("پاسخ TSETMC شبیه XLSX است اما فایل معتبر اکسل نیست.")
    return body

def load_data(raw: bytes):
    wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    ws = wb.active
    iterator = ws.iter_rows(values_only=True)
    title = next(iterator, None)
    headings = next(iterator, None)
    if not headings or len(headings) < 3:
        raise RuntimeError("ساختار فایل اکسل TSETMC قابل شناسایی نیست.")
    date_cols = []
    for col in range(1, len(headings)):
        label = norm(headings[col])
        if re.fullmatch(r"14\d{2}/\d{2}/\d{2}", label):
            date_cols.append((col, label))
    if not date_cols:
        raise RuntimeError("ستون‌های تاریخ در فایل اکسل پیدا نشد.")
    latest_col, latest_jalali = date_cols[-1]
    rows = list(iterator)
    wb.close()
    return rows, latest_col, latest_jalali, norm(title[0] if title else "")

def category_for(name: str) -> Optional[str]:
    s = norm(name)
    # The first column is the shareholder name; exclude companies whose
    # legal name merely contains "سهامی". Only classify actual fund holders.
    if "صندوق" not in s:
        return None
    if "اهرمی" in s or "اهرم" in s:
        return "اهرمی"
    if "بخشی" in s:
        return "بخشی"
    if "سهام" in s:
        return "سهامی"
    return None

def parse_funds(rows, latest_col):
    funds = []
    i = 0
    while i < len(rows):
        row = rows[i]
        holder = norm(row[0] if row else None)
        # Shareholder/header row: name in col A, no position values in date columns.
        has_positions = any(as_int(v) is not None for v in (row[1:] if row else []))
        if holder and not has_positions:
            category = category_for(holder)
            if category:
                holdings = []
                j = i + 1
                while j < len(rows):
                    r = rows[j]
                    first = norm(r[0] if r else None)
                    values_exist = any(as_int(v) is not None for v in (r[1:] if r else []))
                    if first and not values_exist:
                        break
                    if first and latest_col < len(r):
                        delta_row = rows[j + 1] if j + 1 < len(rows) else None
                        delta = None
                        if delta_row and not norm(delta_row[0] if delta_row else None):
                            delta = as_int(delta_row[latest_col]) if latest_col < len(delta_row) else None
                        if delta not in (None, 0):
                            holdings.append((first, delta))
                    j += 1
                if holdings:
                    funds.append((holder, category, holdings))
        i += 1
    return funds

def jalali_to_gregorian(jalali: str) -> str:
    y, m, d = [int(x) for x in jalali.split("/")]
    g = jdatetime.date(y, m, d).togregorian()
    return g.strftime("%Y%m%d")

def get_json(url):
    response = SESSION.get(url, timeout=30)
    response.raise_for_status()
    return response.json()

def find_instrument_code(label: str) -> Optional[str]:
    # Excel's first column may contain either ticker or full instrument name.
    query = requests.utils.quote(label, safe="")
    data = get_json(f"{BASE}/Instrument/GetInstrumentSearch/{query}")
    records = data.get("instrumentSearch") or []
    wanted = norm(label)
    exact = []
    for item in records:
        short_name = norm(item.get("lVal18AFC"))
        long_name = norm(item.get("lVal30"))
        if wanted in (short_name, long_name):
            code = str(item.get("insCode") or "")
            if code.isdigit():
                exact.append(code)
    exact = list(dict.fromkeys(exact))
    if len(exact) == 1:
        return exact[0]
    # Only accept a single unambiguous search result as a fallback.
    valid = list(dict.fromkeys(
        str(x.get("insCode")) for x in records
        if str(x.get("insCode") or "").isdigit()
    ))
    return valid[0] if len(valid) == 1 else None

def closing_price(ins_code: str, gregorian_date: str) -> Optional[int]:
    data = get_json(f"{BASE}/ClosingPrice/GetClosingPriceDaily/{ins_code}/{gregorian_date}")
    item = data.get("closingPriceDaily") or {}
    price = as_int(item.get("pClosing"))
    return price if price and price > 0 else None

def fmt_amount(value: float) -> str:
    return f"{value:,.2f}"

def build_report(funds, jalali_date):
    gregorian = jalali_to_gregorian(jalali_date)
    price_cache = {}
    lines = [
        f"گزارش تغییر سهام صندوق‌ها | {jalali_date}",
        "مبلغ‌ها تخمینی‌اند: تغییر تعداد × قیمت پایانی (ریال) ÷ ۱۰ میلیارد.",
        "مثبت = افزایش مالکیت/خرید | منفی = کاهش مالکیت/فروش",
        "",
    ]
    included = 0
    skipped = 0
    for fund_name, category, holdings in funds:
        fund_lines = []
        for symbol, delta in holdings:
            if symbol not in price_cache:
                try:
                    code = find_instrument_code(symbol)
                    price_cache[symbol] = (code, closing_price(code, gregorian) if code else None)
                    time.sleep(0.35)
                except Exception as exc:
                    print(f"Price lookup failed for {symbol}: {exc}", file=sys.stderr)
                    price_cache[symbol] = (None, None)
            code, price = price_cache[symbol]
            if not code or not price:
                skipped += 1
                continue
            amount = abs(delta) * price / 10_000_000_000
            action = "خرید" if delta > 0 else "فروش"
            fund_lines.append(
                f"  {action} {symbol}: {fmt_amount(amount)} میلیارد تومان "
                f"(تغییر {delta:+,} سهم)"
            )
        if fund_lines:
            lines.append(f"{fund_name} [{category}]")
            lines.extend(fund_lines)
            lines.append("")
            included += len(fund_lines)
    if included == 0:
        raise RuntimeError(
            "هیچ ردیف قابل گزارش با قیمت پایانی معتبر پیدا نشد؛ "
            "برای جلوگیری از ارسال گزارش اشتباه، پیام خالی ارسال نشد."
        )
    lines.append(f"تعداد ردیف‌های گزارش‌شده: {included}")
    if skipped:
        lines.append(f"ردیف‌های بدون قیمت/شناسه قطعی و حذف‌شده: {skipped}")
    return "\n".join(lines)

def send_telegram(text: str):
    token = os.environ["TELEGRAM_TOKEN"]
    chat_id = os.environ["CHAT_ID"]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    # Telegram text message limit is 4096 characters; split at line boundaries.
    chunks = []
    current = ""
    for line in text.splitlines():
        candidate = (current + "\n" + line).strip() if current else line
        if len(candidate) > 3900 and current:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    for chunk in chunks:
        response = SESSION.post(
            url, json={"chat_id": chat_id, "text": chunk}, timeout=30
        )
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            raise RuntimeError(f"Telegram API error: {result}")

def main():
    if not os.getenv("TELEGRAM_TOKEN") or not os.getenv("CHAT_ID"):
        raise RuntimeError("TELEGRAM_TOKEN و CHAT_ID باید در GitHub Secrets تنظیم باشند.")
    raw = get_excel_bytes()
    rows, latest_col, jalali_date, title = load_data(raw)
    funds = parse_funds(rows, latest_col)
    if not funds:
        raise RuntimeError("در فایل اکسل صندوق اهرمی، بخشی یا سهامی شناسایی نشد.")
    print(f"Excel title: {title}; date column: {jalali_date}; funds: {len(funds)}")
    report = build_report(funds, jalali_date)
    send_telegram(report)
    print("TSETMC report sent successfully.")

if __name__ == "__main__":
    main()
