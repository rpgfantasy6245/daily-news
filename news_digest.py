import json
import os
import smtplib
import time
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import feedparser
import markdown
import requests
from google import genai
from google.genai import types

# 1. 依領域分類的主流媒體 RSS 來源
RSS_FEEDS = {
    "🌍 國際綜合": {
        "BBC World": "https://feeds.bbci.co.uk/news/world/rss.xml",
        "The New York Times": "https://rss.nytimes.com/services/xml/rss/nyt/World.xml",
        "The Guardian": "https://www.theguardian.com/international/rss",
        "Reuters (World)": "https://news.google.com/rss/search?q=site:reuters.com/world+when:24h&hl=en-US&gl=US&ceid=US:en",
    },
    "💰 財經商業": {
        "Bloomberg": "https://feeds.bloomberg.com/markets/news.rss",
        "Financial Times": "https://www.ft.com/rss/home",
    },
    "💻 科技創新": {
        "TechCrunch": "https://techcrunch.com/feed/",
        "Wired": "https://www.wired.com/feed/rss",
    },
}

ITEMS_PER_SOURCE = 3
BATCH_SIZE = 8  # 每次只送 8 則新聞給 AI，大幅降低尖峰時段 503 塞車機率
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def fetch_news() -> list[dict]:
    """依領域從各個 RSS 來源抓取最新新聞標題、摘要與連結"""
    articles = []
    for category, sources in RSS_FEEDS.items():
        for source, url in sources.items():
            try:
                feed = feedparser.parse(url, agent=USER_AGENT)
                for entry in feed.entries[:ITEMS_PER_SOURCE]:
                    articles.append({
                        "category": category,
                        "source": source,
                        "title": entry.get("title", "").strip(),
                        "summary": entry.get("summary", "")[:250].strip(),
                        "link": entry.get("link", "").strip(),
                    })
            except Exception as e:
                print(f"⚠️ 無法讀取 {source} ({url})：{e}")
    return articles


def translate_batch(client: genai.Client, batch: list[dict], batch_num: int) -> list[dict]:
    """翻譯單一小批次的新聞（含 3 模型通道與退避重試）"""
    raw_text = ""
    for idx, item in enumerate(batch, 1):
        raw_text += (
            f"[{idx}] 領域: {item['category']} | 媒體: {item['source']}\n"
            f"標題: {item['title']}\n"
            f"摘要: {item['summary']}\n"
            f"連結: {item['link']}\n\n"
        )

    prompt = f"""
你是一位專業的國際財經與科技新聞編譯。請將以下新聞翻譯成自然、精準的「繁體中文」（符合台灣慣用語，例如：人工智慧、晶片、聯準會）。

請嚴格回傳 JSON 陣列格式，每個物件包含以下 5 個欄位（必須完整保留原始 category、source 與 link）：
- "category": 原始領域名稱（例如 "🌍 國際綜合"）
- "source": 原始媒體名稱（例如 "Bloomberg"）
- "title_zh": 精準流暢的繁體中文新聞標題
- "summary_zh": 一句話精準繁體中文重點摘要（約 35-60 字）
- "link": 原始新聞連結

原始新聞資料：
{raw_text}
"""

    models_to_try = [
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash",
        "gemini-3.8-flash",
    ]
    last_error = None

    for model_name in models_to_try:
        for attempt in range(2):
            try:
                print(f"[第 {batch_num} 批] 使用 {model_name} 翻譯中（嘗試 {attempt + 1}/2）...")
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                    ),
                )
                print(f"✅ [第 {batch_num} 批] 成功透過 {model_name} 完成翻譯！")
                return json.loads(response.text)
            except Exception as e:
                last_error = e
                print(f"⚠️ [第 {batch_num} 批] {model_name} 暫時忙碌：{e}")
                time.sleep(10)

    raise RuntimeError(f"第 {batch_num} 批翻譯失敗，最後錯誤：{last_error}")


