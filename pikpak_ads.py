import re
from collections import OrderedDict

MB = 1024 * 1024
SURE_TLDS = frozenset({"cc", "vip", "xyz", "top", "icu", "cyou", "sbs", "cfd", "lol", "pw", "cn", "hk", "tw"})
COMMON_TLDS = frozenset(
    "com net org tv me co la io app us in jp kr info site online club link pro shop store fun one live to ai gg biz mobi run win bid red".split()
)
LONG_LABEL_TLDS = frozenset({"com", "net", "org"})
WEB_EXTS = frozenset({"url", "mhtml", "html", "htm", "website", "lnk"})
IMAGE_EXTS = frozenset({"gif", "png", "jpg", "jpeg", "webp", "bmp"})
ARCHIVE_EXTS = frozenset({"zip", "rar", "7z", "apk", "exe", "dmg", "pkg", "msi"})
VIDEO_EXTS = frozenset({"mp4", "mkv", "avi", "mov", "wmv", "m4v", "ts", "webm", "flv", "rmvb", "mpg", "mpeg"})
CONTACT_WORDS = (
    "扫码获取地址", "扫码获取", "扫码关注", "扫码添加", "扫码下载", "扫码进入", "获取地址", "地址获取",
    "地址大全", "网址大全", "最新网址", "备用网址",
    "扫码", "掃碼", "二维码", "二維碼", "扫一扫", "长按识别", "長按識別",
    "地址发布器", "地址發布器", "发布器", "發布器", "发布页", "發布頁", "发布地址", "發布地址",
    "新地址", "最新地址", "永久地址", "备用地址", "備用地址", "地址发布", "地址發布",
    "官网", "官網", "官方网址", "官方網址", "网址", "網址",
    "防丢", "防丟", "防丢失", "防走失", "防迷路", "防失联", "防失聯",
    "电报", "電報", "纸飞机", "紙飛機", "电报群", "電報群", "tg群", "tg频道", "tg頻道",
    "群号", "群號", "加群", "进群", "進群", "入群", "qq群",
    "公众号", "微信公众号", "微信号", "加微信", "威信",
)
WEAK_CONTACTS = frozenset({"官网", "官網", "官方网址", "官方網址", "网址", "網址", "tg频道", "tg頻道"})
PROMO_WORDS = (
    "交友", "聊天", "直播", "线上", "線上", "在线", "在線", "情报", "情報",
    "点击进入", "點擊進入", "有惊喜", "有驚喜",
    "社区", "社區", "论坛", "論壇", "福利", "同城", "约会", "約會",
)
CONTACT_SET = frozenset(CONTACT_WORDS)
_WORDS = sorted(CONTACT_SET | frozenset(PROMO_WORDS), key=len, reverse=True)
KW_RE = re.compile("|".join(re.escape(w) for w in _WORDS))
DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9@.])(?<![A-Za-z0-9]\-)"
    r"((?:(?:https?|ftp)://)?(?:www\d?\.)?([A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?)\.([A-Za-z]{2,10}))"
    r"(?![A-Za-z0-9])"
)
CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
GLUE = r"\s\-_—–·|/\\:：,，.。@＠!！?？=+【】\[\]()（）<>《》「」『』"
GLUE_RE = re.compile(f"[{GLUE}]")
STRIP_CHARS = " \t\r\n-_—–·.。@＠:：,，、;；!！?？=+"
EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,5}$")
CACHE = OrderedDict()
CACHE_LIMIT = 200000


def split_name(name, is_folder=False):
    if is_folder:
        return name, ""
    m = EXT_RE.search(name)
    if m and m.start() > 0:
        return name[: m.start()], name[m.start():]
    return name, ""


def is_domain(label, has_prefix, tld):
    tld, label = tld.lower(), label.lower()
    if has_prefix or tld in SURE_TLDS:
        return True
    if tld not in COMMON_TLDS:
        return False
    if any(ch.isdigit() for ch in label):
        return True
    return tld in LONG_LABEL_TLDS and len(label) >= 5


def domain_ranges(text):
    out = []
    for m in DOMAIN_RE.finditer(text):
        if is_domain(m.group(2), bool(m.group(1)[: m.start(2) - m.start(1)]), m.group(3)):
            out.append((m.start(1), m.end(1)))
    return out


def compact_with_positions(text):
    out, pos, i, n = [], [], 0, len(text)
    while i < n:
        if GLUE_RE.match(text[i]) and out and CJK_RE.match(text[pos[-1]]):
            j = i
            while j < n and GLUE_RE.match(text[j]):
                j += 1
            if j < n and CJK_RE.match(text[j]):
                i = j
                continue
        out.append(text[i])
        pos.append(i)
        i += 1
    return "".join(out), pos


