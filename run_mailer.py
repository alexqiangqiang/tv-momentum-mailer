import argparse
import datetime as dt
import glob
import html
import json
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import requests

SCAN_URL = "https://scanner.tradingview.com/america/scan"
REPORTS_DIR = Path("reports")

COLUMNS = [
    "name",
    "description",
    "exchange",
    "type",
    "subtype",
    "close",
    "change",
    "market_cap_basic",
    "Value.Traded|1M",
    "SMA50",
    "SMA150",
    "Perf.1M",
    "Perf.3M",
    "Perf.6M",
    "price_52_week_high",
    "total_revenue_yoy_growth_ttm",
    "total_revenue_yoy_growth_fq",
    "free_cash_flow_margin_ttm",
]


def env_required(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if not val:
        raise RuntimeError(f"Missing required environment variable: {key}")
    return val


def fetch_screener_df() -> pd.DataFrame:
    payload: Dict[str, Any] = {
        "filter": [
            {"left": "type", "operation": "equal", "right": "stock"},
            {"left": "subtype", "operation": "in_range", "right": ["common", "foreign-issuer"]},
            {"left": "close", "operation": "egreater", "right": 5},
            {"left": "SMA50", "operation": "nempty"},
            {"left": "SMA150", "operation": "nempty"},
            {"left": "market_cap_basic", "operation": "egreater", "right": 300_000_000},
            {"left": "Perf.1M", "operation": "greater", "right": 5},
            {"left": "Perf.3M", "operation": "greater", "right": 20},
            {"left": "Perf.6M", "operation": "greater", "right": 25},
            {"left": "total_revenue_yoy_growth_ttm", "operation": "greater", "right": 15},
            {"left": "total_revenue_yoy_growth_fq", "operation": "greater", "right": 0},
            {"left": "free_cash_flow_margin_ttm", "operation": "greater", "right": 0},
        ],
        "options": {"lang": "en"},
        "markets": ["america"],
        "symbols": {"query": {"types": []}, "tickers": []},
        "columns": COLUMNS,
        "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
        "range": [0, 500],
    }

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Content-Type": "application/json",
    }
    resp = requests.post(SCAN_URL, json=payload, headers=headers, timeout=30)
    resp.raise_for_status()
    data = resp.json()

    rows: List[Dict[str, Any]] = []
    for item in data.get("data", []):
        full_symbol = item.get("s", "")
        vals = item.get("d", [])
        if len(vals) < len(COLUMNS):
            continue
        row = dict(zip(COLUMNS, vals))
        row["full_symbol"] = full_symbol

        close = row.get("close")
        sma50 = row.get("SMA50")
        sma150 = row.get("SMA150")
        high_52w = row.get("price_52_week_high")
        val_traded_1m = row.get("Value.Traded|1M")

        if close is None or sma50 is None or sma150 is None or high_52w is None or high_52w <= 0:
            continue
        # 价格 >= SMA150 且 SMA50 >= SMA150
        if close < sma150 or sma50 < sma150:
            continue
        # 价格 × 成交量, 1月 > 600M USD
        if val_traded_1m is None or val_traded_1m <= 600_000_000:
            continue

        # 52周高点高于价格 0% 到 20%
        drawdown_pct = (high_52w - close) / high_52w * 100.0
        if not (0.0 <= drawdown_pct <= 20.0):
            continue

        row["drawdown_52w_pct"] = round(drawdown_pct, 2)
        row["val_traded_1m_b"] = round(val_traded_1m / 1e9, 2)
        row["tv_url"] = f"https://www.tradingview.com/chart/?symbol={full_symbol}"
        rows.append(row)

    df = pd.DataFrame(rows)
    if df.empty:
        return df

    df["market_cap_b"] = (df["market_cap_basic"] / 1e9).round(2)
    return df.sort_values(by=["drawdown_52w_pct", "market_cap_basic"], ascending=[True, False]).reset_index(drop=True)