def translate_to_structured_data(articles: list[dict]) -> list[dict]:
    """將全部新聞拆分為多個小批次依序翻譯"""
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    all_translated = []

    for i in range(0, len(articles), BATCH_SIZE):
        batch = articles[i : i + BATCH_SIZE]
        batch_num = (i // BATCH_SIZE) + 1
        translated_batch = translate_batch(client, batch, batch_num)
        all_translated.extend(translated_batch)
        time.sleep(2)  # 每批之間稍微停頓 2 秒，保持連線穩定

    return all_translated


def build_markdown(today: str, items: list[dict]) -> str:
    """將結構化新聞資料組裝為 Markdown（供 Repo 備份、Discord 與 Email 使用）"""
    lines = [f"# 🌍 全球主流媒體每日新聞速覽（{today}）\n"]
    grouped: dict[str, dict[str, list[dict]]] = {}

    for item in items:
        grouped.setdefault(item["category"], {}).setdefault(item["source"], []).append(item)

    cat_keys = list(grouped.keys())
    for c_idx, category in enumerate(cat_keys):
        lines.append(f"## {category}\n")
        for source, news_list in grouped[category].items():
            lines.append(f"### {source}\n")
            for news in news_list:
                lines.append(f"- **{news['title_zh']}** — {news['summary_zh']}（[閱讀原文]({news['link']})）")
            lines.append("")
        if c_idx < len(cat_keys) - 1:
            lines.append("---\n")

    return "\n".join(lines)


def build_html(today: str, items: list[dict]) -> str:
    """生成支援領域篩選、關鍵字搜尋、深淺色主題的現代感響應式 index.html"""
    categories = list(dict.fromkeys(item["category"] for item in items))
    news_json_str = json.dumps(items, ensure_ascii=False)
    categories_json_str = json.dumps(categories, ensure_ascii=False)
    updated_time = datetime.now().strftime("%Y-%m-%d %H:%M")

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>全球主流媒體每日新聞速覽 | {today}</title>
  <style>
    :root {{
      --bg: #f8fafc;
      --surface: #ffffff;
      --text: #0f172a;
      --text-muted: #475569;
      --border: #e2e8f0;
      --primary: #2563eb;
      --primary-hover: #1d4ed8;
      --primary-soft: #eff6ff;
      --badge-bg: #f1f5f9;
      --shadow: 0 4px 12px rgba(15, 23, 42, 0.05);
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --bg: #0b1120;
        --surface: #1e293b;
        --text: #f1f5f9;
        --text-muted: #94a3b8;
        --border: #334155;
        --primary: #60a5fa;
        --primary-hover: #93c5fd;
        --primary-soft: rgba(59, 130, 246, 0.15);
        --badge-bg: #0f172a;
        --shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
      }}
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans TC", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.65;
      padding-bottom: 60px;
    }}
    header {{
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      position: sticky;
      top: 0;
      z-index: 20;
      backdrop-filter: blur(10px);
    }}
    .container {{
      max-width: 1120px;
      margin: 0 auto;
      padding: 0 20px;
    }}
    .header-inner {{
      padding: 20px 0 16px;
    }}
    .title-row {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: baseline;
      gap: 10px;
      margin-bottom: 16px;
    }}
    h1 {{
      font-size: 1.5rem;
      font-weight: 700;
      letter-spacing: -0.02em;
    }}
    .meta {{
      font-size: 0.875rem;
      color: var(--text-muted);
    }}
    .controls {{
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      justify-content: space-between;
      align-items: center;
    }}
    .filter-tabs {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }}
    .tab-btn {{
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text-muted);
      padding: 6px 14px;
      border-radius: 999px;
      font-size: 0.875rem;
      font-weight: 500;
      cursor: pointer;
      transition: all 0.18s ease;
    }}
    .tab-btn:hover {{
      border-color: var(--primary);
      color: var(--primary);
    }}
    .tab-btn.active {{
      background: var(--primary);
      border-color: var(--primary);
      color: #ffffff;
    }}
    @media (prefers-color-scheme: dark) {{
      .tab-btn.active {{ color: #0f172a; font-weight: 600; }}
    }}
    .search-box {{
      padding: 7px 14px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      font-size: 0.875rem;
      min-width: 220px;
      outline: none;
    }}
    .search-box:focus {{
      border-color: var(--primary);
    }}
    .stats-bar {{
      margin: 20px 0 16px;
      font-size: 0.875rem;
      color: var(--text-muted);
      display: flex;
      justify-content: space-between;
    }}
