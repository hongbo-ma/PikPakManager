import argparse
import os
import re
import sys

from playwright.sync_api import sync_playwright

MARKER = "[测试数据] 这是假数据"
results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail != "" else ""))


def sel_rows(page):
    return page.evaluate("[...document.querySelectorAll('tr.row.sel')].map(e => +e.dataset.i)")


def vn(page):
    return page.evaluate("view.length")


def text(page, selector):
    return page.locator(selector).text_content() or ""


def wait_rows(page, n, timeout=20000):
    page.wait_for_function(f"document.querySelectorAll('tr.row').length === {n}", timeout=timeout)


def wait_running(page):
    page.wait_for_function("!document.getElementById('mprog').classList.contains('hidden')", timeout=15000)


def wait_done(page, title="完成", timeout=90000):
    page.wait_for_function(f"['{title}', '任务中断', '连接中断'].includes(document.getElementById('mtitle').textContent)", timeout=timeout)


def drag(page, a, b=None, ctrl=False, to=None, hold=0.0):
    ba = page.locator(f"tr.row >> nth={a}").bounding_box()
    x1, y1 = ba["x"] + 220, ba["y"] + ba["height"] / 2
    if to is None:
        bb = page.locator(f"tr.row >> nth={b}").bounding_box()
        x2, y2 = bb["x"] + 220, bb["y"] + bb["height"] / 2
    else:
        x2, y2 = to
    if ctrl:
        page.keyboard.down("Control")
    page.mouse.move(x1, y1)
    page.mouse.down()
    page.mouse.move(x1 + 40, (y1 + y2) / 2)
    mid = page.evaluate("document.querySelectorAll('tr.pv').length")
    page.mouse.move(x2, y2, steps=14)
    if hold:
        page.wait_for_timeout(int(hold * 1000))
    page.mouse.up()
    if ctrl:
        page.keyboard.up("Control")
    return mid


def sorted_by(page, key, desc=False):
    op = ">=" if desc else "<="
    return page.evaluate(f"view.every((x, i, a) => i === 0 || a[i - 1][{key!r}] {op} x[{key!r}])")


