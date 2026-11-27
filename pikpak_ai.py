import asyncio
import hashlib
import json
import os
import re

import httpx

import pikpak_dedup as pd
from pikpak_ads import split_name

CONFIG_FILE = pd.DATA_DIR / "ai_config.json"
RESULTS_FILE = pd.DATA_DIR / "ai_results.json"
BATCH = 25
TIMEOUT = 90
RETRY_WAIT = 2.0
FORBIDDEN = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
PRESETS = {
    "zhipu": {"label": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4-flash"},
    "ark": {"label": "火山方舟", "base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": ""},
    "deepseek": {"label": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    "openai": {"label": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    "ollama": {"label": "Ollama（本机）", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b"},
    "custom": {"label": "自定义", "base_url": "", "model": ""},
}
SYSTEM_PROMPT = (
    "你是网盘文件整理助手。用户会发来一个 JSON：{\"items\":[{\"i\":序号,\"name\":名称,\"kind\":\"file\"或\"folder\",\"size\":字节数}]}。\n"
    "请逐项判断，只输出 JSON，不要输出任何其他文字。输出格式：\n"
    "{\"items\":[{\"i\":0,\"ad\":false,\"clean\":\"清理后的名称\",\"reason\":\"简短理由\"}]}\n"
    "判断规则：\n"
    "1. ad（布尔值）：这一项本身是否是广告、推广或引流用的垃圾，而不是正常内容。例如推广图片或动图、二维码、"
    "网站的“地址发布器”或安装包、宣传短片、网页快捷方式（.url/.html/.mhtml）、引流用的压缩包。"
    "注意：带网站域名前缀的正常视频、图片、压缩包不算广告，它们的 ad 为 false，只需要清理名称。\n"
    "2. clean（字符串）：清理后的完整名称。只做减法：去掉域名、网址、二维码、扫码、地址发布器、官网、电报、加群等引流文字，"
    "以及因此多出来的分隔符；保留原有的内容描述文字和扩展名。不翻译、不缩写、不改写、不补充。"
    "如果名称不需要清理，或你不确定怎么清理，填空字符串。ad 为 true 时 clean 填空字符串。\n"
    "3. reason（字符串）：不超过 20 个字的中文理由。\n"
    "必须覆盖输入里的每一个序号 i。"
)


class AIError(Exception):
    pass


def load_config():
    cfg = {}
    if CONFIG_FILE.exists():
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except ValueError:
            cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    for key, env in (("base_url", "PIKPAK_AI_BASE_URL"), ("api_key", "PIKPAK_AI_API_KEY"), ("model", "PIKPAK_AI_MODEL")):
        if not cfg.get(key) and os.environ.get(env):
            cfg[key] = os.environ[env]
    return cfg


def save_config(base_url, model, api_key=None):
    old = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.exists() else {}
    key = (api_key or "").strip() or (old.get("api_key") if isinstance(old, dict) else "") or ""
    pd.DATA_DIR.mkdir(exist_ok=True)
    pd.save_json(CONFIG_FILE, {"base_url": (base_url or "").strip(), "model": (model or "").strip(), "api_key": key})
    return load_config()


def public_config():
    cfg = load_config()
    key = cfg.get("api_key") or ""
    masked = key[:3] + "****" + key[-4:] if len(key) >= 8 else ("****" if key else "")
    return {"base_url": cfg.get("base_url", ""), "model": cfg.get("model", ""), "api_key_set": bool(key), "api_key_masked": masked, "presets": PRESETS}


def is_ready(cfg=None):
    cfg = cfg or load_config()
    return bool(cfg.get("base_url") and cfg.get("model"))


def result_key(kind, name, size):
    return hashlib.sha1(f"{kind}|{name}|{size}".encode("utf-8")).hexdigest()


def load_results():
    if RESULTS_FILE.exists():
        try:
            data = json.loads(RESULTS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
    return {}


def save_results(results):
    pd.save_json(RESULTS_FILE, results)


def sanitize_clean(original, clean, is_folder):
    clean = (clean or "").strip()
    if not clean or clean == original or FORBIDDEN.search(clean) or len(clean) > 255:
        return ""
    old_stem, old_ext = split_name(original, is_folder)
    stem, ext = split_name(clean, is_folder)
    if not is_folder and (ext.lower() != old_ext.lower() or not stem):
        return ""
    if stem == old_stem:
        return ""
    return clean


def parse_reply(text):
    brace, bracket = text.find("{"), text.find("[")
    if brace < 0 and bracket < 0:
        raise AIError("模型没有返回 JSON")
    if brace < 0 or 0 <= bracket < brace:
        start, end = bracket, text.rfind("]")
    else:
        start, end = brace, text.rfind("}")
    if end <= start:
        raise AIError("模型没有返回完整的 JSON")
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        raise AIError("模型返回的 JSON 无法解析") from None
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise AIError("模型返回的内容里没有 items 列表")
    return items


async def chat(cfg, messages):
    if not is_ready(cfg):
        raise AIError("尚未配置 AI 模型：请先打开「AI 设置」填写接口地址、模型名称和密钥")
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    body = {"model": cfg["model"], "messages": messages, "temperature": 0}
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        data = None
        for attempt in range(3):
            try:
                resp = await client.post(url, headers=headers, json=body)
            except httpx.HTTPError as e:
                if attempt == 2:
                    raise AIError(f"连接 AI 接口失败：{e}") from None
            else:
                if resp.status_code < 400:
                    data = resp.json()
                    break
                if resp.status_code not in (429, 500, 502, 503, 504) or attempt == 2:
                    raise AIError(f"AI 接口返回 {resp.status_code}：{resp.text[:200]}")
            await asyncio.sleep(RETRY_WAIT * (attempt + 1))
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise AIError("AI 接口返回的内容无法识别") from None
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


async def ping(cfg):
    return (await chat(cfg, [{"role": "user", "content": "只回复两个字：正常"}])).strip()[:50]


async def analyze_batch(cfg, items):
    payload = [{"i": i, "name": it["name"], "kind": it["kind"], "size": it["size"]} for i, it in enumerate(items)]
    content = await chat(cfg, [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": json.dumps({"items": payload}, ensure_ascii=False)}])
    out = {}
    for raw in parse_reply(content):
        if not isinstance(raw, dict):
            continue
        try:
            i = int(raw.get("i"))
        except (TypeError, ValueError):
            continue
        if not 0 <= i < len(items):
            continue
        ad = bool(raw.get("ad"))
        out[i] = {
            "ad": ad,
            "clean": "" if ad else str(raw.get("clean") or "")[:255],
            "reason": str(raw.get("reason") or "")[:80],
            "model": cfg.get("model", ""),
            "time": pd.now_iso(),
        }
    return out
