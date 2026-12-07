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
BATCH_SIZE = 8
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def fetch_news() -> list[dict]:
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
                print(f"⚠️ 無法讀取 {source}：{e}")
    return articles


def translate_batch(client: genai.Client, batch: list[dict], batch_num: int) -> list[dict]:
    raw_text = "\n\n".join(
        f"[{i}] 領域: {x['category']} | 媒體: {x['source']}\n標題: {x['title']}\n摘要: {x['summary']}\n連結: {x['link']}"
        for i, x in enumerate(batch, 1)
    )
    prompt = f"""你是專業國際新聞編譯。請將以下新聞翻譯成自然精準的「繁體中文」（台灣慣用語）。
嚴格回傳 JSON 陣列，每筆包含 5 個欄位（完整保留原始 category、source 與 link）：
- "category": 原始領域名稱
- "source": 原始媒體名稱
- "title_zh": 繁體中文標題
- "summary_zh": 一句話繁體中文重點摘要（約 35-60 字）
- "link": 原始新聞連結

原始資料：
{raw_text}"""

    models = ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.8-flash"]
    last_error = None
    for model_name in models:
        for attempt in range(2):
            try:
                print(f"[第 {batch_num} 批] 使用 {model_name} 翻譯中（嘗試 {attempt + 1}/2）...")
                res = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(response_mime_type="application/json"),
                )
                print(f"✅ [第 {batch_num} 批] 成功透過 {model_name} 完成！")
                return json.loads(res.text)
            except Exception as e:
                last_error = e
                print(f"⚠️ [第 {batch_num} 批] {model_name} 暫時忙碌：{e}")
                time.sleep(10)
    raise RuntimeError(f"第 {batch_num} 批翻譯失敗，最後錯誤：{last_error}")


def translate_all(articles: list[dict]) -> list[dict]:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    results = []
    for i in range(0, len(articles), BATCH_SIZE):
        results.extend(translate_batch(client, articles[i : i + BATCH_SIZE], (i // BATCH_SIZE) + 1))
        time.sleep(2)
    return results


def build_markdown(today: str, items: list[dict]) -> str:
    lines = [f"# 🌍 全球主流媒體每日新聞速覽（{today}）\n"]
    grouped: dict[str, dict[str, list[dict]]] = {}
    for item in items:
        grouped.setdefault(item["category"], {}).setdefault(item["source"], []).append(item)
    for idx, (cat, sources) in enumerate(grouped.items()):
        lines.append(f"## {cat}\n")
        for src, news_list in sources.items():
            lines.append(f"### {src}\n")
            for n in news_list:
                lines.append(f"- **{n['title_zh']}** — {n['summary_zh']}（[閱讀原文]({n['link']})）")
            lines.append("")
        if idx < len(grouped) - 1:
            lines.append("---\n")
    return "\n".join(lines)


def send_notifications(title: str, md_content: str) -> None:
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if webhook:
        chunks, buf = [], ""
        for line in md_content.splitlines(keepends=True):
            if len(buf) + len(line) > 1900:
                chunks.append(buf)
                buf = line
            else:
                buf += line
        if buf:
            chunks.append(buf)
        for c in chunks:
            requests.post(webhook, json={"content": c, "flags": 4}, timeout=15)
            time.sleep(0.6)
        print("✅ Discord 推播完成。")

    sender = os.environ.get("EMAIL_SENDER", "").strip()
    password = os.environ.get("EMAIL_PASSWORD", "").strip()
    receiver = os.environ.get("EMAIL_RECEIVER", "").strip()
    if all([sender, password, receiver]):
        html_body = markdown.markdown(md_content, extensions=["extra"])
        msg = MIMEMultipart("alternative")
        msg["Subject"], msg["From"], msg["To"] = title, sender, receiver
        msg.attach(MIMEText(md_content, "plain", "utf-8"))
        msg.attach(MIMEText(f"<html><body style='font-family:sans-serif;line-height:1.6'>{html_body}</body></html>", "html", "utf-8"))
        with smtplib.SMTP_SSL(os.environ.get("SMTP_SERVER", "smtp.gmail.com"), int(os.environ.get("SMTP_PORT", "465"))) as s:
            s.login(sender, password)
            s.sendmail(sender, [r.strip() for r in receiver.split(",")], msg.as_string())
        print("✅ Email 寄送完成。")


def main():
    today = datetime.now().strftime("%Y-%m-%d")
    print(f"正在抓取 {today} 新聞...")
    articles = fetch_news()
    print(f"共抓取 {len(articles)} 則，開始分批翻譯...")
    items = translate_all(articles)

    os.makedirs("news", exist_ok=True)
    md_text = build_markdown(today, items)
    with open(f"news/{today}.md", "w", encoding="utf-8") as f:
        f.write(md_text)
    with open("LATEST_NEWS.md", "w", encoding="utf-8") as f:
        f.write(md_text)

    web_payload = {
        "date": today,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M UTC"),
        "items": items,
    }
    with open("news_data.json", "w", encoding="utf-8") as f:
        json.dump(web_payload, f, ensure_ascii=False, indent=2)

    print("✅ 已儲存 news_data.json 與 Markdown 檔案！")
    send_notifications(f"🌍 全球主流媒體每日新聞速覽（{today}）", md_text)


if __name__ == "__main__":
    main()
