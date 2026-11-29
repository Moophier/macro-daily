"""可选：用大模型根据真实数据生成「行情自动速览」与标题、要点、正文，写入 content.json。
没有 API Key 时自动跳过。只描述数据，不做预测、不编造新闻。

支持任意 Anthropic / OpenAI 兼容接口，用环境变量切换：
  LLM_API_KEY   必填，密钥
  LLM_BASE_URL  可选，默认 https://api.anthropic.com/v1
                例：https://api.deepseek.com/v1、https://api.moonshot.cn/v1、https://open.bigmodel.cn/api/paas/v4
  LLM_MODEL     可选，默认 claude-sonnet-5-5；例：deepseek-chat、kimi-k2-turbo-preview、glm-4.6
"""
import os, json, re, pathlib, requests, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import fetch_data as fd

key = os.environ.get("LLM_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("OPENAI_API_KEY")
if not key:
    print("无 API Key，跳过自动速览"); sys.exit(0)

BASE = (os.environ.get("LLM_BASE_URL") or "https://api.anthropic.com/v1").rstrip("/")
MODEL = os.environ.get("LLM_MODEL") or "claude-sonnet-5-5"

series = json.loads((fd.ROOT / "series.json").read_text("utf-8"))
lines = []
for k, s in series.items():
    v, d = s["values"], s["dates"]
    rate = s["type"] == "rate"
    def chg(n):
        if len(v) <= n: return "NA"
        return (f"{(v[-1]-v[-1-n])*(100 if s['unit']=='%' else 1):+.1f}" + ("bp" if s['unit']=='%' else "")) if rate \
            else f"{(v[-1]/v[-1-n]-1)*100:+.2f}%"
    lines.append(f"{s['name']}: 最新{v[-1]} ({d[-1]}), 1日{chg(1)}, 5日{chg(5)}, 20日{chg(20)}")

data_block = "\n".join(lines)


def call_llm(prompt, max_tokens, timeout, tries=2):
    """调用一次大模型；超时/连接失败时重试一次（Kimi 思考型模型偶尔生成很慢）。"""
    last = None
    for attempt in range(tries):
        try:
            if "anthropic" in BASE:
                r = requests.post(BASE + "/messages",
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                    json={"model": MODEL, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}, timeout=timeout)
                r.raise_for_status()
                return "".join(b.get("text", "") for b in r.json()["content"])
            r = requests.post(BASE + "/chat/completions",
                headers={"Authorization": f"Bearer {key}", "content-type": "application/json"},
                json={"model": MODEL, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}, timeout=timeout)
            r.raise_for_status()
            msg = r.json()["choices"][0]["message"]
            return msg.get("content") or msg.get("reasoning_content") or ""
        except requests.exceptions.RequestException as e:
            last = e
            print(f"[warn] LLM 调用失败（第 {attempt + 1}/{tries} 次）: {e}", file=sys.stderr)
            if attempt + 1 < tries:
                time.sleep(10)
    raise last


# 1) 行情自动速览（原有逻辑）
prompt = ("你是宏观研究员。仅依据下列数据，写 3-4 条简洁的中文行情速览（每条一行，不加序号）。"
          "只描述数据事实与相对强弱，不要预测，不要编造新闻、政策或数据之外的原因。\n\n" + data_block)
text = call_llm(prompt, 4000, 300)
items = [x.strip("-•· ").strip() for x in text.splitlines() if x.strip()]

# 2) 标题、要点与正文（新增；失败时保留旧值，不让整轮挂掉）
content_obj = {}
try:
    prompt2 = ("你是宏观研究员。仅依据下列数据，写一份宏观经济日报的标题、要点与正文。"
               "只描述数据事实与相对强弱，不要预测，不要编造新闻、政策或数据之外的原因。"
               "只输出 JSON，不要输出其他文字，格式如下："
               '{"headline": "一句话核心结论", "summary": ["要点1", "要点2", "要点3"], '
               '"sections": [{"title": "一、全球市场", "body": ["段落1", "段落2"]}, '
               '{"title": "二、中国宏观", "body": ["段落1"]}, '
               '{"title": "三、策略观点", "body": ["段落1", "段落2"]}]}。'
               "summary 写 3-5 条；每个 section 的 body 写 1-2 段，每段 2-4 句。\n\n" + data_block)
    raw2 = call_llm(prompt2, 6000, 300)
    try:
        content_obj = json.loads(raw2)
    except Exception:
        m = re.search(r"\{.*\}", raw2, re.S)
        content_obj = json.loads(m.group(0)) if m else {}
    if not isinstance(content_obj, dict):
        content_obj = {}
except Exception as e:
    print(f"[warn] 生成标题/正文失败，保留旧值: {e}", file=sys.stderr)
    content_obj = {}

cp = fd.ROOT / "content.json"
c = json.loads(cp.read_text("utf-8"))
c["auto"] = {"asof": max(s["dates"][-1] for s in series.values()), "items": items}
if isinstance(content_obj.get("headline"), str) and content_obj["headline"].strip():
    c["headline"] = content_obj["headline"].strip()
if isinstance(content_obj.get("summary"), list) and content_obj["summary"]:
    c["summary"] = [str(x).strip() for x in content_obj["summary"] if str(x).strip()]
if isinstance(content_obj.get("sections"), list) and content_obj["sections"]:
    secs = []
    for sec in content_obj["sections"]:
        if isinstance(sec, dict) and sec.get("title") and isinstance(sec.get("body"), list):
            secs.append({"title": str(sec["title"]).strip(),
                         "body": [str(x).strip() for x in sec["body"] if str(x).strip()]})
    want = {"一、全球市场", "二、中国宏观", "三、策略观点"}
    if {s["title"] for s in secs} == want and all(s["body"] for s in secs):
        c["sections"] = secs
cp.write_text(json.dumps(c, ensure_ascii=False, indent=1), "utf-8")
fd.build()
