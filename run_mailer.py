import json
import os
import smtplib
import sys
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from tradingview_screener import Query, col

REPORTS_DIR = Path("reports")
TZ_BJ = timezone(timedelta(hours=8))


def tv_url(ticker: str, exchange: str = "") -> str:
    ticker = (ticker or "").strip()
    exchange = (exchange or "").strip()
    if ":" in ticker:
        return f"https://www.tradingview.com/chart/?symbol={ticker}"
    if exchange:
        return f"https://www.tradingview.com/chart/?symbol={exchange}:{ticker}"
    return f"https://www.tradingview.com/chart/?symbol={ticker}"


def fetch_screener_df():
    query = (
        Query()
        .set_markets("america")
        .select(
            "name",
            "exchange",
            "close",
            "Perf.1M",
            "Perf.3M",
            "Perf.6M",
            "SMA150",
            "market_cap_basic",
            "price_52_week_high",
            "sector",
            "industry",
        )
        .where(
            col("type") == "stock",
            col("close") > 5,
            col("close") > col("SMA150"),
            col("market_cap_basic") > 300_000_000,
            col("Perf.1M") > 15,
            col("Perf.3M") > 20,
            col("Perf.6M") > 25,
        )
        .sort("Perf.1M", ascending=False)
        .limit(200)
    )
    _, df = query.get_scanner_dataframe()
    if df is None or df.empty:
        return df

    if "price_52_week_high" in df.columns:
        dd = (df["price_52_week_high"] - df["close"]) / df["price_52_week_high"]
        df = df[(dd >= 0) & (dd <= 0.20)].copy()
    return df


def build_html(df, date_str: str) -> str:
    if df is None or df.empty:
        return f"<p>{date_str} 没有符合条件的股票。</p>"

    sector_col = "sector" if "sector" in df.columns else None
    industry_col = "industry" if "industry" in df.columns else None
    symbol_col = "ticker" if "ticker" in df.columns else "name"
    perf_col = "Perf.1M" if "Perf.1M" in df.columns else None

    grouped = defaultdict(lambda: defaultdict(list))
    sector_counts = defaultdict(int)

    for _, row in df.iterrows():
        sector = str(row.get(sector_col) or "未分类") if sector_col else "未分类"
        industry = str(row.get(industry_col) or "未分类") if industry_col else "未分类"
        ticker = str(row.get(symbol_col) or "")
        exchange = str(row.get("exchange") or "")
        short_name = str(row.get("name") or ticker)

        perf_val = row.get(perf_col) if perf_col else None
        try:
            perf_num = float(perf_val)
            perf_txt = f"({perf_num:.1f}%)"
        except (TypeError, ValueError):
            perf_num = -9999.0
            perf_txt = ""

        url = tv_url(ticker, exchange)
        link = f'<a href="{url}" target="_blank" style="color:#1a73e8;text-decoration:none;">{short_name}</a>{perf_txt}'
        grouped[sector][industry].append((perf_num, link))
        sector_counts[sector] += 1

    sorted_sectors = sorted(grouped.items(), key=lambda x: sector_counts[x[0]], reverse=True)

    rows_html = [
        "<table border='1' cellspacing='0' cellpadding='6' "
        "style='border-collapse:collapse;font-family:Arial,sans-serif;font-size:13px;width:100%;max-width:960px;'>",
        "<tr style='background:#f5f5f5;text-align:left;'>"
        "<th>板块 / 行业（股票按表现%降序，点击代码跳转）</th>"
        "<th style='width:90px;text-align:right;'>股票数量</th>"
        "</tr>",
    ]

    total_count = 0
    for sector, industries in sorted_sectors:
        s_cnt = sector_counts[sector]
        total_count += s_cnt
        rows_html.append(
            f"<tr style='background:#fafafa;font-weight:bold;'>"
            f"<td>{sector}</td><td style='text-align:right;'>{s_cnt}</td></tr>"
        )
        sorted_ind = sorted(industries.items(), key=lambda x: len(x[1]), reverse=True)
        for industry, items in sorted_ind:
            items.sort(key=lambda x: x[0], reverse=True)
            links_html = " ".join(x[1] for x in items)
            rows_html.append(
                f"<tr><td style='padding-left:20px;'>↳ {industry} | {links_html}</td>"
                f"<td style='text-align:right;'>{len(items)}</td></tr>"
            )

    rows_html.append(
        f"<tr style='font-weight:bold;background:#f5f5f5;'>"
        f"<td>合计</td><td style='text-align:right;'>{total_count}</td></tr>"
        "</table>"
    )
    return f"<h3>美股动量汇总 ({date_str})</h3>\n" + "\n".join(rows_html)


