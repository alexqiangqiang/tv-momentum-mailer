import argparse
import datetime as dt
import glob
import html
import json
import os
import re
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import requests

SCAN_URL = "https://scanner.tradingview.com/america/scan"
REPORTS_DIR = Path("reports")
BJ_TZ = dt.timezone(dt.timedelta(hours=8))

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
                links.append(
                    f"<a href='{url}' target='_blank' style='color:#1a56db;text-decoration:none;'>{ticker}</a>({perf:.1f}%)"
                )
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
    run_date = dt.datetime.now(BJ_TZ).strftime("%Y-%m-%d")
    df = fetch_screener_df()
    save_snapshot(df, run_date)
    html_body = build_daily_html(df, run_date)
    send_email(f"[TV Momentum Daily] {run_date} ({len(df)} hits)", html_body)
    print(f"Daily completed: {len(df)} rows")


def parse_snapshot_date(path: Path, data: Dict[str, Any]) -> Optional[dt.date]:
    raw_date = str(data.get("date") or path.stem).strip()
    match = re.match(r"^(\d{4}-\d{2}-\d{2})", raw_date)
    if not match:
        return None
    try:
        return dt.date.fromisoformat(match.group(1))
    except ValueError:
        return None


def select_current_week_snapshots(run_date: dt.date) -> Tuple[List[Tuple[dt.date, Path, Dict[str, Any]]], str]:
    week_start = run_date - dt.timedelta(days=run_date.weekday())
    all_files = sorted(glob.glob(str(REPORTS_DIR / "*.json")))
    loaded: List[Tuple[dt.date, Path, Dict[str, Any]]] = []

    for f in all_files:
        path = Path(f)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        snap_date = parse_snapshot_date(path, data)
        if snap_date is None:
            continue
        loaded.append((snap_date, path, data))

    loaded.sort(key=lambda x: x[0])
    in_week = [entry for entry in loaded if week_start <= entry[0] <= run_date]
    if in_week:
        return in_week, f"current_week ({week_start} ~ {run_date})"

    fallback = loaded[-5:]
    return fallback, "fallback_recent_5"


def build_compact_weekly_payload(run_date: dt.date) -> Tuple[Dict[str, Any], str]:
    selected, scope_label = select_current_week_snapshots(run_date)
    total_days = len(selected)
    days_summary: List[Dict[str, Any]] = []

    sector_stats: Dict[str, Dict[str, Any]] = {}
    industry_stats: Dict[str, Dict[str, Any]] = {}
    stock_stats: Dict[str, Dict[str, Any]] = {}

    for snap_date, _, data in selected:
        date_str = snap_date.isoformat()
        items = data.get("items") or []
        day_sector_counts: Dict[str, int] = {}
        day_industry_counts: Dict[str, int] = {}
        seen_in_day = set()

        for row in items:
            symbol = str(row.get("full_symbol") or row.get("name") or "").strip()
            if not symbol:
                continue
            ticker = str(row.get("name") or symbol.split(":")[-1])
            sector = str(row.get("sector_cn") or row.get("sector") or "未分类")
            industry = str(row.get("industry_cn") or row.get("industry") or "未分类行业")
            perf_1m = row.get("perf_metric", row.get("Perf.1M"))
            dd_52w = row.get("drawdown_52w_pct")

            day_sector_counts[sector] = day_sector_counts.get(sector, 0) + 1
            ind_key = f"{sector} / {industry}"
            day_industry_counts[ind_key] = day_industry_counts.get(ind_key, 0) + 1

            if symbol not in seen_in_day:
                seen_in_day.add(symbol)
                st = stock_stats.setdefault(
                    symbol,
                    {
                        "ticker": ticker,
                        "sector": sector,
                        "industry": industry,
                        "days": 0,
                        "latest_perf_1m": perf_1m,
                        "latest_dd_52w": dd_52w,
                    },
                )
                st["days"] += 1
                st["latest_perf_1m"] = perf_1m
                st["latest_dd_52w"] = dd_52w

        for sector, cnt in day_sector_counts.items():
            s_entry = sector_stats.setdefault(
                sector,
                {"sector": sector, "active_days": 0, "total_hits": 0, "daily_counts": {}},
            )
            s_entry["active_days"] += 1
            s_entry["total_hits"] += cnt
            s_entry["daily_counts"][date_str] = cnt

        for ind_key, cnt in day_industry_counts.items():
            i_entry = industry_stats.setdefault(
                ind_key,
                {"industry": ind_key, "active_days": 0, "total_hits": 0, "daily_counts": {}},
            )
            i_entry["active_days"] += 1
            i_entry["total_hits"] += cnt
            i_entry["daily_counts"][date_str] = cnt

        days_summary.append(
            {
                "date": date_str,
                "total_stocks": len(items),
                "sector_counts": day_sector_counts,
            }
        )

    sector_ranking = sorted(
        sector_stats.values(),
        key=lambda x: (-x["active_days"], -x["total_hits"]),
    )
    for s in sector_ranking:
        s["avg_daily_hits"] = round(s["total_hits"] / total_days, 2) if total_days else 0

    industry_ranking = sorted(
        industry_stats.values(),
        key=lambda x: (-x["active_days"], -x["total_hits"]),
    )
    for i in industry_ranking:
        i["avg_daily_hits"] = round(i["total_hits"] / total_days, 2) if total_days else 0

    persistent_stocks = sorted(
        stock_stats.values(),
        key=lambda x: (-x["days"], -(x["latest_perf_1m"] or -999)),
    )

    payload = {
        "report_date": run_date.isoformat(),
        "scope": scope_label,
        "days_count": total_days,
        "dates": [d["date"] for d in days_summary],
        "daily_overview": days_summary,
        "sector_ranking": sector_ranking,
        "top_industries": industry_ranking[:20],
        "anchor_stocks": persistent_stocks[:30],
    }
    return payload, scope_label


