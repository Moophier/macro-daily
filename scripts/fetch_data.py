"""拉取行情 -> series.json，并合并 content.json 生成 data.js。
单个标的失败时沿用 series.json 里的旧数据；全部失败则退出码 1（不覆盖线上）。"""
import json, re, sys, pathlib, datetime as dt
import pandas as pd
import requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
N = 520  # 保留约 2 年交易日
# key: (yfinance代码, 名称, 单位, 类型, 小数位)
YF = {
    "SPX": ("^GSPC", "标普500", "点", "px", 2),
    "DXY": ("DX-Y.NYB", "美元指数", "", "px", 2),
    "USDCNY": ("CNY=X", "USD/CNY", "", "px", 4),
    "GOLD": ("GC=F", "黄金", "美元/盎司", "px", 1),
    "WTI": ("CL=F", "WTI原油", "美元/桶", "px", 2),
    "VIX": ("^VIX", "VIX", "", "rate", 2),
}
ORDER = ["SPX", "UST10", "CN10", "DXY", "USDCNY", "GOLD", "WTI", "VIX"]

# 日历事件英文名 -> 中文名（按先长后短匹配；未命中则保留英文原名）
CAL_ZH = [
    ("Nonfarm Payrolls", "非农就业人数"),
    ("Unemployment Rate", "失业率"),
    ("NBS Manufacturing PMI", "中国官方制造业 PMI"),
    ("NBS Non-Manufacturing PMI", "中国官方非制造业 PMI"),
    ("RatingDog Manufacturing PMI", "财新制造业 PMI"),
    ("RatingDog Services PMI", "财新服务业 PMI"),
    ("RatingDog Composite PMI", "财新综合 PMI"),
    ("Core Consumer Price Index", "美国核心 CPI"),
    ("Consumer Price Index", "美国 CPI"),
    ("Core Producer Price Index", "美国核心 PPI"),
    ("Producer Price Index", "美国 PPI"),
    ("Core PCE Price Index", "美国核心 PCE"),
    ("PCE Price Index", "美国 PCE"),
    ("ISM Manufacturing PMI", "美国 ISM 制造业 PMI"),
    ("ISM Services PMI", "美国 ISM 服务业 PMI"),
    ("S&P Global Manufacturing PMI", "美国标普全球制造业 PMI"),
    ("S&P Global Services PMI", "美国标普全球服务业 PMI"),
    ("S&P Global Composite PMI", "美国标普全球综合 PMI"),
    ("Chicago PMI", "美国芝加哥 PMI"),
    ("JOLTS Job Openings", "美国 JOLTS 职位空缺"),
    ("ADP Employment Change", "美国 ADP 就业人数"),
    ("Retail Sales", "美国零售销售"),
    ("Initial Jobless Claims", "美国初请失业金人数"),
    ("Continuing Jobless Claims", "美国续请失业金人数"),
    ("Michigan Consumer Sentiment", "美国密歇根消费者信心指数"),
    ("Michigan Consumer Expectations", "美国密歇根消费者预期指数"),
    ("Average Hourly Earnings", "美国平均时薪"),
    ("FOMC", "美联储 FOMC"),
    ("Interest Rate Decision", "利率决议"),
    ("Federal Funds Rate", "美国联邦基金利率"),
    ("Gross Domestic Product", "GDP"),
    ("Factory Orders", "美国工厂订单"),
    ("Durable Goods Orders", "美国耐用品订单"),
    ("Industrial Production", "美国工业产出"),
    ("New Home Sales", "美国新屋销售"),
    ("Existing Home Sales", "美国成屋销售"),
    ("Building Permits", "美国营建许可"),
    ("Housing Starts", "美国新屋开工"),
    ("Trade Balance", "美国贸易帐"),
    ("Consumer Confidence", "美国消费者信心指数"),
    ("Fed's", "美联储官员讲话"),
]


def pack(s, name, unit, typ, dec):
    s = s.dropna().tail(N)
    return {"name": name, "unit": unit, "type": typ,
            "dates": [d.strftime("%Y-%m-%d") for d in pd.to_datetime(s.index)],
            "values": [round(float(v), dec) for v in s.values]}


