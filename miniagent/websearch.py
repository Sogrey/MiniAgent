"""websearch：零依赖网页搜索（web_search 工具的引擎层）。

设计（2026-12-15 修订 roadmap 设计决策 #1）：
- 引擎三种，均不强制三方 key：
  bing     内置 keyless（cn.bing.com HTML SERP，国内直连可达），默认引擎；
           base_url 可覆盖为国际版 bing.com，结构一致
  searxng  自建/公共 SearXNG 实例 JSON API（base_url 必配，api_key 可选走 X-API-Key）
  custom   任意检索端点：url_template 里写 {q} 占位 + JSON 字段映射
           （results_path 点路径 + title/url/snippet 键名），适配私有端点
- 注册条件（用户定）：默认注册，与 web_fetch 同为开箱可用；
  config.websearch.enabled = false 时工具不下发（未注册）
- 安全：模型只传 query，引擎与端点完全来自用户配置，无 SSRF 面。
  这也是 searxng/custom 允许 localhost 端点的原因（web_fetch 禁本地，搜索端点是
  用户自己配的、模型改不了）
- 子代理白名单不含 web_search（禁网络决策不变，见 subagent.EXPLORE_TOOLS）
"""

import html as _html
import json
import re

_TIMEOUT = 30
_MAX_BYTES = 400_000
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# Bing SERP 解析（结构经真实页面校验，2026-12-15）：
# - 结果块 <li class="b_algo...">（class 后可能带变体、data-id 是无值属性）
# - 标题   <h2><a ... href="URL" ...>纯文本</a></h2>（href 属性顺序不固定，
#          绝对 https、无跳转包装；跨市场标题可能混 <strong>，strip 处理）
# - 摘要   <div class="b_caption"><p class="b_lineclampN" ...>文本</p></div>
#          （b_lineclamp 变体 1-4，class 后还挂 data-* 属性）
_BING_BLOCK = re.compile(r'<li class="b_algo[^"]*"[^>]*>')
_BING_TITLE = re.compile(r'<h2[^>]*>\s*<a[^>]*?\bhref="([^"]+)"[^>]*>(.*?)</a>', re.S)
_BING_SNIPPET = re.compile(r'<p[^>]*class="[^"]*b_lineclamp[^"]*"[^>]*>(.*?)</p>', re.S)
_BING_SNIPPET_FALLBACK = re.compile(r'<div class="b_caption"[^>]*>.*?<p[^>]*>(.*?)</p>', re.S)
_HTML_TAG = re.compile(r"<[^>]+>")
_WS_RUN = re.compile(r"\s+")


def is_enabled(config) -> bool:
    """web_search 是否可用：默认启用，只有显式 enabled=false 才关闭。"""
    ws = getattr(config, "websearch", None)
    if not isinstance(ws, dict):
        return True
    return ws.get("enabled", True) is not False


def _plain(text: str) -> str:
    """剥标签 + 实体解码 + 压空白（标题与摘要共用）。"""
    text = _html.unescape(_HTML_TAG.sub("", text or ""))
    return _WS_RUN.sub(" ", text).strip()


def resolve(ws: dict | None) -> dict:
    """校验并归一 websearch 配置块。坏配置早炸（ValueError），别等调用时翻车。"""
    cfg = dict(ws) if isinstance(ws, dict) else {}
    engine = str(cfg.get("engine") or "bing").strip().lower()
    if engine == "bing":
        cfg.setdefault("base_url", "https://cn.bing.com")
    elif engine in ("searxng", "custom"):
        if not str(cfg.get("base_url") or "").strip():
            raise ValueError(f"engine={engine} 需要配置 base_url")
    else:
        raise ValueError(f"未知搜索引擎 {engine!r}，可选 bing / searxng / custom")
    cfg["engine"] = engine
    cfg["base_url"] = str(cfg["base_url"]).rstrip("/")
    try:
        default_n = int(cfg.get("max_results", 5))
    except (TypeError, ValueError):
        raise ValueError(f"max_results 必须是整数，收到 {cfg.get('max_results')!r}")
    if default_n < 1 or default_n > 20:
        raise ValueError(f"max_results 取值 1-20，收到 {default_n}")
    cfg["max_results"] = default_n
    if engine == "custom" and "{q}" not in str(cfg.get("url_template") or ""):
        raise ValueError("custom 引擎需要 url_template 且包含 {q} 占位")
    return cfg


def _http_get(url: str, api_key: str = "", accept: str = "text/html,*/*"):
    """GET 并返回 (status, headers, body_bytes)。HTTP 错误不抛，直接带码返回。"""
    import urllib.error
    import urllib.request

    headers = {"User-Agent": _UA, "Accept": accept}
    if api_key:
        headers["X-API-Key"] = api_key
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            return getattr(resp, "status", 200) or 200, resp.headers, resp.read(_MAX_BYTES)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, b""
    except urllib.error.URLError as exc:
        raise RuntimeError(f"网络错误：{exc.reason}（{url}）")


