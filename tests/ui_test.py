import argparse
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from playwright.sync_api import sync_playwright

import fake_server

MARKER = "[测试数据] 这是假数据"
N_F = fake_server.COUNTS["pack_folders"]
N_L = fake_server.COUNTS["pack_files"]
results = []
shots = None


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail != "" else ""))


def sel_rows(page):
    return page.evaluate("[...document.querySelectorAll('tr.row.sel')].map(e => e.dataset.id)")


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


def row(page, fid):
    return page.locator(f'tr.row[data-id="{fid}"]')


def has_name(page, name):
    return page.evaluate(f"view.some(x => x.name === {name!r})")


def shot(page, name):
    if shots:
        page.screenshot(path=os.path.join(shots, name))


def run(page, base):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
    page.goto(base)
    page.wait_for_function("document.querySelectorAll('tr.row').length > 0", timeout=20000)
    names = page.eval_on_selector_all("td.name", "els => els.map(e => e.title.split('/').pop())")
    check("安全守卫：连接的是测试用假数据服务", MARKER in names, ", ".join(names))
    if MARKER not in names:
        print("  中止：目标不是假数据服务，拒绝执行删除类测试")
        return False
    check("根目录 4 个文件夹，My Pack 排第一", names[0] == "My Pack" and len(names) == 4)
    check("标签显示数量", text(page, "#tab-folder").replace(" ", "") == "文件夹4" and text(page, "#tab-file").replace(" ", "") == "散文件0")

    page.locator("tr.row >> nth=0").dblclick()
    wait_rows(page, N_F)
    check("双击进入 My Pack", vn(page) == N_F, f"{N_F} 个文件夹")
    check("文件夹按大小降序", sorted_by(page, "size", desc=True))
    check("标签更新", f"{N_F}" in text(page, "#tab-folder") and f"{N_L}" in text(page, "#tab-file"))
    check("顶部显示 AI 未配置", "AI 未配置" in text(page, "#stamp"))

    page.locator("tr.row >> nth=2").click()
    check("单击选中 1 行", page.evaluate("selected.size") == 1)
    page.locator("tr.row >> nth=6").click(modifiers=["Shift"])
    check("Shift 连选 5 行", page.evaluate("[...document.querySelectorAll('tr.row.sel')].map(e => +e.dataset.i)") == [2, 3, 4, 5, 6])
    page.locator("tr.row >> nth=10").click(modifiers=["Control"])
    page.locator("tr.row >> nth=4").click()
    check("Ctrl 加选与再次单击取消", page.evaluate("[...document.querySelectorAll('tr.row.sel')].map(e => +e.dataset.i)") == [2, 3, 5, 6, 10])
    mid = drag(page, 12, 22)
    check("拖拽过程有预览高亮", mid > 0, f"预览 {mid} 行")
    check("拖拽选中 12-22 共 11 行", page.evaluate("[...document.querySelectorAll('tr.row.sel')].map(e => +e.dataset.i)") == list(range(12, 23)))
    drag(page, 5, 8, ctrl=True)
    check("Ctrl 拖拽追加 5-8", page.evaluate("[...document.querySelectorAll('tr.row.sel')].map(e => +e.dataset.i)") == list(range(5, 9)) + list(range(12, 23)))
    drag(page, 5, to=(720, 1385), hold=0.6)
    rows = page.evaluate("[...document.querySelectorAll('tr.row.sel')].map(e => +e.dataset.i)")
    check("拖到底部边缘自动滚动", page.evaluate("mainEl.scrollTop") > 100 and rows[:1] == [5] and rows[-1] > 30, f"选到第 {rows[-1] if rows else -1} 行")
    page.keyboard.press("Escape")
    page.evaluate("mainEl.scrollTop = 0")
    page.wait_for_timeout(150)

    page.locator("tr.row >> nth=0").locator(".exp").click()
    page.wait_for_function("document.querySelectorAll('tr.peekrow li').length > 0", timeout=10000)
    check("展开预览内部内容", page.locator("tr.peekrow li").count() > 0)
    page.locator("#all").check()
    check("表头全选框", page.evaluate("selected.size") == N_F)
    page.locator("#all").uncheck()
    page.keyboard.press("Control+a")
    check("Ctrl+A 全选", page.evaluate("selected.size") == N_F)
    page.keyboard.press("Escape")
    check("Esc 取消选择", page.evaluate("selected.size") == 0)
    page.locator("button[data-max='104857600']").click()
    small = page.evaluate("view.filter(x => x.size < 104857600).length")
    check("快选 <100MB", page.evaluate("selected.size") == small and small >= 10, f"{small} 个")
    page.locator("#clearSel").click()
    q = page.evaluate("view[40].name.slice(0, 6)")
    page.locator("#q").fill(q)
    check("搜索过滤", 0 < vn(page) < N_F and page.evaluate("view.every(x => x.name.includes(%s))" % repr(q)), f"'{q}' -> {vn(page)} 行")
    page.locator("#q").fill("")
    page.locator("th[data-sort='count']").click()
    check("点表头按文件数降序", sorted_by(page, "count", desc=True))
    page.locator("th[data-sort='count']").click()
    check("再点一次升序", sorted_by(page, "count"))
    page.locator("th[data-sort='size']").click()
    check("点「大小」回到从大到小", sorted_by(page, "size", desc=True))

    page.locator("#tab-file").click()
    wait_rows(page, N_L)
    check("切换到散文件", vn(page) == N_L, f"{N_L} 个")
    check("散文件按大小降序", sorted_by(page, "size", desc=True))
    heads = page.eval_on_selector_all("thead th[data-sort]", "els => els.map(e => e.textContent.replace(/ [▲▼]$/, ''))")
    check("表头变为 文件名/大小/类型/添加时间", heads == ["文件名", "大小", "类型", "添加时间"], str(heads))
    check("底部文案正确", text(page, "#sum") == "未选择任何文件")
    page.locator("tr.row >> nth=3").click()
    page.locator("tr.row >> nth=9").click(modifiers=["Shift"])
    check("散文件 Shift 连选", page.evaluate("[...document.querySelectorAll('tr.row.sel')].map(e => +e.dataset.i)") == list(range(3, 10)))
    drag(page, 12, 22)
    check("散文件拖拽选中", page.evaluate("[...document.querySelectorAll('tr.row.sel')].map(e => +e.dataset.i)") == list(range(12, 23)))
    page.keyboard.press("Escape")
    page.locator("th[data-sort='ext']").click()
    check("按类型排序", sorted_by(page, "ext"))
    page.locator("th[data-sort='created_time']").click()
    check("按添加时间排序", sorted_by(page, "created_time"))
    page.locator("th[data-sort='size']").click()
    page.locator("tr.row >> nth=5").dblclick()
    page.wait_for_timeout(200)
    check("双击散文件不会进入目录", vn(page) == N_L and page.evaluate("parent") == "P")
    page.keyboard.press("Escape")

    check("广告标记：网页文件", row(page, "LX6").locator(".badge.ad").count() == 1 and "网页" in row(page, "LX6").locator(".badge.ad").get_attribute("title"))
    check("广告标记：含引流词的压缩包", row(page, "LX7").locator(".badge.ad").count() == 1)
    check("含广告文字：高亮域名并给出建议名", row(page, "LX1").locator("mark").text_content() == "2048.cc" and row(page, "LX1").locator(".badge.fix").count() == 1 and "→ 短片_001.mp4" in row(page, "LX1").text_content())
    check("规则没识别的不乱标", row(page, "LX8").locator(".badge, mark").count() == 0)
    check("选中广告项按钮显示数量", "2" in text(page, "#selAd"))
    page.locator("#selAd").click()
    check("选中广告项只选中被标记的", sorted(sel_rows(page)) == ["LX6", "LX7"])
    page.keyboard.press("Escape")

    page.locator("#renameBtn").click()
    check("打开清理文件名面板", page.locator("#rmodal").is_visible() and page.locator("#rlist .rrow").count() == 4, text(page, "#rcount"))
    bad = page.eval_on_selector_all("#rlist .rrow.bad .rnote", "els => els.map(e => e.textContent)")
    check("重名的行被标出且默认不勾选", sorted(bad) == sorted(["重名：列表里有多项改成同一个名字", "重名：列表里有多项改成同一个名字", "重名：同一目录下已有同名的项目"]) and page.locator("#rlist input[type=checkbox]:disabled").count() == 3, str(bad))
    check("可改名 1 项", "确认改名（1）" == text(page, "#rgo"), text(page, "#rgo"))
    field = page.locator('#rlist [data-rn="0"]')
    field.fill("短片_001.mkv")
    bad_row = page.locator('#rlist .rrow[data-rr="0"]')
    check("改了扩展名会被拦下", "扩展名变了" in bad_row.locator(".rnote").text_content() and "bad" in (bad_row.get_attribute("class") or "") and page.locator("#rlist .rrow.bad").count() == 4, text(page, "#rcount"))
    check("没有可改的项时按钮禁用", page.locator("#rgo").is_disabled())
    field = page.locator('#rlist [data-rn="0"]')
    field.fill("短片_001.mp4")
    check("改回来后恢复有效", page.locator("#rlist .rrow.bad").count() == 3 and not page.locator("#rgo").is_disabled(), text(page, "#rcount"))
    page.locator("#rall").uncheck()
    check("全不选后按钮禁用", page.locator("#rgo").is_disabled())
    page.locator("#rall").check()
    shot(page, "ui_rename.png")
    page.locator("#rgo").click()
    wait_running(page)
    check("改名在后台执行并显示进度", text(page, "#mtitle") == "正在改名" and page.locator("#del").is_disabled())
    wait_done(page)
    check("完成提示：已改名 1 项", "已改名 1 项" in text(page, "#mstatus"), text(page, "#mstatus")[:40])
    page.wait_for_function("view.some(x => x.name === '短片_001.mp4')", timeout=15000)
    wait_rows(page, N_L)
    check("列表显示新名字，重名的保持原名", has_name(page, "短片_001.mp4") and not has_name(page, "2048.cc-短片_001.mp4") and has_name(page, "2048.cc-同名.mp4"))
    page.locator("#mclose").click()

    page.locator("#tab-folder").click()
    wait_rows(page, N_F)
    check("广告标记：含多个引流词的文件夹", row(page, "ADX").locator(".badge.ad").count() == 1)
    check("内含广告数量徽标", page.locator("tr.row .badge.warn").count() == 6 and "内含广告 2" in row(page, "F001").text_content(), f"{page.locator('tr.row .badge.warn').count()} 个")
    check("文件夹的改名建议", row(page, "RN1").locator(".badge.fix").count() == 1 and "→ 合集 003" in row(page, "RN1").text_content())
    page.locator("#selAd").click()
    check("文件夹模式下只选中广告文件夹", sel_rows(page) == ["ADX"])
    page.keyboard.press("Escape")
    row(page, "SET").locator(".exp").click()
    page.wait_for_selector("tr.peekrow [data-peek-full]")
    page.locator("tr.peekrow [data-peek-full]").click()
    page.wait_for_function("document.querySelectorAll('tr.peekrow .plist .prow').length > 0", timeout=10000)
    check("展开显示文件夹内全部文件名", page.locator("tr.peekrow .plist .prow").count() == fake_server.COUNTS["set_images"] and "IMG_0001.jpg" in text(page, "tr.peekrow .plist"), f"{page.locator('tr.peekrow .plist .prow').count()} 行")
    check("文件列表里的域名高亮", page.locator("tr.peekrow .plist mark").count() == fake_server.COUNTS["set_images"])
    check("文件列表统计行", f"{fake_server.COUNTS['set_images']} 个文件" in text(page, "tr.peekrow .pstats") and "疑似广告" not in text(page, "tr.peekrow .pstats"))
    shot(page, "ui_peek.png")
    row(page, "SET").locator(".exp").click()
    page.wait_for_function("document.querySelectorAll('tr.peekrow').length === 0")

    page.locator("#renameBtn").click()
    check("文件夹清理面板：4 项可处理，其中 2 项互相重名", page.locator("#rlist .rrow").count() == 4 and page.locator("#rlist .rrow.bad").count() == 2, text(page, "#rcount"))
    rn1 = page.evaluate("renameRows.findIndex(r => r.x.id === 'RN1')")
    page.locator(f'#rlist [data-rn="{rn1}"]').fill("合集 003 改")
    page.locator(f'#rlist [data-rn="{rn1}"]').press("Tab")
    check("可以手动修改建议名", "合集 003 改" == page.locator(f'#rlist [data-rn="{rn1}"]').input_value() and page.locator("#rlist .rrow.bad").count() == 2)
    page.locator("#rgo").click()
    wait_running(page)
    wait_done(page)
    page.wait_for_function("view.some(x => x.name === '合集 003 改')", timeout=15000)
    check("完成提示：已改名 2 项", "已改名 2 项" in text(page, "#mstatus"), text(page, "#mstatus")[:40])
    wait_rows(page, N_F)
    check("文件夹改名生效，重名的未动", has_name(page, "合集 003 改") and has_name(page, "合集 007") and has_name(page, "2048.cc-合集 010") and has_name(page, "kcf9.com-合集 010"))
    page.locator("#mclose").click()

    page.locator("#aiCfg").click()
    page.wait_for_selector("#amodal.show")
    check("AI 设置面板有预设", page.locator("#apreset option").count() >= 5)
    page.locator("#apreset").select_option("custom")
    page.locator("#abase").fill("http://127.0.0.1:8898/v1")
    page.locator("#amodel").fill("fake-model")
    page.locator("#akey").fill("wrong-key")
    page.locator("#atest").click()
    page.wait_for_function("/失败|正常/.test(document.getElementById('astatus').textContent)", timeout=15000)
    check("密钥错误时测试连接给出提示", "401" in text(page, "#astatus"), text(page, "#astatus")[:50])
    page.locator("#akey").fill("sk-fake-key")
    page.locator("#atest").click()
    page.wait_for_function("/连接正常|失败/.test(document.getElementById('astatus').textContent)", timeout=15000)
    check("测试连接成功", "连接正常" in text(page, "#astatus"), text(page, "#astatus")[:50])
    check("密钥不回显，只显示掩码", page.locator("#akey").input_value() == "" and "sk-****-key" in (page.locator("#akey").get_attribute("placeholder") or ""))
    page.locator("#aclose").click()
    check("顶部显示 AI 已配置", "AI fake-model" in text(page, "#stamp"))
    page.locator("#aiScan").click()
    page.wait_for_selector("#smodal.show")
    check("AI 分析面板显示待分析数量", f"{N_F + N_L}" in text(page, "#slevel"), text(page, "#slevel"))
    page.locator("#sgo").click()
    wait_done(page)
    check("完成提示：AI 已分析全部项目", f"AI 已分析 {N_F + N_L} 项" in text(page, "#mstatus"), text(page, "#mstatus")[:40])
    page.locator("#mclose").click()
    page.locator("#tab-file").click()
    wait_rows(page, N_L)
    check("AI 给出的改名建议", row(page, "LX8").locator(".badge.ai").count() == 1 and "→ 短片_050.mp4" in row(page, "LX8").text_content())
    check("AI 标记的广告文件", row(page, "LX9").locator(".badge.ad").count() == 1 and "AI：推广文件" in (row(page, "LX9").locator(".badge.ad").get_attribute("title") or ""))
    page.locator("#aiScan").click()
    page.wait_for_selector("#smodal.show")
    check("已全部分析时提示", "已全部分析" in text(page, "#slevel"))
    page.locator("#sgo").click()
    page.wait_for_function("/已经全部分析过了/.test(document.getElementById('stext').textContent)", timeout=10000)
    check("不重复发起分析，并在面板内提示", page.locator("#smodal").is_visible() and not page.locator("#modal").is_visible())
    page.locator("#scancel").click()
    check("AI 分析不会自动删除", vn(page) == N_L)

    check("选中广告项按钮可用", page.locator("#selAd").is_enabled(), text(page, "#selAd"))
    page.locator("#selAd").click()
    check("选中广告项包含 AI 标记的", sorted(sel_rows(page)) == ["LX6", "LX7", "LX9"], str(sel_rows(page)))
    page.locator("#del").click()
    check("确认框列出 3 个文件", "3 个文件" in text(page, "#mtext") and page.locator("#mlist li").count() == 3)
    page.locator("#mok").click()
    wait_done(page)
    check("完成提示：已移入回收站 3 项", "已移入回收站 3 项" in text(page, "#mstatus"), text(page, "#mstatus")[:40])
    wait_rows(page, N_L - 3)
    check("广告文件从列表消失", vn(page) == N_L - 3 and not has_name(page, "官网页面.mhtml") and has_name(page, "短片_001.mp4"))

    for i in (1, 2, 3):
        page.locator(f"tr.row >> nth={i}").click(modifiers=["Control"] if i > 1 else [])
    victims = page.evaluate("[...selected]")
    page.keyboard.press("Escape")
    page.locator(f'tr.row[data-id="{victims[0]}"]').click()
    page.locator("#del").click()
    check("确认状态只有 取消/确认 按钮", page.locator("#mcancel").is_visible() and page.locator("#mok").is_visible() and not page.locator("#mclose").is_visible() and not page.locator("#mprog").is_visible())
    page.locator("#mok").click()
    wait_done(page)
    wait_rows(page, N_L - 4)
    check("单个文件删除", "已移入回收站 1 项" in text(page, "#mstatus") and not page.evaluate(f"view.some(x => x.id === {victims[0]!r})"))

    page.locator("#tab-folder").click()
    wait_rows(page, N_F)
    idx = page.evaluate("view.findIndex(x => x.id === 'F120')")
    page.locator(f"tr.row >> nth={idx}").click()
    page.locator("#del").click()
    check("确认框文案：文件夹含全部内容", "1 个文件夹" in text(page, "#mtext") and "全部内容" in text(page, "#mtext"))
    page.locator("#mok").click()
    wait_done(page)
    check("被改名的目录跳过并说明原因", "已移入回收站 0 项，跳过 1 项" in text(page, "#mstatus") and "改名" in text(page, "#mlist"), text(page, "#mstatus")[:50])
    wait_rows(page, N_F)
    check("被跳过的目录仍在列表", page.evaluate("view.some(x => x.id === 'F120')"))
    page.locator("#mclose").click()

    page.locator("#tab-file").click()
    wait_rows(page, N_L - 4)
    page.locator("tr.row >> nth=10").click()
    page.locator("tr.row >> nth=49").click(modifiers=["Shift"])
    check("Shift 跨屏连选 40 行", page.evaluate("selected.size") == 40)
    page.locator("#del").click()
    page.locator("#mok").click()
    wait_running(page)
    check("执行中：进度条可见、取消隐藏、关闭和删除禁用", page.locator("#mprog").is_visible() and not page.locator("#mcancel").is_visible() and page.locator("#mclose").is_disabled() and page.locator("#del").is_disabled())
    page.wait_for_function("/正在/.test(document.getElementById('mstatus').textContent)", timeout=15000)
    check("执行中显示进度文字", "正在" in text(page, "#mstatus"), text(page, "#mstatus")[:46])
    code = page.evaluate("fetch('/api/trash', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Token': TOKEN}, body: JSON.stringify({ids: [view[0].id], kind: 'file'})}).then(r => r.status)")
    check("执行中再次发起删除被拒绝 409", code == 409, str(code))
    shot(page, "ui_progress.png")
    page.reload()
    page.wait_for_function("document.getElementById('mprog') && !document.getElementById('mprog').classList.contains('hidden')", timeout=15000)
    check("刷新页面后自动接上进度", page.locator("#modal").is_visible() and page.evaluate("busy") is True)
    wait_done(page)
    check("40 个全部移入", "已移入回收站 40 项" in text(page, "#mstatus"), text(page, "#mstatus")[:40])
    wait_rows(page, N_L - 44)
    check("刷新后回到原来的目录和标签", page.evaluate("parent") == "P" and page.evaluate("mode") == "file" and vn(page) == N_L - 44)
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
    parser = argparse.ArgumentParser(description="网页工具的端到端测试（会执行删除和改名，只能对 tests/fake_server.py 使用）")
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
            base = url.split("/?")[0]
            check("接口无令牌返回 403", page.request.get(base + "/api/nav").status == 403)
            check("页面无令牌返回 403", page.request.get(base + "/").status == 403)
        browser.close()
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