def send_email(subject: str, html_body: str, plain_text: str = "请使用支持 HTML 的邮箱查看。"):
    sender = os.environ["GMAIL_SENDER"]
    app_pw = os.environ["GMAIL_APP_PASSWORD"]
    receiver = os.environ["GMAIL_RECEIVER"]

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = receiver
    msg.set_content(plain_text)
    msg.add_alternative(html_body, subtype="html")

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(sender, app_pw)
        server.send_message(msg)


def run_daily():
    date_str = datetime.now(TZ_BJ).strftime("%Y-%m-%d")
    df = fetch_screener_df()
    count = 0 if df is None else len(df)

    html_body = build_html(df, date_str)
    send_email(f"TV 动量汇总 ({date_str}) - {count} 只", html_body)

    REPORTS_DIR.mkdir(exist_ok=True)
    keep_cols = [c for c in ["name", "exchange", "close", "Perf.1M", "Perf.3M", "Perf.6M", "sector", "industry"] if df is not None and c in df.columns]
    records = df[keep_cols].head(100).to_dict(orient="records") if count > 0 else []
    payload = {"date": date_str, "count": count, "records": records}
    (REPORTS_DIR / f"{date_str}.json").write_text(
        json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8"
    )
    print(f"Daily sent & saved {count} tickers for {date_str}.")


def call_ohmygpt_claude(prompt: str) -> str:
    api_key = os.environ["OHMYGPT_API_KEY"]
    model = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-5")
    base_url = os.getenv("OHMYGPT_BASE_URL", "https://api.ohmygpt.com/v1").rstrip("/")
    url = f"{base_url}/chat/completions"

    body = json.dumps({
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "你是严谨的美股动量与长线结构分析师，请用中文输出结构清晰、克制、可执行的周度复盘。",
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


def run_weekly():
    date_str = datetime.now(TZ_BJ).strftime("%Y-%m-%d")
    files = sorted(REPORTS_DIR.glob("*.json"))[-5:]
    snapshots = [json.loads(p.read_text(encoding="utf-8")) for p in files]

    if not snapshots:
        raise RuntimeError("reports/ 目录下没有可用的每日快照，无法生成周报。")

    prompt = (
        "以下是本周最多 5 个交易日的美股动量筛选快照（JSON）。请做一份周度分析：\n"
        "1. 反复上榜/持续强势的板块与股票（适合长持观察池）\n"
        "2. 本周动量轮动与强弱变化\n"
        "3. 结合“不追急拉、等双底或窄幅整理回调、控制跳空与止损”的风险提示\n"
        "4. 下周重点盯盘清单\n\n"
        + json.dumps(snapshots, ensure_ascii=False, default=str)[:35000]
    )

    analysis = call_ohmygpt_claude(prompt)
    html_body = (
        f"<h3>美股动量周度 Claude 分析 ({date_str})</h3>"
        f"<div style='font-family:Arial,sans-serif;line-height:1.6;white-space:pre-wrap;'>{analysis}</div>"
    )
    send_email(f"TV 动量周报 ({date_str})", html_body, plain_text=analysis)
    print(f"Weekly Claude report sent for {date_str}.")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "daily"
    if mode == "weekly":
        run_weekly()
    else:
        run_daily()
