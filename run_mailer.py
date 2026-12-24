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

SECTOR_CN: Dict[str, str] = {
    "Technology Services": "科技服务",
    "Health Technology": "健康科技",
    "Finance": "金融",
    "Commercial Services": "商业服务",
    "Electronic Technology": "电子科技",
    "Non-Energy Minerals": "非能源矿产",
    "Energy Minerals": "能源矿产",
    "Consumer Non-Durables": "非耐用消费品",
    "Industrial Services": "工业服务",
    "Health Services": "健康服务",
    "Consumer Durables": "耐用消费品",
    "Communications": "通讯",
    "Consumer Services": "消费者服务",
    "Producer Manufacturing": "生产制造",
    "Process Industries": "流程工业",
    "Transportation": "交通运输",
    "Utilities": "公用事业",
    "Retail Trade": "零售贸易",
    "Distribution Services": "分销服务",
    "Miscellaneous": "其他",
}

INDUSTRY_CN: Dict[str, str] = {
    "Packaged Software": "套装软件",
    "Internet Software/Services": "互联网软件/服务",
    "Data Processing Services": "数据处理服务",
    "Information Technology Services": "IT服务",
    "Pharmaceuticals: Major": "药品：主要",
    "Medical Specialties": "医学专业",
    "Biotechnology": "生物科技",
    "Property/Casualty Insurance": "财产/财产保险",
    "Real Estate Investment Trusts": "房地产投资信托基金",
    "Finance/Rental/Leasing": "金融/租赁",
    "Miscellaneous Commercial Services": "杂项商业服务",
    "Computer Peripherals": "计算机外围设备",
    "Apparel/Footwear": "服装/鞋类",
    "Engineering & Construction": "工程建设",
    "Medical/Nursing Services": "医疗/护理服务",
    "Electronics/Appliances": "电子/电器",
    "Wireless Communications Equipment": "无线通讯设备",
    "Hotels/Resorts/Cruise lines": "酒店/度假村/游轮",
}

COLUMNS = [
    "name",
    "description",
    "exchange",
    "type",
    "subtype",
    "sector",
    "industry",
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


def to_cn_sector(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return "未分类"
    return SECTOR_CN.get(s, s)


def to_cn_industry(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return "未分类行业"
    return INDUSTRY_CN.get(s, s)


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
        if close < sma150 or sma50 < sma150:
            continue
        if val_traded_1m is None or val_traded_1m <= 600_000_000:
            continue

        drawdown_pct = (high_52w - close) / high_52w * 100.0
        if not (0.0 <= drawdown_pct <= 20.0):
            continue

        perf_1m = row.get("Perf.1M")
        perf_val = float(perf_1m) if perf_1m is not None else float(row.get("change") or 0.0)

        row["perf_metric"] = round(perf_val, 2)
        row["drawdown_52w_pct"] = round(drawdown_pct, 2)
        row["val_traded_1m_b"] = round(val_traded_1m / 1e9, 2)
        row["sector_cn"] = to_cn_sector(row.get("sector"))
        row["industry_cn"] = to_cn_industry(row.get("industry"))
        row["tv_url"] = f"https://www.tradingview.com/chart/?symbol={full_symbol}"
        rows.append(row)

    df = pd.DataFrame(rows)
    if df.empty:
        return df

    df["market_cap_b"] = (df["market_cap_basic"] / 1e9).round(2)
    return df.sort_values(by=["perf_metric", "market_cap_basic"], ascending=[False, False]).reset_index(drop=True)


def build_daily_html(df: pd.DataFrame, run_date: str) -> str:
    if df.empty:
        return f"<h2>TV Momentum Daily ({run_date})</h2><p>今日无符合条件的标的。</p>"

    sector_groups = []
    for sector_name, s_df in df.groupby("sector_cn", sort=False):
        sector_count = len(s_df)
        sector_groups.append((sector_count, sector_name, s_df))
    sector_groups.sort(key=lambda x: (-x[0], x[1]))

    rows_html: List[str] = []
    for sector_count, sector_name, s_df in sector_groups:
        rows_html.append(
            "<tr style='background:#f2f5f9;font-weight:700;'>"
            f"<td>{html.escape(sector_name)}</td>"
            f"<td style='text-align:right;'>{sector_count}</td>"
            "</tr>"
        )

        industry_groups = []
        for ind_name, i_df in s_df.groupby("industry_cn", sort=False):
            i_sorted = i_df.sort_values(by=["perf_metric", "market_cap_basic"], ascending=[False, False])
            industry_groups.append((len(i_sorted), float(i_sorted["perf_metric"].max()), ind_name, i_sorted))
        industry_groups.sort(key=lambda x: (-x[0], -x[1], x[2]))

        for ind_count, _, ind_name, i_df in industry_groups:
            links: List[str] = []
            for _, r in i_df.iterrows():
                ticker = html.escape(str(r.get("name") or r["full_symbol"].split(":")[-1]))
                url = html.escape(str(r["tv_url"]))
                perf = float(r["perf_metric"])
                links.append(f"<a href='{url}' target='_blank' style='color:#1a56db;text-decoration:none;'>{ticker}</a>({perf:.1f}%)")
            cell_text = f"&#8627; <b>{html.escape(ind_name)}</b> | " + " ".join(links)
            rows_html.append(
                "<tr>"
                f"<td style='padding-left:18px;line-height:1.6;'>{cell_text}</td>"
                f"<td style='text-align:right;vertical-align:top;'>{ind_count}</td>"
                "</tr>"
            )

    rows_html.append(
        "<tr style='background:#e8eef5;font-weight:700;'>"
        "<td>合计</td>"
        f"<td style='text-align:right;'>{len(df)}</td>"
        "</tr>"
    )

    return (
        f"<h3>TV Momentum 板块/行业汇总 - {html.escape(run_date)}</h3>"
        "<table border='1' cellpadding='8' cellspacing='0' style='border-collapse:collapse;width:100%;max-width:960px;font-size:13px;font-family:Arial,sans-serif;'>"
        "<thead><tr style='background:#dbe4f0;text-align:left;'>"
        "<th>板块 / 行业（股票按1M表现%降序，点击代码跳转）</th>"
        "<th style='width:96px;text-align:right;'>股票数量</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows_html)}</tbody></table>"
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
        "1. 按板块与行业统计反复上榜的核心标的与出现频次；\n"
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
