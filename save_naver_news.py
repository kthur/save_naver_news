#!/usr/bin/env python

from datetime import datetime
import os
import re
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup

rank_news_api_url = "https://stock.naver.com/api/stockSecurity/news/v2/domestic/rank"
page_size = 15
max_pages = 20
request_timeout = 15
headers = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://stock.naver.com/news/ranknews",
}


def create_session():
    retry = Retry(
        total=2,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    session = requests.Session()
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def get_ranked_articles(api_url=rank_news_api_url, size=page_size, session=None):
    client = session or requests
    articles = []
    seen_ids = set()
    seen_cursors = set()
    cursor = None

    for _ in range(max_pages):
        params = {"size": str(size)}
        if cursor:
            params["cursor"] = cursor
        response = client.get(api_url, params=params, headers=headers, timeout=request_timeout)
        response.raise_for_status()
        data = response.json()

        items = data.get("items") or []
        for item in items:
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


def get_article_url(article):
    office_id = article["officeId"]
    article_id = article["articleId"]
    return f"https://n.news.naver.com/mnews/article/{office_id}/{article_id}"


def format_iso_datetime(iso_value):
    if not iso_value:
        return None
    try:
        return datetime.fromisoformat(iso_value).strftime("%Y%m%d-%H%M%S")
    except ValueError:
        return None


def clean_filename(s):
    # 파일명에 사용할 수 없는 문자 제거
    return re.sub(r'[\\/:*?"<>|\r\n]', '_', s)


def get_article_content(article_url, fallback_meta=None, session=None):
    client = session or requests
    response = client.get(
        article_url,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=request_timeout,
    )
    response.raise_for_status()
    response.encoding = "utf-8"
    soup = BeautifulSoup(response.text, "html.parser")

    fallback_meta = fallback_meta or {}
    title = None
    title_area = soup.find("h2", id="title_area")
    if title_area:
        paragraphs = title_area.find_all("p")
        if paragraphs:
            title = "\n".join(p.get_text(strip=True) for p in paragraphs)
        else:
            title = title_area.get_text(strip=True)
    if not title:
        title = fallback_meta.get("title")

    date_time_value = None
    date_time_tag = soup.find(attrs={"data-date-time": True})
    if date_time_tag:
        raw_dt = date_time_tag["data-date-time"]
        date_time_value = raw_dt.replace("-", "").replace(":", "").replace(" ", "-")
        print("data-date-time 값:", raw_dt)
    else:
        date_time_value = format_iso_datetime(fallback_meta.get("datetime"))
        print("data-date-time 속성을 찾을 수 없습니다.")

    print(f"article_url:{article_url}")
    match = re.search(r"/article/(\d+)/(\d+)", article_url)
    if match:
        office_id = match.group(1)
        article_id = match.group(2)
        print("office_id:", office_id)
        print("article_id:", article_id)
    else:
        office_id = fallback_meta.get("officeId")
        article_id = fallback_meta.get("articleId")
        print("해당 형식의 URL이 아닙니다.")

    if not all([title, date_time_value, office_id, article_id]):
        print(f"필수 메타데이터 누락으로 건너뜁니다: {article_url}")
        return None

    full_title = f"{date_time_value}_{office_id}_{article_id}_{title}"

    content_area = soup.find("article", id="dic_area")
    if content_area:
        paragraphs = content_area.find_all("p")
        if paragraphs:
            content = "\n".join(p.get_text(strip=True) for p in paragraphs)
        else:
            content = content_area.get_text(strip=True)
        return full_title, content

    article_body = soup.find("div", class_="article_body")
    if article_body:
        return full_title, article_body.get_text(strip=True)

    print(f"기사 본문을 찾을 수 없어 건너뜁니다: {article_url}")
    return None


def main(output_dir="data"):
    os.makedirs(output_dir, exist_ok=True)
    saved_count = 0
    skipped_count = 0

    with create_session() as session:
        articles = get_ranked_articles(session=session)
        if not articles:
            raise RuntimeError("랭킹 뉴스 API에서 기사를 가져오지 못했습니다.")

        print(f"총 {len(articles)}건의 랭킹 뉴스를 수집합니다.")
        for article in articles:
            article_url = get_article_url(article)
            try:
                result = get_article_content(article_url, fallback_meta=article, session=session)
            except requests.RequestException as exc:
                print(f"기사 요청 실패로 건너뜁니다 ({article_url}): {exc}")
                skipped_count += 1
                continue

            if not result:
                skipped_count += 1
                continue

            title, content = result
            filename = clean_filename(title)
            filepath = os.path.join(output_dir, filename + ".txt")
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(content)
            saved_count += 1
            print(f"기사 본문이 '{filename}' 파일로 저장되었습니다.")

    print(f"완료: 저장 {saved_count}건, 건너뜀 {skipped_count}건")
    if saved_count == 0:
        raise RuntimeError("저장된 기사가 0건입니다.")


if __name__ == "__main__":
    main()