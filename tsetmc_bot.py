#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Daily fund ownership-change report based on TSETMC major-shareholder snapshots.

The report includes only changes whose absolute size is strictly greater than
1% of the issuer's total outstanding shares. TSETMC exposes major holders,
not every small shareholder; the script fails closed when share-count data
cannot be verified.
"""
import io
import logging
import os
import re
import sys
import time
import zipfile
from datetime import datetime
from typing import Optional, Tuple
from zoneinfo import ZoneInfo

import jdatetime
import requests
from openpyxl import load_workbook

BASE = "https://cdn10.tsetmc.com/api"
EXCEL_URL = os.getenv("TSETMC_EXCEL_URL", f"{BASE}/Shareholder/GetShareHolderChanges/true")
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("CHAT_ID") or "@FUNDMRM"
TEHRAN_TZ = ZoneInfo("Asia/Tehran")
THRESHOLD = 0.01
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Referer": "https://tsetmc.com/",
}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("fund-report")


def norm(value) -> str:
    if value is None:
        return ""
    return str(value).strip().replace("ي", "ی").replace("ك", "ک").replace("\u200c", "").replace("\t", " ")


def as_int(value) -> Optional[int]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(float(str(value).replace(",", "").replace("٬", "").strip()))
    except (TypeError, ValueError):
        return None


def persian_digits(value: str) -> str:
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def request_tsetmc(url: str, timeout=40):
    """Try the CDN mirror first, then the primary host, with retries."""
    urls = []
    for candidate in (
        url.replace("://cdn.tsetmc.com/", "://cdn10.tsetmc.com/"),
        url.replace("://cdn10.tsetmc.com/", "://cdn.tsetmc.com/"),
        url,
    ):
        if candidate not in urls:
            urls.append(candidate)
    errors = []
    for candidate in urls:
        for attempt in range(3):
            try:
                response = SESSION.get(candidate, timeout=(12, timeout))
                response.raise_for_status()
                log.info("TSETMC source host=%s", requests.utils.urlparse(candidate).netloc)
                return response
            except requests.RequestException as exc:
                errors.append(f"{candidate}: {exc}")
                log.warning("TSETMC request failed (attempt %s/3): %s", attempt + 1, candidate)
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("تمام مسیرهای TSETMC ناموفق بودند: " + " | ".join(errors[-4:]))


def get_json(url: str):
    response = request_tsetmc(url, timeout=40)
    payload = response.json()
    if not isinstance(payload, dict):
        raise RuntimeError(f"پاسخ نامعتبر از TSETMC: {url}")
    return payload


def get_excel_bytes() -> bytes:
    response = request_tsetmc(EXCEL_URL, timeout=60)
    body = response.content
    if not body.startswith(b"PK") or not zipfile.is_zipfile(io.BytesIO(body)):
        preview = body[:250].decode("utf-8", errors="replace")
        raise RuntimeError(f"فایل اکسل معتبر تغییرات سهامداران از TSETMC دریافت نشد: {preview}")
    return body


def load_data(raw: bytes):
    wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    ws = wb.active
    iterator = ws.iter_rows(values_only=True)
    title = next(iterator, None)
    headings = next(iterator, None)
    if not headings or len(headings) < 3:
        raise RuntimeError("ساختار فایل اکسل تغییرات سهامداران قابل شناسایی نیست.")
    date_cols = []
    for col in range(1, len(headings)):
        label = norm(headings[col])
        if re.fullmatch(r"14\d{2}/\d{2}/\d{2}", label):
            date_cols.append((col, label))
    if not date_cols:
        raise RuntimeError("ستون تاریخ در فایل اکسل TSETMC پیدا نشد.")
    latest_col, jalali_date = date_cols[-1]
    rows = list(iterator)
    wb.close()
    return rows, latest_col, jalali_date, norm(title[0] if title else "")


def category_for(name: str) -> Optional[str]:
    s = norm(name)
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
    return jdatetime.date(y, m, d).togregorian().strftime("%Y%m%d")


def instrument_details(label: str) -> Tuple[Optional[str], Optional[int]]:
    query = requests.utils.quote(label, safe="")
    data = get_json(f"{BASE}/Instrument/GetInstrumentSearch/{query}")
    records = data.get("instrumentSearch") or []
    wanted = norm(label)
    exact = [
        item for item in records
        if wanted in (norm(item.get("lVal18AFC")), norm(item.get("lVal30")))
    ]
    candidates = exact if exact else records
    unique = {}
    for item in candidates:
        code = str(item.get("insCode") or "")
        if code.isdigit():
            unique[code] = item
    if len(unique) != 1:
        return None, None
    code, item = next(iter(unique.items()))
    total_shares = as_int(item.get("zTitad"))
    # Instrument search commonly returns zTitad=0; use the full info endpoint.
    if not total_shares or total_shares <= 0:
        info = get_json(f"{BASE}/Instrument/GetInstrumentInfo/{code}")
        details = info.get("instrumentInfo") or {}
        total_shares = as_int(details.get("zTitad"))
    if not total_shares or total_shares <= 0:
        return code, None
    return code, total_shares


def closing_price(ins_code: str, gregorian_date: str) -> Optional[int]:
    data = get_json(f"{BASE}/ClosingPrice/GetClosingPriceDaily/{ins_code}/{gregorian_date}")
    item = data.get("closingPriceDaily") or {}
    price = as_int(item.get("pClosing"))
    return price if price and price > 0 else None


def format_billion_toman(amount: float) -> str:
    return persian_digits(f"{amount:,.2f}")


def build_report(funds, jalali_date: str) -> str:
    gregorian = jalali_to_gregorian(jalali_date)
    cache = {}
    buys, sells = [], []
    skipped = 0
    included = 0

    for fund_name, category, holdings in funds:
        for symbol, delta in holdings:
            if symbol not in cache:
                try:
                    code, total_shares = instrument_details(symbol)
                    price = closing_price(code, gregorian) if code else None
                    cache[symbol] = (code, total_shares, price)
                    time.sleep(0.25)
                except Exception as exc:
                    log.warning("Lookup failed for %s: %s", symbol, exc)
                    cache[symbol] = (None, None, None)

            code, total_shares, price = cache[symbol]
            if not code or not total_shares or not price:
                skipped += 1
                continue

            ratio = abs(delta) / total_shares
            if ratio <= THRESHOLD:
                continue

            # TSETMC closing prices are in rials; 10 billion rials = 1 billion tomans.
            amount = abs(delta) * price / 10_000_000_000
            action = "خرید" if delta > 0 else "فروش"
            record = (
                f"{fund_name} ({category})\n"
                f"{symbol}\n"
                f"ارزش {action} میلیارد تومان: {format_billion_toman(amount)}"
            )
            (buys if delta > 0 else sells).append(record)
            included += 1

    if included == 0:
        raise RuntimeError(
            "هیچ تغییر مالکیتِ قابل‌تأیید و بزرگ‌تر از ۱٪ کل سهام شرکت پیدا نشد. "
            f"ردیف‌های فاقد اطلاعات معتبر: {skipped}. برای جلوگیری از گزارش اشتباه، پیامی ارسال نشد."
        )

    now = datetime.now(TEHRAN_TZ).strftime("%Y/%m/%d - %H:%M")
    now = persian_digits(now)
    sections = []
    if buys:
        sections.append("🟢 خریدهای صندوق‌ها\n🕒 زمان بررسی: " + now + " (تهران)\n\n" +
                        "\n\n━━━━━━━━━━━━━━\n\n".join(buys))
    if sells:
        sections.append("🔴 فروش‌های صندوق‌ها\n🕒 زمان بررسی: " + now + " (تهران)\n\n" +
                        "\n\n━━━━━━━━━━━━━━\n\n".join(sells))
    return "\n\n".join(sections)


def send_telegram(message: str):
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_TOKEN در GitHub Secrets تنظیم نشده است.")
    endpoint = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    # Split safely under Telegram's 4096-character limit.
    chunks, current = [], ""
    for line in message.splitlines():
        candidate = current + "\n" + line if current else line
        if len(candidate) > 3900 and current:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)

    for chunk in chunks:
        response = SESSION.post(
            endpoint,
            json={"chat_id": CHAT_ID, "text": chunk, "disable_web_page_preview": True},
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok"):
            raise RuntimeError(f"خطای تلگرام: {payload.get('description', payload)}")


def main():
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_TOKEN باید در GitHub Secrets تنظیم باشد.")
    raw = get_excel_bytes()
    rows, latest_col, jalali_date, title = load_data(raw)
    funds = parse_funds(rows, latest_col)
    if not funds:
        raise RuntimeError("صندوق اهرمی، بخشی یا سهامی در داده تغییرات سهامداران شناسایی نشد.")
    log.info("TSETMC date=%s; detected funds=%s; title=%s", jalali_date, len(funds), title)
    report = build_report(funds, jalali_date)
    send_telegram(report)
    log.info("Report sent to %s", CHAT_ID)


if __name__ == "__main__":
    main()
