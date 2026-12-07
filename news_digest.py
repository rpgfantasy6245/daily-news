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
                        "summary": entry.get("summary", "")[:300].strip(),
                        "link": entry.get("link", "").strip(),
                    })
            except Exception as e:
                print(f"⚠️ 無法讀取 {source} ({url})：{e}")
    return articles


def translate_to_structured_data(articles: list[dict]) -> list[dict]:
    """使用 Gemini API 將新聞翻譯為繁體中文並回傳結構化 JSON 陣列（含多層備援機制）"""
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    raw_text = ""
    for idx, item in enumerate(articles, 1):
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

    # 依序嘗試：自動最佳分流模型 -> 輕量高速版（最不容易塞車） -> 標準版
    models_to_try = [
        "gemini-flash-latest",
        "gemini-2.5-flash-lite",
        "gemini-2.5-flash",
    ]
    last_error = None

    for model_name in models_to_try:
        for attempt in range(2):
            try:
                print(f"正在使用 {model_name} 進行翻譯（第 {attempt + 1} 次嘗試）...")
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                    ),
                )
                print(f"✅ 成功透過 {model_name} 完成翻譯！")
                return json.loads(response.text)
            except Exception as e:
                last_error = e
                print(f"⚠️ {model_name} 失敗原因：{e}")
                time.sleep(8)

    raise RuntimeError(f"所有備援模型皆無法完成請求，最後錯誤訊息：{last_error}")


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
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
      gap: 18px;
    }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 20px;
      box-shadow: var(--shadow);
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      transition: transform 0.18s ease, border-color 0.18s ease;
    }}
    .card:hover {{
      transform: translateY(-2px);
      border-color: var(--primary);
    }}
    .card-top {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-bottom: 12px;
    }}
    .source-badge {{
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--primary);
      background: var(--primary-soft);
      padding: 3px 10px;
      border-radius: 6px;
    }}
    .cat-badge {{
      font-size: 0.75rem;
      color: var(--text-muted);
      background: var(--badge-bg);
      padding: 3px 8px;
      border-radius: 6px;
    }}
    .card h2 {{
      font-size: 1.08rem;
      font-weight: 700;
      line-height: 1.45;
      margin-bottom: 10px;
    }}
    .card p {{
      font-size: 0.92rem;
      color: var(--text-muted);
      margin-bottom: 16px;
    }}
    .read-link {{
      display: inline-flex;
      align-items: center;
      gap: 4px;
      font-size: 0.85rem;
      font-weight: 600;
      color: var(--primary);
      text-decoration: none;
    }}
    .read-link:hover {{
      text-decoration: underline;
    }}
    .empty-state {{
      grid-column: 1 / -1;
      text-align: center;
      padding: 48px 20px;
      color: var(--text-muted);
      background: var(--surface);
      border-radius: 14px;
      border: 1px dashed var(--border);
    }}
  </style>
</head>
<body>
  <header>
    <div class="container header-inner">
      <div class="title-row">
        <h1>🌍 全球主流媒體每日新聞速覽</h1>
        <span class="meta">日期：{today} ｜ 更新時間：{updated_time} UTC</span>
      </div>
      <div class="controls">
        <div class="filter-tabs" id="filterTabs"></div>
        <input type="search" id="searchInput" class="search-box" placeholder="搜尋關鍵字或媒體名稱..." />
      </div>
    </div>
  </header>

  <main class="container">
    <div class="stats-bar">
      <span id="countText">載入中...</span>
      <span>AI 自動編譯・點擊卡片連結閱讀原文</span>
    </div>
    <div class="grid" id="newsGrid"></div>
  </main>

  <script>
    const NEWS_DATA = {news_json_str};
    const CATEGORIES = {categories_json_str};

    let currentCategory = "ALL";
    let searchKeyword = "";

    const filterTabsEl = document.getElementById("filterTabs");
    const newsGridEl = document.getElementById("newsGrid");
    const countTextEl = document.getElementById("countText");
    const searchInputEl = document.getElementById("searchInput");

    function renderTabs() {{
      const allTabs = [{{ id: "ALL", label: `全部新聞 (${{NEWS_DATA.length}})` }}].concat(
        CATEGORIES.map(cat => ({{
          id: cat,
          label: `${{cat}} (${{NEWS_DATA.filter(n => n.category === cat).length}})`
        }}))
      );

      filterTabsEl.innerHTML = allTabs.map(tab => `
        <button class="tab-btn ${{currentCategory === tab.id ? "active" : ""}}" data-cat="${{tab.id}}">
          ${{tab.label}}
        </button>
      `).join("");

      filterTabsEl.querySelectorAll(".tab-btn").forEach(btn => {{
        btn.addEventListener("click", () => {{
          currentCategory = btn.dataset.cat;
          renderTabs();
          renderCards();
        }});
      }});
    }}

    function escapeHtml(str) {{
      return str.replace(/[&<>"']/g, m => ({{
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      }}[m]));
    }}

    function renderCards() {{
      const kw = searchKeyword.trim().toLowerCase();
      const filtered = NEWS_DATA.filter(item => {{
        const matchCat = currentCategory === "ALL" || item.category === currentCategory;
        const matchKw = !kw ||
          item.title_zh.toLowerCase().includes(kw) ||
          item.summary_zh.toLowerCase().includes(kw) ||
          item.source.toLowerCase().includes(kw);
        return matchCat && matchKw;
      }});

      countTextEl.textContent = `目前顯示 ${{filtered.length}} 則精選新聞`;

      if (filtered.length === 0) {{
        newsGridEl.innerHTML = `<div class="empty-state">找不到符合條件的新聞，請嘗試切換領域或清除搜尋關鍵字。</div>`;
        return;
      }}

      newsGridEl.innerHTML = filtered.map(item => `
        <article class="card">
          <div>
            <div class="card-top">
              <span class="source-badge">${{escapeHtml(item.source)}}</span>
              <span class="cat-badge">${{escapeHtml(item.category)}}</span>
            </div>
            <h2>${{escapeHtml(item.title_zh)}}</h2>
            <p>${{escapeHtml(item.summary_zh)}}</p>
          </div>
          <div>
            <a class="read-link" href="${{escapeHtml(item.link)}}" target="_blank" rel="noopener noreferrer">
              閱讀原文報導 →
            </a>
          </div>
        </article>
      `).join("");
    }}

    searchInputEl.addEventListener("input", (e) => {{
      searchKeyword = e.target.value;
      renderCards();
    }});

    renderTabs();
    renderCards();
  </script>
