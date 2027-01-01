#!/usr/bin/env python3
"""个人知识汇总采集器：中文热榜 + 海外政经 RSS -> 过滤、分类、去重 -> data.js

仅使用 Python 标准库，无需安装依赖。
用法：
    python3 collect.py                 # 规则过滤，保留英文原题
    AI_API_KEY=sk-xxx python3 collect.py   # 启用 AI 兴趣打分 + 海外标题/摘要中文翻译
    AI_API_KEY=sk-xxx python3 collect.py --no-ai   # 只翻译，不打分

输出：
    data.js     供 index.html 直接加载
    latest.json     结构化数据，方便二次处理
"""

import argparse
import email.utils
import hashlib
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")
TZ_CN = timezone(timedelta(hours=8))
NEWSNOW_API = "https://newsnow.busiyi.world/api/s"

# 海外专业信源：白名单源，信任其编辑质量，只做黑名单与去重
RSS_FEEDS = [
    {"id": "bbg-economics", "name": "Bloomberg Economics", "region": "global", "category": "经济",
     "url": "https://www.bloomberg.com/feeds/economics/news.rss"},
    {"id": "bbg-markets", "name": "Bloomberg Markets", "region": "global", "category": "经济",
     "url": "https://www.bloomberg.com/feeds/markets/news.rss"},
    {"id": "bbg-politics", "name": "Bloomberg Politics", "region": "global", "category": "时政",
     "url": "https://www.bloomberg.com/feeds/politics/news.rss"},
    {"id": "bbg-opinion", "name": "Bloomberg Opinion", "region": "global", "category": "观点",
     "url": "https://www.bloomberg.com/feeds/bview/news.rss"},
    {"id": "bbg-businessweek", "name": "Bloomberg Businessweek", "region": "global", "category": "趋势",
     "url": "https://www.bloomberg.com/feeds/businessweek/news.rss"},
    {"id": "gnews-reuters", "name": "Google News / Reuters", "region": "global", "category": "经济",
     "url": "https://news.google.com/rss/search?q=when:24h+site:reuters.com&hl=en-US&gl=US&ceid=US:en"},
    {"id": "gnews-bloomberg", "name": "Google News / Bloomberg", "region": "global", "category": "经济",
     "url": "https://news.google.com/rss/search?q=when:24h+site:bloomberg.com&hl=en-US&gl=US&ceid=US:en"},

    # 评论员 / 观点文章
    {"id": "gnews-opinion", "name": "Google News / 评论专栏", "region": "global", "category": "观点",
     "url": "https://news.google.com/rss/search?q=when:7d+site:project-syndicate.org&hl=en-US&gl=US&ceid=US:en"},
    {"id": "gnews-commentary", "name": "Google News / Commentary", "region": "global", "category": "观点",
     "url": "https://news.google.com/rss/search?q=when:24h+commentary+OR+op-ed+OR+analysis+economy&hl=en-US&gl=US&ceid=US:en"},

    # 调研报告 / 机构研究
    {"id": "gnews-research-en", "name": "Google News / 机构报告", "region": "global", "category": "研报",
     "url": "https://news.google.com/rss/search?q=when:7d+IMF+report+OR+OECD+outlook+OR+survey&hl=en-US&gl=US&ceid=US:en"},
    {"id": "gnews-research-cn", "name": "Google News / 中文研报", "region": "cn", "category": "研报",
     "url": "https://news.google.com/rss/search?q=when:7d+研报+OR+调研报告+OR+白皮书&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"},

    # 股市 / 加密货币 / 期货大宗行情
    {"id": "cointelegraph", "name": "Cointelegraph", "region": "global", "category": "行情",
     "url": "https://cointelegraph.com/rss"},
    {"id": "marketwatch", "name": "MarketWatch", "region": "global", "category": "行情",
     "url": "https://feeds.content.dowjones.io/public/rss/mw_topstories"},
    {"id": "cnbc-markets", "name": "CNBC Markets", "region": "global", "category": "行情",
     "url": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114"},
    {"id": "gnews-futures", "name": "Google News / 期货大宗", "region": "global", "category": "行情",
     "url": "https://news.google.com/rss/search?q=when:24h+futures+OR+commodities+OR+oil+prices&hl=en-US&gl=US&ceid=US:en"},
    {"id": "gnews-crypto", "name": "Google News / 加密货币", "region": "global", "category": "行情",
     "url": "https://news.google.com/rss/search?q=when:24h+bitcoin+OR+ethereum+OR+crypto&hl=en-US&gl=US&ceid=US:en"},
]

# 中文热榜：必须命中兴趣词才保留，避免娱乐化噪音
HOTLIST_PLATFORMS = [
    {"id": "wallstreetcn-hot", "name": "华尔街见闻", "domain": "wallstreetcn.com"},
    {"id": "cls-hot", "name": "财联社", "domain": "cls.cn"},
    {"id": "thepaper", "name": "澎湃新闻", "domain": "thepaper.cn"},
    {"id": "toutiao", "name": "今日头条", "domain": "toutiao.com"},
    {"id": "baidu", "name": "百度热搜", "domain": "baidu.com"},
    {"id": "zhihu", "name": "知乎", "domain": "zhihu.com"},
    {"id": "weibo", "name": "微博", "domain": "weibo.com"},
]

# 兴趣词与板块映射（按优先级从上到下匹配；细分板块放在前面优先命中）
CATEGORY_KEYWORDS = [
    ("行情", ["行情", "股价", "美股", "A股", "港股", "指数", "大盘", "收盘", "开盘", "涨停",
              "期货", "原油", "黄金", "比特币", "以太坊", "加密货币", "数字资产", "币圈", "大宗商品",
              "stock", "shares", "index", "nasdaq", "s&p", "dow", "rally", "selloff", "futures",
              "bitcoin", "ethereum", "crypto", "commodity", "oil", "gold", "token"]),
    ("观点", ["观点", "评论", "社论", "专栏", "评论员", "述评", "时评", "深度解读", "深度分析",
              "opinion", "commentary", "editorial", "columnist", "op-ed", "perspective", "analysis"]),
    ("研报", ["研报", "调研", "白皮书", "研究报告", "调查报告", "机构报告", "展望", "预测", "券商",
              "report", "survey", "research", "whitepaper", "outlook", "forecast", "study"]),
    ("经济", ["经济", "宏观", "货币政策", "利率", "通胀", "就业", "GDP", "财政", "央行", "美联储",
              "市场", "股市", "债市", "汇率", "贸易", "关税", "出口", "进口", "消费", "产业",
              "economy", "inflation", "rates", "fed", "market", "stocks", "tariff", "trade",
              "gdp", "jobs", "central bank", "currency", "debt", "oil", "copper"]),
    ("国际", ["国际", "地缘", "冲突", "局势", "外交", "制裁", "谈判", "联合国", "全球",
              "世界", "战争", "能源", "航运", "峰会", "global", "world", "geopolit",
              "sanction", "conflict", "diplomacy", "war", "energy", "summit"]),
    ("时政", ["政策", "国务院", "部署", "会议", "公报", "法规", "监管", "立法", "选举", "政府",
              "politics", "policy", "government", "regulation", "congress", "election", "bill"]),
    ("趋势", ["趋势", "流行", "报告", "新业态", "消费趋势", "人工智能", "AI", "科技", "新能源",
              "气候", "生活方式", "trend", "report", "consumer", "technology", "AI", "climate"]),
    ("社会", ["民生", "教育", "医疗", "社保", "人口", "公共安全", "城市", "住房", "交通",
              "population", "health", "education", "housing", "society", "public"]),
]

# 全局排除词：命中即丢弃
BLOCK_WORDS = [
    "明星", "八卦", "绯闻", "恋情", "带货", "直播卖货", "抽奖", "福利", "广告", "推广", "软文",
    "震惊", "太可怕", "竟然", "标题党", "吃瓜", "综艺", "粉丝", "塌房", "球赛", "比分",
    "好莱坞", "电影", "票房", "演员", "歌手", "演唱会", "电视剧", "导演", "网红", "选秀",
    "NBA", "足球", "电竞", "旅游打卡", "美食探店",
    "sponsored", "advertisement", "podcast", "video", "listen to", "watch",
    "hollywood", "actor", "actress", "celebrity", "box office", "movie", "film",
    "oscar", "grammy", "concert", "album", "singer", "musician", "sport", "nba",
]

# 中文热榜兴趣白名单（命中任意一个才保留）
CN_INTEREST_WORDS = [
    "政策", "经济", "宏观", "市场", "央行", "利率", "通胀", "就业", "财政", "贸易", "关税",
    "国际", "全球", "局势", "外交", "冲突", "能源", "社会", "民生", "教育", "医疗", "人口",
    "趋势", "报告", "消费", "科技", "AI", "产业", "监管", "楼市", "股市", "安全", "气候",
    "观点", "评论", "社论", "专栏", "研报", "调研", "白皮书", "券商", "展望", "预测",
    "行情", "股价", "指数", "大盘", "收盘", "涨跌", "期货", "原油", "黄金", "比特币",
    "加密货币", "数字资产", "美股", "A股", "港股", "coin", "bitcoin", "crypto",
]

# 中文热点优先，给中文与海外分别设配额，避免海外 RSS 挤占中文热榜名额
MAX_CN_PER_CATEGORY = 8
MAX_GLOBAL_PER_CATEGORY = 5
MAX_PER_SOURCE = 5


def fetch(url, timeout=12):
    # URL 查询词可能含中文（如中文研报源），需转成 %XX 才能交给 urllib
    url = urllib.parse.quote(url, safe=":/?&=%+.,;@#$*()[]_-~!")
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/rss+xml, application/xml, application/json, text/xml, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def clean_text(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()[:220]


def is_blocked(text):
    low = text.lower()
    return any(w.lower() in low for w in BLOCK_WORDS)


def classify(title, summary, fallback):
    text = (title + " " + summary).lower()
    for cat, words in CATEGORY_KEYWORDS:
        if any(w.lower() in text for w in words):
            return cat
    return fallback


def to_cn_time(pub_date):
    if not pub_date:
        return datetime.now(TZ_CN).strftime("%H:%M")
    try:
        dt = email.utils.parsedate_to_datetime(pub_date)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TZ_CN).strftime("%H:%M")
    except Exception:
        return datetime.now(TZ_CN).strftime("%H:%M")


def norm_key(title):
    return re.sub(r"[\s\W_]+", "", title.lower())[:40]


def read_rss(feed):
    out = []
    try:
        raw = fetch(feed["url"])
        root = ET.fromstring(raw)
        items = root.findall(".//item")
        if not items:
            items = root.findall(".//{http://www.w3.org/2005/Atom}entry")
        for node in items[:30]:
            def get(name):
                e = node.find(name)
                return (e.text or "").strip() if e is not None else ""

            title = clean_text(get("title"))
            link = get("link")
            if not link:
                a = node.find("link")
                link = a.attrib.get("href", "") if a is not None else ""
            summary = clean_text(get("description") or get("summary"))
            pub = get("pubDate") or get("published") or get("updated")
            if not title or not link.startswith("http") or is_blocked(title):
                continue
            cat = classify(title, summary, feed["category"])
            out.append({
                "id": feed["id"] + "-" + hashlib.md5(norm_key(title).encode("utf-8")).hexdigest()[:12],
                "category": cat,
                "source": feed["name"],
                "region": feed["region"],
                "title": title,
                "summary": summary,
                "time": to_cn_time(pub),
                "url": link,
            })
        print(f"[ok] RSS {feed['name']}: {len(out)} 条")
    except Exception as e:
        print(f"[warn] RSS {feed['name']} 失败: {e}", file=sys.stderr)
    return out


def read_hotlist(platform):
    out = []
    url = f"{NEWSNOW_API}?id={platform['id']}&latest"
    try:
        data = json.loads(fetch(url, timeout=10).decode("utf-8"))
        for idx, item in enumerate(data.get("items", [])[:30]):
            title = clean_text(item.get("title", ""))
            link = item.get("url", "")
            if not title or not link.startswith("https"):
                continue
            host = urllib.parse.urlparse(link).netloc
            if platform["domain"] not in host:
                continue
            if is_blocked(title):
                continue
            if not any(w.lower() in title.lower() for w in CN_INTEREST_WORDS):
                continue
            cat = classify(title, "", "时政")
            out.append({
                "id": platform["id"] + "-" + hashlib.md5(norm_key(title).encode("utf-8")).hexdigest()[:12],
                "category": cat,
                "source": platform["name"],
                "region": "cn",
                "title": title,
                "summary": "",
                "time": datetime.now(TZ_CN).strftime("%H:%M"),
                "url": link,
            })
        print(f"[ok] 热榜 {platform['name']}: {len(out)} 条")
    except Exception as e:
        print(f"[warn] 热榜 {platform['name']} 失败: {e}", file=sys.stderr)
    return out


def call_llm_json(endpoint, api_key, model, prompt, timeout=60):
    """调用 OpenAI 兼容接口并要求返回 JSON 数组，异常由调用方处理。"""
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
    }).encode("utf-8")
    req = urllib.request.Request(endpoint, data=body, headers={
        "Authorization": "Bearer " + api_key,
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        choice = json.loads(resp.read().decode("utf-8"))["choices"][0]
        reason = choice.get("finish_reason")
        if reason in ("content_filter", "length"):
            raise RuntimeError("模型输出异常：" + str(reason))
        content = choice["message"]["content"]
    return json.loads(re.sub(r"^```(?:json)?|```$", "", content.strip()))


def ai_score(items, api_key, api_base, model):
    """可选的 AI 兴趣打分，分批调用，单批失败回退规则结果。"""
    endpoint = api_base.rstrip("/") + "/chat/completions"
    profile = Path(__file__).with_name("config") / "ai_interests.txt"
    interests = profile.read_text(encoding="utf-8") if profile.exists() else "政治、经济、社会、趋势、国际局势"
    cat_names = "/".join(c for c, _ in CATEGORY_KEYWORDS)
    valid_cats = {c for c, _ in CATEGORY_KEYWORDS}
    result = []
    for start in range(0, len(items), 50):
        batch = items[start:start + 50]
        cand = [{"id": i["id"], "title": i["title"], "summary": (i["summary"] or "")[:120]} for i in batch]
        prompt = ("你是个人新闻筛选助手。根据用户兴趣，给每条新闻打 0-1 的相关度分数并归入"
                  "「" + cat_names + "」之一，只返回 JSON 数组，字段为 id, score, category。\n"
                  "兴趣：" + interests[:1500] + "\n候选：" + json.dumps(cand, ensure_ascii=False))
        try:
            scores = call_llm_json(endpoint, api_key, model, prompt)
            by_id = {s["id"]: s for s in scores if "id" in s}
        except Exception as e:
            print(f"[warn] AI 打分第 {start // 50 + 1} 批回退规则: {e}", file=sys.stderr)
            result.extend(batch)
            continue
        for i in batch:
            s = by_id.get(i["id"])
            if not s or float(s.get("score", 0)) >= 0.6:
                if s and s.get("category") in valid_cats:
                    i["category"] = s["category"]
                result.append(i)
    print(f"[ok] AI 打分保留 {len(result)}/{len(items)} 条")
    return result


def translate_batch(batch, endpoint, api_key, model):
    """翻译一小批条目，返回 {id: {title_zh, summary_zh}}；异常由调用方处理。"""
    cand = [{"id": i["id"], "title": i["title"], "summary": i["summary"]} for i in batch]
    prompt = (
        "你是新闻翻译助手。把下列英文新闻的标题与摘要准确翻译成中文，"
        "忠实原意，不增删观点，保留人名、机构名、数字和通用译名。"
        "只返回 JSON 数组，字段为 id, title_zh, summary_zh。\n"
        "候选：" + json.dumps(cand, ensure_ascii=False)
    )
    rows = call_llm_json(endpoint, api_key, model, prompt, timeout=90)
    return {r["id"]: r for r in rows if "id" in r}


def translate_items(items, api_key, api_base, model):
    """只翻译海外条目的标题与摘要，不抓全文；分批容错，失败条目保留英文原文。"""
    targets = [i for i in items if i["region"] == "global"]
    if not targets:
        return items
    endpoint = api_base.rstrip("/") + "/chat/completions"
    ok_count = 0
    for start in range(0, len(targets), 5):
        batch = targets[start:start + 5]
        try:
            by_id = translate_batch(batch, endpoint, api_key, model)
        except Exception as e:
            # 整批被拦截或解析失败时，拆成单条重试，避免连坐
            by_id = {}
            for i in batch:
                try:
                    by_id.update(translate_batch([i], endpoint, api_key, model))
                except Exception as e2:
                    print(f"[warn] 跳过翻译 {i['id']}: {e2}", file=sys.stderr)
        for i in batch:
            r = by_id.get(i["id"], {})
            if r.get("title_zh"):
                ok_count += 1
            i["title_zh"] = r.get("title_zh") or i["title"]
            i["summary_zh"] = r.get("summary_zh") or i["summary"]
    print(f"[ok] 已翻译 {ok_count}/{len(targets)} 条海外标题与摘要")
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-ai", action="store_true", help="禁用 AI 兴趣打分")
    ap.add_argument("--no-translate", action="store_true", help="禁用海外标题/摘要翻译")
    ap.add_argument("--out-dir", default=str(Path(__file__).parent))
    args = ap.parse_args()

    items = []
    for feed in RSS_FEEDS:
        items.extend(read_rss(feed))
    for platform in HOTLIST_PLATFORMS:
        items.extend(read_hotlist(platform))

    # 去重
    seen = set()
    unique = []
    for i in items:
        k = norm_key(i["title"])
        if k and k not in seen:
            seen.add(k)
            unique.append(i)

    api_key = os.environ.get("AI_API_KEY", "").strip()
    api_base = os.environ.get("AI_API_BASE", "").strip() or "https://api.deepseek.com/v1"
    model = os.environ.get("AI_MODEL", "").strip() or "deepseek-chat"
    if api_key and not args.no_ai:
        unique = ai_score(unique, api_key, api_base, model)

    # 按板块分别给中文与海外设配额，再交错排列；中文热点优先，海外政经作补充
    buckets = {}
    for i in unique:
        buckets.setdefault(i["category"], []).append(i)
    final = []
    for cat, _ in CATEGORY_KEYWORDS:
        picked = {"cn": [], "global": []}
        per_source = {}
        for i in buckets.get(cat, []):
            region_key = "cn" if i["region"] == "cn" else "global"
            cap = MAX_CN_PER_CATEGORY if region_key == "cn" else MAX_GLOBAL_PER_CATEGORY
            if len(picked[region_key]) >= cap:
                continue
            if per_source.get(i["source"], 0) >= MAX_PER_SOURCE:
                continue
            per_source[i["source"]] = per_source.get(i["source"], 0) + 1
            picked[region_key].append(i)
        cn, gl = picked["cn"], picked["global"]
        for idx in range(max(len(cn), len(gl))):
            if idx < len(cn):
                final.append(cn[idx])
            if idx < len(gl):
                final.append(gl[idx])

    # 仅对最终展示的海外条目翻译标题与摘要
    if api_key and not args.no_translate:
        final = translate_items(final, api_key, api_base, model)

    payload = {
        "updated_at": datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M (北京时间)"),
        "source_count": len(RSS_FEEDS) + len(HOTLIST_PLATFORMS),
        "items": final,
    }
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "data.js").write_text(
        "// 由 collect.py 自动生成，请勿手工编辑\nwindow.BRIEF_DATA = " +
        json.dumps(payload, ensure_ascii=False, indent=2) + ";\n",
        encoding="utf-8",
    )
    print(f"[done] 共 {len(final)} 条，已写入 {out / 'data.js'}")


if __name__ == "__main__":
    main()