def keyword_hits(text):
    compact, pos = compact_with_positions(text)
    contacts, promos, hits = set(), set(), []
    for m in KW_RE.finditer(compact):
        word = m.group(0)
        if word in CONTACT_SET:
            contacts.add(word)
        else:
            promos.add(word)
        hits.append((pos[m.start()], pos[m.end() - 1] + 1, word))
    return sorted(contacts), sorted(promos), hits


def merge_ranges(ranges):
    out = []
    for a, b in sorted(ranges):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return [list(r) for r in out]


def propose_name(name, is_folder, domains, contacts):
    stem, ext = split_name(name, is_folder)
    cuts, prev = [], 0
    for a, b in sorted(domains + contacts):
        if a < prev:
            continue
        while a > prev and GLUE_RE.match(stem[a - 1]):
            a -= 1
        while b < len(stem) and GLUE_RE.match(stem[b]):
            b += 1
        if a == prev and b == len(stem):
            continue
        cuts.append((a, b))
        prev = b
    parts, prev = [], 0
    for a, b in cuts:
        if a > prev:
            parts.append(("text", stem[prev:a]))
        parts.append(("gap", stem[a:b]))
        prev = b
    if prev < len(stem):
        parts.append(("text", stem[prev:]))
    if not any(kind == "gap" for kind, _ in parts):
        return "", "去掉后名称为空"
    out = []
    for i, (kind, value) in enumerate(parts):
        if kind == "text":
            out.append(value)
            continue
        right = next((v for k, v in parts[i + 1:] if k == "text"), "")
        if out and right and not (CJK_RE.match(out[-1][-1]) and CJK_RE.match(right[0])):
            out.append(" ")
    text = "".join(out)
    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"[【\[（(]\s*[】\]）)]", "", text)
    text = re.sub(r"\s+([,，。.!！?？…、;；:：])", r"\1", text)
    text = re.sub(r"([（《【\[])\s+", r"\1", text).strip(STRIP_CHARS)
    if not text:
        return "", "去掉后名称为空"
    cleaned = text + ext
    return (cleaned, "") if cleaned != name else ("", "没有需要去掉的内容")


def analyze(name, size=0, is_folder=False, spread=1):
    stem, ext = split_name(name, is_folder)
    ext_l = ext.lstrip(".").lower()
    domains = domain_ranges(stem)
    contacts, promos, hits = keyword_hits(stem)
    rules = [f"域名 {stem[a:b]}" for a, b in domains] + [f"关键词「{w}」" for w in contacts + promos]
    has_signal = bool(rules)
    bundled = spread >= 5
    is_image = ext_l in IMAGE_EXTS
    is_archive = ext_l in ARCHIVE_EXTS
    strong = sorted(set(contacts) - WEAK_CONTACTS)
    strong_ranges = [(a, b) for a, b, word in hits if word in CONTACT_SET and word not in WEAK_CONTACTS]
    ad, reason = False, ""
    if ext_l in WEB_EXTS:
        ad, reason = True, "网页或快捷方式文件"
    elif (is_image or is_archive) and (strong or (has_signal and bundled)):
        ad, reason = True, "图片或压缩包含引流词，或随很多不同的下载包重复出现"
    elif len(strong) >= 2:
        ad, reason = True, "同时含多个引流词"
    elif domains and bundled:
        ad, reason = True, "含域名，且同一文件曾在很多不同的下载包里出现"
    elif contacts and bundled:
        ad, reason = True, "含引流词，且曾在很多不同的下载包里出现"
    elif len(promos) >= 2 and bundled:
        ad, reason = True, "含推广词，且曾在很多不同的下载包里出现"
    dirty = bool(domains) or bool(strong_ranges)
    if ad:
        clean, note = "", "建议删除"
    elif dirty:
        clean, note = propose_name(name, is_folder, domains, strong_ranges)
    else:
        clean, note = "", ""
    return {
        "marks": merge_ranges(domains + [(a, b) for a, b, _ in hits]),
        "rules": rules,
        "ad": ad,
        "reasons": ([reason] if reason else []) + rules,
        "dirty": dirty,
        "clean": clean,
        "note": note,
    }


def analyze_cached(name, size=0, is_folder=False, spread=1):
    key = (name, is_folder, spread >= 5)
    hit = CACHE.get(key)
    if hit is not None:
        CACHE.move_to_end(key)
        return hit
    result = analyze(name, size, is_folder, spread)
    CACHE[key] = result
    if len(CACHE) > CACHE_LIMIT:
        CACHE.popitem(last=False)
    return result


def warm(index):
    seen = set()
    for f in index.file_by_id.values():
        key = (f.get("name", ""), f.get("hash"))
        if key not in seen:
            seen.add(key)
            analyze_cached(f.get("name", ""), f.get("size", 0), False, index.spread_of(f))