def build_daily_html(df: pd.DataFrame, run_date: str) -> str:
    if df.empty:
        return f"<h2>TV Momentum Daily ({run_date})</h2><p>今日无符合条件的标的。</p>"

    near_high = df[df["drawdown_52w_pct"] <= 5.0]
    mid_pullback = df[(df["drawdown_52w_pct"] > 5.0) & (df["drawdown_52w_pct"] <= 12.0)]
    deep_pullback = df[df["drawdown_52w_pct"] > 12.0]

    def render_table(title: str, sub_df: pd.DataFrame) -> str:
        trs = []
        for _, r in sub_df.iterrows():
            symbol = html.escape(str(r["full_symbol"]))
            name = html.escape(str(r.get("description") or r.get("name") or ""))
            url = html.escape(str(r["tv_url"]))
            rev_ttm = r.get("total_revenue_yoy_growth_ttm")
            rev_fq = r.get("total_revenue_yoy_growth_fq")
            fcf_m = r.get("free_cash_flow_margin_ttm")
            trs.append(
                f"<tr>"
                f"<td><a href='{url}' target='_blank'>{symbol}</a></td>"
                f"<td>{name}</td>"
                f"<td>{r['close']:.2f}</td>"
                f"<td>{r['market_cap_b']:.2f}B</td>"
                f"<td>{r['val_traded_1m_b']:.2f}B</td>"
                f"<td>{r['Perf.1M']:.1f}%</td>"
                f"<td>{r['Perf.3M']:.1f}%</td>"
                f"<td>{r['Perf.6M']:.1f}%</td>"
                f"<td>-{r['drawdown_52w_pct']:.2f}%</td>"
                f"<td>{rev_ttm:.1f}%</td>"
                f"<td>{rev_fq:.1f}%</td>"
                f"<td>{fcf_m:.1f}%</td>"
                f"</tr>"
            )
        body = "".join(trs) if trs else "<tr><td colspan='12'>无</td></tr>"
        return (
            f"<h3>{html.escape(title)} ({len(sub_df)})</h3>"
            "<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse;font-size:12px;'>"
            "<thead><tr>"
            "<th>Ticker</th><th>Name</th><th>Close</th><th>MktCap</th><th>1M Vol\$</th>"
            "<th>1M</th><th>3M</th><th>6M</th><th>52W DD</th>"
            "<th>Rev TTM</th><th>Rev FQ</th><th>FCF%</th>"
            "</tr></thead>"
            f"<tbody>{body}</tbody></table>"
        )

    return (
        f"<h2>TV Momentum Daily Report - {html.escape(run_date)}</h2>"
        f"<p>符合条件总数：<b>{len(df)}</b>（普通股, Close≥5, Close≥SMA150, SMA50≥SMA150, "
        f"MktCap≥300M, 1M成交额&gt;600M, 1M/3M/6M&gt;5/20/25%, 52W DD 0-20%, "
        f"Rev TTM&gt;15%, Rev FQ&gt;0%, FCF Margin&gt;0%）</p>"
        + render_table("贴近 52 周高点（回撤 0–5%）", near_high)
        + render_table("温和回调区（回撤 5–12%）", mid_pullback)
        + render_table("深幅整理区（回撤 12–20%）", deep_pullback)
    )


def send_email(subject: str, html_body: str) -> None:
    sender = env_required("GMAIL_SENDER")
    password = env_required("GMAIL_APP_PASSWORD").replace(" ", "")
    receiver = env_required("GMAIL_RECEIVER")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = receiver
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
        server.login(sender, password)
        server.sendmail(sender, [receiver], msg.as_string())


def save_snapshot(df: pd.DataFrame, run_date: str) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = REPORTS_DIR / f"{run_date}.json"
    records = df.to_dict(orient="records") if not df.empty else []
    payload = {
        "date": run_date,
        "count": len(records),
        "items": records,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def run_daily() -> None:
    run_date = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    df = fetch_screener_df()
    save_snapshot(df, run_date)
    html_body = build_daily_html(df, run_date)
    send_email(f"[TV Momentum Daily] {run_date} ({len(df)} hits)", html_body)
    print(f"Daily completed: {len(df)} rows")


def call_claude_weekly(snapshots_text: str) -> str:
    api_key = env_required("OHMYGPT_API_KEY")
    base_url = os.environ.get("OHMYGPT_BASE_URL", "https://apic1.ohmycdn.com/v1").rstrip("/")
    model = os.environ.get("CLAUDE_MODEL", "anthropic/claude-sonnet-5-6").strip()

    url = f"{base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    prompt = (
        "你是美股动量复盘助手。请基于以下近几日 TradingView 动量快照 JSON 输出周报（中文 HTML 片段）：\n"
        "1. 统计反复上榜的核心标的与出现频次；\n"
        "2. 总结回撤结构（贴近新高 vs 回调整理），结合营收增速与FCF净利率特征，强调防追高、看双底/窄幅整理与止损纪律；\n"
        "3. 列出下周重点盯盘清单与反方风险提示（Bear Case）。\n\n"
        f"{snapshots_text}"
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "输出清晰、克制、可执行的 HTML 邮件正文，不要包 ```html 代码块。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=90)
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"]


def run_weekly() -> None:
    files = sorted(glob.glob(str(REPORTS_DIR / "*.json")))[-7:]
    if not files:
        snapshots_text = "暂无历史快照（reports/*.json 为空）。"
    else:
        chunks = []
        for f in files:
            raw = Path(f).read_text(encoding="utf-8")
            chunks.append(f"--- {Path(f).name} ---\n{raw[:12000]}")
        snapshots_text = "\n\n".join(chunks)

    analysis_html = call_claude_weekly(snapshots_text)
    run_date = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    html_body = f"<h2>TV Momentum Weekly Claude Report - {html.escape(run_date)}</h2>{analysis_html}"
    send_email(f"[TV Momentum Weekly] {run_date}", html_body)
    print("Weekly completed")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["daily", "weekly"], default="daily")
    args = parser.parse_args()

    if args.mode == "daily":
        run_daily()
    else:
        run_weekly()


if __name__ == "__main__":
    main()