def run(page, base):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
    page.goto(base)
    page.wait_for_function("document.querySelectorAll('tr.row').length > 0", timeout=20000)
    names = page.eval_on_selector_all("td.name .nm", "els => els.map(e => e.textContent)")
    check("安全守卫：连接的是测试用假数据服务", MARKER in names, ", ".join(names))
    if MARKER not in names:
        print("  中止：目标不是假数据服务，拒绝执行删除类测试")
        return False
    check("根目录按大小降序，My Pack 排第一", names[0] == "My Pack" and len(names) == 4)
    check("标签显示数量", text(page, "#tab-folder").replace(" ", "") == "文件夹4" and text(page, "#tab-file").replace(" ", "") == "散文件0")

    page.locator("tr.row >> nth=0").dblclick()
    wait_rows(page, 130)
    check("双击进入 My Pack：130 个文件夹", vn(page) == 130)
    check("文件夹按大小降序", sorted_by(page, "size", desc=True))
    check("标签更新为 130 / 80", "130" in text(page, "#tab-folder") and "80" in text(page, "#tab-file"))
    check("顶部提示本层散文件", "散文件" in text(page, "#stamp"))
    check("面包屑显示 My Pack", text(page, "#crumb b") == "My Pack")

    page.locator("tr.row >> nth=2").click()
    check("单击选中 1 行", page.evaluate("selected.size") == 1 and sel_rows(page) == [2])
    page.locator("tr.row >> nth=6").click(modifiers=["Shift"])
    check("Shift 连选 5 行", sel_rows(page) == [2, 3, 4, 5, 6])
    page.locator("tr.row >> nth=10").click(modifiers=["Control"])
    check("Ctrl 加选", sel_rows(page) == [2, 3, 4, 5, 6, 10])
    page.locator("tr.row >> nth=4").click()
    check("再次单击取消该行", sel_rows(page) == [2, 3, 5, 6, 10])
    mid = drag(page, 12, 22)
    check("拖拽过程有预览高亮", mid > 0, f"预览 {mid} 行")
    check("拖拽选中 12-22 共 11 行", sel_rows(page) == list(range(12, 23)), str(sel_rows(page))[:70])
    drag(page, 5, 8, ctrl=True)
    check("Ctrl 拖拽追加 5-8", sel_rows(page) == list(range(5, 9)) + list(range(12, 23)), str(sel_rows(page))[:70])
    check("拖拽后无残留高亮", page.evaluate("document.querySelectorAll('tr.pv').length") == 0)
    drag(page, 5, to=(720, 1385), hold=0.6)
    rows = sel_rows(page)
    check("拖到底部边缘自动滚动", page.evaluate("mainEl.scrollTop") > 100 and rows[:1] == [5] and rows[-1] > 30, f"选到第 {rows[-1] if rows else -1} 行")
    page.keyboard.press("Escape")
    page.evaluate("mainEl.scrollTop = 0")
    page.wait_for_timeout(150)

    page.locator("tr.row >> nth=0").locator(".exp").click()
    page.wait_for_function("document.querySelectorAll('tr.peekrow li').length > 0", timeout=10000)
    check("展开预览内部内容", page.locator("tr.peekrow li").count() > 0)
    page.locator("#all").check()
    check("表头全选框", page.evaluate("selected.size") == 130)
    page.locator("#all").uncheck()
    page.keyboard.press("Control+a")
    check("Ctrl+A 全选", page.evaluate("selected.size") == 130)
    page.keyboard.press("Escape")
    check("Esc 取消选择", page.evaluate("selected.size") == 0)
    page.locator("button[data-max='104857600']").click()
    small = page.evaluate("view.filter(x => x.size < 104857600).length")
    check("快选 <100MB", page.evaluate("selected.size") == small and small >= 10, f"{small} 个")
    page.locator("#clearSel").click()
    q = page.evaluate("view[40].name.slice(0, 6)")
    page.locator("#q").fill(q)
    check("搜索过滤", vn(page) > 0 and vn(page) < 130 and page.evaluate("view.every(x => x.name.includes(%s))" % repr(q)), f"'{q}' -> {vn(page)} 行")
    page.locator("#q").fill("")
    page.locator("th[data-sort='count']").click()
    check("点表头按文件数降序", sorted_by(page, "count", desc=True))
    page.locator("th[data-sort='count']").click()
    check("再点一次升序", page.evaluate("view.every((x, i, a) => i === 0 || a[i - 1].count <= x.count)"))
    page.locator("th[data-sort='size']").click()
    check("点「大小」回到从大到小", sorted_by(page, "size", desc=True))

    page.locator("#tab-file").click()
    wait_rows(page, 80)
    check("切换到散文件：80 行", vn(page) == 80)
    check("散文件按大小降序", sorted_by(page, "size", desc=True))
    heads = page.eval_on_selector_all("thead th[data-sort]", "els => els.map(e => e.textContent.replace(/ [▲▼]$/, ''))")
    check("表头变为 文件名/大小/类型/添加时间", heads == ["文件名", "大小", "类型", "添加时间"], str(heads))
    check("类型列显示扩展名", page.locator("tr.row >> nth=0 >> td .k").text_content() in ("mp4", "mkv", "zip", "jpg", "pdf"))
    check("切换后清空选择", page.evaluate("selected.size") == 0)
    check("切换后底部文案正确", text(page, "#sum") == "未选择任何文件", text(page, "#sum"))
    page.locator("tr.row >> nth=3").click()
    page.locator("tr.row >> nth=9").click(modifiers=["Shift"])
    check("散文件 Shift 连选", sel_rows(page) == list(range(3, 10)))
    check("底部显示「已选 7 个文件」", "已选" in text(page, "#sum") and "7" in text(page, "#sum") and "个文件" in text(page, "#sum"), text(page, "#sum"))
    drag(page, 12, 22)
    check("散文件拖拽选中", sel_rows(page) == list(range(12, 23)), str(sel_rows(page))[:70])
    page.keyboard.press("Escape")
    page.locator("th[data-sort='ext']").click()
    check("按类型排序", page.evaluate("view.every((x, i, a) => i === 0 || a[i - 1].ext <= x.ext)"))
    page.locator("th[data-sort='created_time']").click()
    check("按添加时间排序", page.evaluate("view.every((x, i, a) => i === 0 || a[i - 1].created_time <= x.created_time)"))
    page.locator("th[data-sort='size']").click()
    page.locator("tr.row >> nth=5").dblclick()
    page.wait_for_timeout(200)
    check("双击散文件不会进入目录", vn(page) == 80 and page.evaluate("parent") == "P")
    page.keyboard.press("Escape")
    if shots:
        os.makedirs(shots, exist_ok=True)
        page.screenshot(path=os.path.join(shots, "ui_files.png"))

    for i in (1, 2, 3):
        page.locator(f"tr.row >> nth={i}").click(modifiers=["Control"] if i > 1 else [])
    victims = page.evaluate("[...selected]")
    page.locator("#del").click()
    check("确认框文案：3 个文件", "3 个文件" in text(page, "#mtext") and "全部内容" not in text(page, "#mtext"))
    check("确认状态：只有 取消/确认 按钮", page.locator("#mcancel").is_visible() and page.locator("#mok").is_visible() and not page.locator("#mclose").is_visible() and not page.locator("#mprog").is_visible())
    page.locator("#mok").click()
    wait_done(page)
    check("完成提示：已移入回收站 3 项", "已移入回收站 3 项" in text(page, "#mstatus"), text(page, "#mstatus")[:40])
    wait_rows(page, 77)
    check("列表刷新为 77 个，已删的消失", vn(page) == 77 and page.evaluate(f"!view.some(x => {victims!r}.includes(x.id))"))
    check("标签更新为 散文件 77", "77" in text(page, "#tab-file"))
    check("完成后选择清空", page.evaluate("selected.size") == 0)

    page.locator("#tab-folder").click()
    wait_rows(page, 130)
    idx = page.evaluate("view.findIndex(x => x.id === 'F120')")
    for i in (idx, (idx + 1) % 130, (idx + 2) % 130):
        page.locator(f"tr.row >> nth={i}").click(modifiers=["Control"] if i != idx else [])
    page.locator("#del").click()
    check("确认框文案：3 个文件夹（含全部内容）", "3 个文件夹" in text(page, "#mtext") and "全部内容" in text(page, "#mtext"))
    page.locator("#mok").click()
    wait_done(page)
    check("完成提示：已移入 2 项，跳过 1 项", "已移入回收站 2 项，跳过 1 项" in text(page, "#mstatus"), text(page, "#mstatus")[:50])
    check("列出跳过原因", "改名" in text(page, "#mlist"), text(page, "#mlist")[:60])
    wait_rows(page, 128)
    check("被跳过的目录仍在列表", vn(page) == 128 and page.evaluate("view.some(x => x.id === 'F120')"))
    check("完成状态有关闭按钮且可用", page.locator("#mclose").is_visible() and page.locator("#mclose").is_enabled() and not page.locator("#mok").is_visible())
    page.locator("#mclose").click()
    check("关闭确认框", not page.locator("#modal").is_visible())

    page.locator("#tab-file").click()
    wait_rows(page, 77)
    page.locator("tr.row >> nth=10").click()
    page.locator("tr.row >> nth=49").click(modifiers=["Shift"])
    check("Shift 跨屏连选 40 行", page.evaluate("selected.size") == 40)
    page.locator("#del").click()
    page.locator("#mok").click()
    wait_running(page)
    check("执行中：进度条可见、取消隐藏、关闭禁用、删除按钮禁用", page.locator("#mprog").is_visible() and not page.locator("#mcancel").is_visible() and page.locator("#mclose").is_disabled() and page.locator("#del").is_disabled())
    page.wait_for_function("/正在/.test(document.getElementById('mstatus').textContent)", timeout=15000)
    check("执行中显示进度文字", "正在" in text(page, "#mstatus"), text(page, "#mstatus")[:46])
    code = page.evaluate("fetch('/api/trash', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Token': TOKEN}, body: JSON.stringify({ids: [view[0].id], kind: 'file'})}).then(r => r.status)")
    check("执行中再次发起删除被拒绝 409", code == 409, str(code))
    if shots:
        page.screenshot(path=os.path.join(shots, "ui_progress.png"))
    page.reload()
    page.wait_for_function("document.getElementById('mprog') && !document.getElementById('mprog').classList.contains('hidden')", timeout=15000)
    check("刷新页面后自动接上进度", page.locator("#modal").is_visible() and page.evaluate("busy") is True and "正在" in text(page, "#mstatus"))
    wait_done(page)
    check("40 个全部移入", "已移入回收站 40 项" in text(page, "#mstatus"), text(page, "#mstatus")[:40])
    wait_rows(page, 37)
    check("列表刷新为 37 个", vn(page) == 37)
    check("刷新后回到原来的目录和标签", page.evaluate("parent") == "P" and page.evaluate("mode") == "file" and "My Pack" in text(page, "#crumb"))
    page.locator("#crumb a").first.click()
    page.wait_for_function("parent === '' && levelData.folders.length === 4", timeout=15000)
    check("点面包屑返回根目录", page.evaluate("mode") == "file" and "文件夹4" in text(page, "#tab-folder").replace(" ", "") and vn(page) == 0)
    page.reload()
    page.wait_for_function("parent === '' && levelData.folders.length === 4", timeout=15000)
    check("再次刷新仍停留在根目录和散文件标签", page.evaluate("mode") == "file")
    page.locator("#tab-folder").click()
    page.wait_for_function("view.length === 4", timeout=15000)
    check("切回文件夹标签显示 4 个", vn(page) == 4)

    check("无 JS 报错", not errors, "; ".join(errors)[:300])
    return True


def main():
    global shots
    parser = argparse.ArgumentParser(description="网页工具的端到端测试（会执行删除，只能对 tests/fake_server.py 使用）")
    parser.add_argument("--url", help="形如 http://127.0.0.1:8899/?t=...")
    parser.add_argument("--log", help="从服务日志里自动提取地址")
    parser.add_argument("--shots", help="截图输出目录（可选）")
    args = parser.parse_args()
    shots = args.shots
    url = args.url
    if not url and args.log:
        url = (re.findall(r"http://127\.0\.0\.1:\d+/\?t=\S+", open(args.log, encoding="utf-8").read()) or [None])[-1]
    if not url:
        sys.exit("需要 --url 或 --log")
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 1400})
        guard_ok = run(page, url)
        if guard_ok:
            status = page.request.get(url.split("/?")[0] + "/api/nav").status
            check("接口无令牌返回 403", status == 403, str(status))
            status = page.request.get(url.split("/?")[0] + "/").status
            check("页面无令牌返回 403", status == 403, str(status))
        browser.close()
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


shots = None

if __name__ == "__main__":
    main()
