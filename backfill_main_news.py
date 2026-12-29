#!/usr/bin/env python

import argparse
from datetime import date, timedelta
import os
import re
import time
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from save_naver_news import clean_filename, get_article_content, get_article_url

MAIN_NEWS_API_URL = "https://stock.naver.com/api/stockSecurity/news/v2/domestic/main"
PAGE_SIZE = 50
MAX_PAGES = 50
API_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://stock.naver.com/news/mainnews",
}
FILENAME_META_RE = re.compile(r"^(\d{8})-\d{6}_(\d+)_(\d+)_")


def create_backfill_session(retries=1, backoff_factor=0.5):
    retry = Retry(
        total=retries,
        backoff_factor=backoff_factor,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    session = requests.Session()
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def scan_existing_data(*dirs):
    existing_dates = set()
    existing_ids = set()
    for directory in dirs:
        if not os.path.isdir(directory):
            continue
        for filename in os.listdir(directory):
            match = FILENAME_META_RE.match(filename)
            if not match:
                continue
            raw_date, office_id, article_id = match.groups()
            existing_ids.add((office_id, article_id))
            if directory == dirs[0]:
                existing_dates.add(
                    date(int(raw_date[:4]), int(raw_date[4:6]), int(raw_date[6:8]))
                )
    return existing_dates, existing_ids


def find_missing_dates(existing_dates, start_date=None, end_date=None):
    if not existing_dates and not (start_date and end_date):
        return []
    first = start_date or min(existing_dates)
    last = end_date or max(existing_dates)
    missing = []
    cur = first
    while cur <= last:
        if cur not in existing_dates:
            missing.append(cur)
        cur += timedelta(days=1)
    return missing


def load_done_dates(state_file):
    if not state_file or not os.path.isfile(state_file):
        return set()
    with open(state_file, "r", encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}


def mark_date_done(state_file, target_date):
    if not state_file:
        return
    os.makedirs(os.path.dirname(os.path.abspath(state_file)), exist_ok=True)
    with open(state_file, "a", encoding="utf-8") as f:
        f.write(target_date.isoformat() + "\n")


def get_main_articles_for_date(target_date, session, timeout=10):
    articles = []
    seen_ids = set()
    seen_cursors = set()
    cursor = None
    date_str = target_date.isoformat()

    for _ in range(MAX_PAGES):
        params = {"size": str(PAGE_SIZE), "date": date_str}
        if cursor:
            params["cursor"] = cursor
        response = session.get(
            MAIN_NEWS_API_URL,
            params=params,
            headers=API_HEADERS,
            timeout=timeout,
        )
        response.raise_for_status()
        data = response.json()

        for item in data.get("items") or []:
            office_id = str(item.get("officeId", "")).strip()
            article_id = str(item.get("articleId", "")).strip()
            if not office_id or not article_id:
                continue
            key = (office_id, article_id)
            if key in seen_ids:
                continue
            seen_ids.add(key)
            articles.append(item)

        next_cursor = data.get("cursor")
        if not data.get("hasNext") or not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    return articles


def parse_args():
    parser = argparse.ArgumentParser(
        description="Backfill missing dates from Npay 증권 domestic/main news API."
    )
    parser.add_argument("--data-dir", default="data", help="Existing ranked news directory.")
    parser.add_argument(
        "--output-dir",
        default="data_main_backfill",
        help="Directory to save backfilled articles.",
    )
    parser.add_argument("--start-date", help="Inclusive start date (YYYY-MM-DD).")
    parser.add_argument("--end-date", help="Inclusive end date (YYYY-MM-DD).")
    parser.add_argument(
        "--state-file",
        help="Optional file storing completed YYYY-MM-DD dates for resume.",
    )
    parser.add_argument("--delay", type=float, default=0.2, help="Seconds between article fetches.")
    parser.add_argument("--timeout", type=int, default=10, help="HTTP timeout for list API requests in seconds.")
    parser.add_argument("--retries", type=int, default=1, help="HTTP GET retries per request.")
    parser.add_argument(
        "--limit-per-day",
        type=int,
        help="Optional cap on articles fetched per date.",
    )
    parser.add_argument(
        "--newest-first",
        action="store_true",
        help="Process missing dates from newest to oldest.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print target missing dates and exit without fetching.",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    start_date = date.fromisoformat(args.start_date) if args.start_date else None
    end_date = date.fromisoformat(args.end_date) if args.end_date else None

    existing_dates, existing_ids = scan_existing_data(args.data_dir, args.output_dir)
    done_dates = load_done_dates(args.state_file)
    missing_dates = [
        d
        for d in find_missing_dates(existing_dates, start_date=start_date, end_date=end_date)
        if d.isoformat() not in done_dates
    ]
    if args.newest_first:
        missing_dates.reverse()

    print(
        f"기존 날짜: {len(existing_dates)}일, 기존/수집완료 기사 ID: {len(existing_ids)}건, "
        f"대상 누락 날짜: {len(missing_dates)}일"
    )
    if args.dry_run:
        for d in missing_dates[:20]:
            print(f"  {d.isoformat()}")
        if len(missing_dates) > 20:
            print(f"  ... 외 {len(missing_dates) - 20}일 (마지막: {missing_dates[-1].isoformat()})")
        return

    os.makedirs(args.output_dir, exist_ok=True)
    total_saved = 0
    total_dup = 0
    total_skipped = 0

    with create_backfill_session(retries=args.retries) as session:
        for idx, target_date in enumerate(missing_dates, start=1):
            try:
                articles = get_main_articles_for_date(target_date, session=session, timeout=args.timeout)
            except requests.RequestException as exc:
                print(f"[{idx}/{len(missing_dates)}] {target_date} 목록 조회 실패: {exc}", flush=True)
                continue

            if args.limit_per_day:
                articles = articles[: args.limit_per_day]

            saved = 0
            dup = 0
            skipped = 0
            for article in articles:
                key = (str(article["officeId"]).strip(), str(article["articleId"]).strip())
                if key in existing_ids:
                    dup += 1
                    continue

                article_url = get_article_url(article)
                try:
                    result = get_article_content(article_url, fallback_meta=article, session=session)
                except requests.RequestException as exc:
                    print(f"  건너뜀 ({article_url}): {exc}", flush=True)
                    skipped += 1
                    continue

                if not result:
                    skipped += 1
                    continue

                title, content = result
                filename = clean_filename(title) + ".txt"
                filepath = os.path.join(args.output_dir, filename)
                with open(filepath, "w", encoding="utf-8") as f:
                    f.write(content)
                existing_ids.add(key)
                saved += 1
                if args.delay > 0:
                    time.sleep(args.delay)

            total_saved += saved
            total_dup += dup
            total_skipped += skipped
            mark_date_done(args.state_file, target_date)
            print(
                f"[{idx}/{len(missing_dates)}] {target_date}: "
                f"저장 {saved}건, 중복제외 {dup}건, 건너뜀 {skipped}건",
                flush=True,
            )

    print(f"전체 완료: 저장 {total_saved}건, 중복제외 {total_dup}건, 건너뜀 {total_skipped}건")


if __name__ == "__main__":
    main()