</body>
</html>"""


def send_discord(content: str) -> None:
    """將 Markdown 內容依 Discord 2000 字元上限自動分段推播"""
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook_url:
        print("ℹ️ 未設定 DISCORD_WEBHOOK_URL，略過 Discord 推播。")
        return

    chunks = []
    current_chunk = ""
    for line in content.splitlines(keepends=True):
        if len(current_chunk) + len(line) > 1900:
            chunks.append(current_chunk)
            current_chunk = line
        else:
            current_chunk += line
    if current_chunk:
        chunks.append(current_chunk)

    for idx, chunk in enumerate(chunks, 1):
        payload = {"content": chunk, "flags": 4}
        resp = requests.post(webhook_url, json=payload, timeout=15)
        if resp.status_code not in (200, 204):
            print(f"⚠️ Discord 第 {idx} 段發送失敗：{resp.status_code} {resp.text}")
        time.sleep(0.6)

    print(f"✅ Discord 推播完成（共 {len(chunks)} 則訊息）。")


def send_email(subject: str, md_content: str) -> None:
    """將 Markdown 轉換為排版美觀的 HTML 並透過 SMTP 寄出 Email"""
    sender = os.environ.get("EMAIL_SENDER", "").strip()
    password = os.environ.get("EMAIL_PASSWORD", "").strip()
    receiver = os.environ.get("EMAIL_RECEIVER", "").strip()

    if not all([sender, password, receiver]):
        print("ℹ️ 未完整設定 Email 環境變數，略過 Email 寄送。")
        return

    html_body = markdown.markdown(md_content, extensions=["extra"])
    styled_html = f"""
    <html>
      <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Noto Sans TC', sans-serif; line-height: 1.65; color: #1f2937; max-width: 720px; margin: 0 auto; padding: 20px;">
        <style>
          h1 {{ font-size: 22px; border-bottom: 2px solid #2563eb; padding-bottom: 8px; color: #111827; }}
          h2 {{ font-size: 18px; color: #1d4ed8; margin-top: 24px; }}
          h3 {{ font-size: 15px; color: #374151; margin-bottom: 6px; }}
          ul {{ padding-left: 20px; }}
          li {{ margin-bottom: 10px; }}
          a {{ color: #2563eb; text-decoration: none; font-weight: 500; }}
          hr {{ border: none; border-top: 1px solid #e5e7eb; margin: 20px 0; }}
        </style>
        {html_body}
      </body>
    </html>
    """

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = receiver
    msg.attach(MIMEText(md_content, "plain", "utf-8"))
    msg.attach(MIMEText(styled_html, "html", "utf-8"))

    smtp_server = os.environ.get("SMTP_SERVER", "smtp.gmail.com")
    smtp_port = int(os.environ.get("SMTP_PORT", "465"))

    try:
        with smtplib.SMTP_SSL(smtp_server, smtp_port) as server:
            server.login(sender, password)
            server.sendmail(sender, [r.strip() for r in receiver.split(",")], msg.as_string())
        print(f"✅ Email 已成功寄送至 {receiver}。")
    except Exception as e:
        print(f"⚠️ Email 寄送失敗：{e}")


def main():
    today = datetime.now().strftime("%Y-%m-%d")
    print(f"正在抓取 {today} 全球綜合、財經與科技媒體新聞...")
    articles = fetch_news()

    print(f"共抓取 {len(articles)} 則新聞，正在進行 AI 結構化翻譯...")
    translated_items = translate_to_structured_data(articles)

    # 1. 生成 Markdown 備份
    full_markdown = build_markdown(today, translated_items)
    os.makedirs("news", exist_ok=True)
    with open(f"news/{today}.md", "w", encoding="utf-8") as f:
        f.write(full_markdown)
    with open("LATEST_NEWS.md", "w", encoding="utf-8") as f:
        f.write(full_markdown)

    # 2. 生成 GitHub Pages 網頁
    html_page = build_html(today, translated_items)
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(html_page)

    print("✅ 已生成 index.html、LATEST_NEWS.md 與每日存檔。")

    # 3. 執行推播通知
    title = f"🌍 全球主流媒體每日新聞速覽（{today}）"
    send_discord(full_markdown)
    send_email(title, full_markdown)


if __name__ == "__main__":
    main()