def _parse_bing(raw: bytes) -> list[tuple[str, str, str]]:
    from .tools import _decode

    page = _decode(raw)
    # 剥 script/style：结果块里偶有内嵌脚本（CDATA 大量 <>/URL），防串污染
    page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S | re.I)
    scope_start = page.find('<ol id="b_results"')
    scope = page
    if scope_start >= 0:
        scope_end = page.find("</ol>", scope_start)
        if scope_end > scope_start:
            scope = page[scope_start:scope_end]
    starts = [m.start() for m in _BING_BLOCK.finditer(scope)]
    if not starts:
        return []
    results: list[tuple[str, str, str]] = []
    for i, pos in enumerate(starts):
        block = scope[pos : starts[i + 1] if i + 1 < len(starts) else len(scope)]
        m = _BING_TITLE.search(block)
        if not m or not m.group(1).startswith("http"):
            continue  # 非自然结果（卡片/去重块等）跳过
        url, title = _html.unescape(m.group(1)), _plain(m.group(2))
        snip_m = _BING_SNIPPET.search(block) or _BING_SNIPPET_FALLBACK.search(block)
        snippet = _plain(snip_m.group(1)) if snip_m else ""
        results.append((title, url, snippet))
    return results


def _result_url_unusable(url: str) -> bool:
    return not url.startswith("http")


def _dig(obj, path: str):
    """点路径取值：'data.items' → obj['data']['items']。"""
    cur = obj
    for part in [p for p in path.split(".") if p]:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _parse_custom(payload, cfg: dict) -> list[tuple[str, str, str]]:
    items = _dig(payload, str(cfg.get("results_path") or "")) if cfg.get("results_path") else None
    if items is None:
        items = payload.get("results") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ValueError("custom 引擎响应里找不到结果数组（检查 results_path 配置）")
    t_key, u_key, s_key = (str(cfg.get(k) or d) for k, d in
                           (("title_key", "title"), ("url_key", "url"), ("snippet_key", "content")))
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get(u_key) or "")
        if _result_url_unusable(url):
            continue
        out.append((str(item.get(t_key) or url), url, str(item.get(s_key) or "")))
    return out


def _fetch_results(cfg: dict, query: str) -> tuple[str, list[tuple[str, str, str]]]:
    """按引擎取结果，返回 (engine, [(title, url, snippet), ...])。"""
    from urllib.parse import quote_plus

    engine = cfg["engine"]
    if engine == "bing":
        url = f"{cfg['base_url']}/search?q={quote_plus(query)}"
        status, _headers, raw = _http_get(url)
        if status != 200 or not raw:
            raise RuntimeError(f"搜索请求失败：HTTP {status}（{cfg['base_url']}）")
        return engine, _parse_bing(raw)
    if engine == "searxng":
        url = f"{cfg['base_url']}/search?q={quote_plus(query)}&format=json"
        status, headers, raw = _http_get(url, api_key=str(cfg.get("api_key") or ""),
                                         accept="application/json")
        if status == 403:
            hint = "JSON 输出未启用或 api_key 无效（SearXNG 需要 settings.json 的 search.formats 含 json）"
            raise RuntimeError(f"SearXNG 拒绝访问：HTTP 403，{hint}")
        if status != 200 or not raw:
            raise RuntimeError(f"SearXNG 请求失败：HTTP {status}（{cfg['base_url']}）")
        try:
            items = json.loads(raw).get("results") or []
        except (ValueError, AttributeError):
            raise RuntimeError("SearXNG 响应不是合法 JSON（实例可能未启用 format=json）")
        out = []
        for item in items:
            if not isinstance(item, dict) or _result_url_unusable(str(item.get("url") or "")):
                continue
            out.append((str(item.get("title") or item["url"]), item["url"],
                        str(item.get("content") or "")))
        return engine, out
    # custom
    url = str(cfg["url_template"]).replace("{q}", quote_plus(query))
    status, _headers, raw = _http_get(url, api_key=str(cfg.get("api_key") or ""),
                                      accept="application/json")
    if status != 200 or not raw:
        raise RuntimeError(f"custom 引擎请求失败：HTTP {status}（{url}）")
    try:
        payload = json.loads(raw)
    except ValueError:
        raise RuntimeError("custom 引擎响应不是合法 JSON（HTML 响应请改用 bing 引擎或换 JSON 端点）")
    return engine, _parse_custom(payload, cfg)


def search(ws: dict | None, query: str, max_results: int | None = None) -> str:
    """执行搜索并格式化结果文本（web_search 工具的入口）。

    配置坏（ValueError）与网络/引擎错（RuntimeError）都往上抛，
    由 tools.execute 统一包成 [error] 文案。
    """
    cfg = resolve(ws)
    q = str(query or "").strip()
    if not q:
        raise ValueError("query 不能为空")
    n = max_results if max_results else cfg["max_results"]
    if n < 1 or n > 20:
        raise ValueError(f"max_results 取值 1-20，收到 {n}")
    engine, items = _fetch_results(cfg, q)
    items = items[:n]
    head = f"# web_search: {q}（engine={engine}）"
    if not items:
        return head + "\n# 无结果。可换关键词重试，或改用 web_fetch 直接抓已知 URL。"
    lines = [head]
    for i, (title, url, snippet) in enumerate(items, 1):
        lines.append(f"\n{i}. {title}\n   {url}")
        if snippet:
            snippet = snippet[:300] + ("…" if len(snippet) > 300 else "")
            lines.append(f"   {snippet}")
    lines.append("\n# 深读某条结果用 web_fetch 抓 URL；结果不相关就换关键词。")
    return "\n".join(lines)