def call_claude_weekly(snapshots_text: str, days_count: int) -> str:
    api_key = env_required("OHMYGPT_API_KEY")
    base_url = os.environ.get("OHMYGPT_BASE_URL", "https://apic1.ohmycdn.com/v1").rstrip("/")
    model = os.environ.get("CLAUDE_MODEL", "anthropic/claude-sonnet-5-6").strip()

    url = f"{base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    prompt = (
        f"你是美股动量复盘助手。本次周报核心目标只有一个：**通过当周 {days_count} 天的多日数据滤除杂音，找出本周真正持续强势的板块与细分行业**。\n"
        f"请基于以下 JSON 统计结果输出简洁、直观的中文 HTML 周报正文：\n"
        "1. **本周最强主线板块排名（滤除噪音后）**：用 HTML 表格展示各板块的上榜天数、总上榜人次、日均家数、每日家数变化趋势，明确标出哪些是“主线持续”，哪些是“递增走强”；\n"
        "2. **核心细分行业与锚点股**：列出主线板块下最集中的细分行业，并配 3~5 只本周持续上榜的 `anchor_stocks` 作为观察锚点；\n"
        "3. **噪音/一日游过滤名单**：把只出现 1 天或家数明显衰减的板块/行业单独列出，提示不要把单日脉冲当主线；\n"
        "4. **下周盯盘重点**：给出 3 条简洁的操作/观察纪律（重点看主线板块回撤不破位，不追脉冲板块）。\n\n"
        f"{snapshots_text}"
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "输出清晰、克制、表格化的 HTML 邮件正文，不要包 ```html 代码块。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"]


def run_weekly() -> None:
    run_dt = dt.datetime.now(BJ_TZ).date()
    payload, scope_label = build_compact_weekly_payload(run_dt)
    days_count = payload["days_count"]

    if days_count == 0:
        snapshots_text = "暂无历史快照（reports/*.json 为空）。"
    else:
        snapshots_text = json.dumps(payload, ensure_ascii=False)

    analysis_html = call_claude_weekly(snapshots_text, days_count)
    run_date_str = run_dt.isoformat()
    html_body = (
        f"<h2>TV Momentum Weekly Claude Report - {html.escape(run_date_str)} "
        f"<span style='font-size:14px;font-weight:400;'>(当周实际 {days_count} 天快照)</span></h2>"
        f"{analysis_html}"
    )
    send_email(f"[TV Momentum Weekly] {run_date_str} ({days_count}d)", html_body)
    print(f"Weekly completed using {days_count} snapshot files ({scope_label})")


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