def get_yf(code):
    import yfinance as yf
    df = yf.download(code, period="3y", interval="1d", progress=False, auto_adjust=False)
    s = df["Close"]
    return s.iloc[:, 0] if isinstance(s, pd.DataFrame) else s


def get_bonds():
    import akshare as ak
    df = ak.bond_zh_us_yield_em(start_date="20230101")
    df["日期"] = pd.to_datetime(df["日期"])
    df = df.set_index("日期")
    return df["中国国债收益率10年"], df["美国国债收益率10年"]


def get_calendar():
    """未来 7 天高影响财经日历（ShowMyTrades 免费免 key 接口，含中美）。
    返回页面格式 [{d, t, c, e, imp}]；失败时抛异常由调用方兜底。"""
    r = requests.get("https://showmytrades.com/api/public/calendar/v1",
                     params={"currency": "CNY,USD", "impact": "high", "days": "7"}, timeout=30)
    r.raise_for_status()
    now_bj = dt.datetime.utcnow() + dt.timedelta(hours=8)
    out = []
    for e in r.json().get("events", []):
        t = dt.datetime.fromisoformat(e["time"].replace("Z", "+00:00"))
        bj = (t + dt.timedelta(hours=8)).replace(tzinfo=None)
        if bj < now_bj:
            continue
        title = e["title"]
        name = next((zh for kw, zh in CAL_ZH if kw in title), title)
        if e.get("forecast"):
            name += f"（预期 {e['forecast']}"
            if e.get("previous"):
                name += f"，前值 {e['previous']}"
            name += "）"
        elif e.get("previous"):
            name += f"（前值 {e['previous']}）"
        out.append({"d": bj.strftime("%m-%d"), "t": bj.strftime("%H:%M"),
                    "c": "中国" if e["currency"] == "CNY" else "美国",
                    "e": name, "imp": 3})
    return out[:20]


def fetch():
    old = {}
    p = ROOT / "series.json"
    if p.exists():
        old = json.loads(p.read_text("utf-8"))
    out, ok = {}, 0
    for k, (code, name, unit, typ, dec) in YF.items():
        try:
            out[k] = pack(get_yf(code), name, unit, typ, dec); ok += 1
        except Exception as e:
            print(f"[warn] {k} 失败: {e}", file=sys.stderr)
    try:
        cn, us = get_bonds()
        out["CN10"] = pack(cn, "中国10Y国债", "%", "rate", 3)
        out["UST10"] = pack(us, "美国10Y国债", "%", "rate", 3); ok += 2
    except Exception as e:
        print(f"[warn] 债券失败: {e}", file=sys.stderr)
    if ok == 0:
        sys.exit("全部数据源失败，保留旧数据")
    series = {k: out.get(k) or old.get(k) for k in ORDER if out.get(k) or old.get(k)}
    p.write_text(json.dumps(series, ensure_ascii=False), "utf-8")
    return series


def build():
    series = json.loads((ROOT / "series.json").read_text("utf-8"))
    content = json.loads((ROOT / "content.json").read_text("utf-8"))
    bj = dt.datetime.utcnow() + dt.timedelta(hours=8)
    today = bj.strftime("%Y-%m-%d")
    meta = content.setdefault("meta", {})
    if meta.get("date") != today:
        meta["date"] = today
        m = re.search(r"(\d+)", str(meta.get("issue", "")))
        if m:
            meta["issue"] = "第 %d 期" % (int(m.group(1)) + 1)
    meta["updated"] = bj.strftime("%Y-%m-%d %H:%M (北京时间)")
    try:
        cal = get_calendar()
        if cal:
            content["calendar"] = cal
    except Exception as e:
        print(f"[warn] 日历失败，保留旧日历: {e}", file=sys.stderr)
    (ROOT / "content.json").write_text(json.dumps(content, ensure_ascii=False, indent=1), "utf-8")
    data = dict(content, series=series)
    (ROOT / "data.js").write_text("window.DATA=" + json.dumps(data, ensure_ascii=False) + ";", "utf-8")
    asof = max(s["dates"][-1] for s in series.values())
    (ROOT / "archive" / f"{asof}.json").write_text(json.dumps(content, ensure_ascii=False, indent=1), "utf-8")


if __name__ == "__main__":
    fetch(); build()
