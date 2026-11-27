import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pikpak_ads as ads

MB = 1024 * 1024
GB = 1024 * MB


def name_of(result):
    return result


class DomainTests(unittest.TestCase):
    def test_domains_detected(self):
        for text in ("2048.cc-标题", "kcf9.com-12-26新流出", "www.881.la@重磅推出", "thbt3.com 最新流出", "svipvb.org@某某合集", "qwerty.xyz", "点击进入有惊喜auu32.com", "标题-2048.cc", "标题_2048.cc"):
            with self.subTest(text=text):
                self.assertTrue(ads.domain_ranges(text), text)
        self.assertEqual(ads.domain_ranges("foo-bar.com-标题"), [(0, 11)])
        self.assertEqual(ads.domain_ranges("标题-2048.cc"), [(3, 10)])

    def test_not_domains(self):
        for text in ("Some.TV.Show.S01E01.1080p", "Lost.in.Space.1998", "archive.part1.rar", "Movie.Name.2023", "index.html", "The.Net.1995", "Fight.Club.1999", "James.Bond.007"):
            with self.subTest(text=text):
                self.assertEqual(ads.domain_ranges(text), [], text)


class AnalyzeTests(unittest.TestCase):
    def check(self, name, size=0, folder=False, spread=1, ad=None, clean=None, dirty=None, mark=None):
        r = ads.analyze(name, size, folder, spread)
        detail = f"{name} -> ad={r['ad']} clean={r['clean']!r} dirty={r['dirty']} reasons={r['reasons']}"
        if ad is not None:
            self.assertEqual(r["ad"], ad, detail)
        if clean is not None:
            self.assertEqual(r["clean"], clean, detail)
        if dirty is not None:
            self.assertEqual(r["dirty"], dirty, detail)
        if mark is not None:
            self.assertIn(mark, r["marks"], detail)
        return r

    def test_real_content_with_site_prefix_only_needs_rename(self):
        self.check("2048.cc-标题一.mp4", 3 * GB, ad=False, clean="标题一.mp4", dirty=True, mark=[0, 7])
        self.check("kcf9.com-12-26新流出.mp4", 3 * GB, ad=False, clean="12-26新流出.mp4")
        self.check("thbt3.com 最新流出精品.mp4", 3 * GB, ad=False, clean="最新流出精品.mp4")
        self.check("www.881.la@某种描述 片名 340v", folder=True, ad=False, clean="某种描述 片名 340v")
        self.check("svipvb.org@某某合集", folder=True, ad=False, clean="某某合集")
        self.check("【扫码获取地址】电影A.mp4", 3 * GB, ad=False, clean="电影A.mp4")
        self.check("电影A【扫码获取地址】.mp4", 3 * GB, ad=False, clean="电影A.mp4")
        self.check("2048社区-某视频合集", folder=True, ad=False, dirty=False, clean="")
        self.check("标题-2048.cc.mp4", 3 * GB, ad=False, clean="标题.mp4", dirty=True)

    def test_ad_files(self):
        self.check("点击进入有惊喜auu32.com.gif", 1 * MB, spread=529, ad=True)
        self.check("同城一YQ交友.gif", 228 * 1024, spread=533, ad=True)
        self.check("2048社区扫码获取地址.png", 50 * 1024, ad=True)
        self.check("_1024社区发布器 10.1版.zip", 1 * MB, ad=True)
        self.check("2048地址发布器手机版.apk", 10 * MB, ad=True)
        self.check("台灣UU線上美女聊天 tuu32.com.mp4", int(2.6 * MB), spread=371, ad=True)
        self.check("激情隨時看 tuu29.com.mp4", 8 * MB, spread=202, ad=True)
        self.check("社 区 最 新 情 报.mp4", 14 * MB, spread=286, ad=True, mark=[0, 3])
        self.check("台 妹 子 線 上 現 場 直 播 各 式 花 式 表 演.mp4", 21 * MB, spread=171, ad=True)
        self.check("4096论坛新地址发布器--2025.09.11 请一定保存到电脑", folder=True, ad=True)
        self.check("index.html", 10 * 1024, ad=True)
        self.check("readme.txt", 10 * 1024, spread=99, ad=False)
        self.check("cover.jpg", 200 * 1024, spread=99, ad=False)
        self.check("movie.nfo", 5 * 1024, ad=False)
        self.check("2048.cc-IMG_1234.jpg", 400 * 1024, spread=20, ad=True)
        self.check("2048.cc-clip-01.mp4", 3 * MB, spread=20, ad=True)

    def test_rejects_lookalikes(self):
        self.check("Some.TV.Show.S01E01.1080p.mkv", 2 * GB, ad=False, dirty=False, clean="")
        self.check("archive.part1.rar", 900 * MB, ad=False, dirty=False)
        self.check("2048.cc-photos.zip", 500 * MB, ad=False, clean="photos.zip")
        self.check("Lost.in.Space.1998.mkv", 2 * GB, ad=False, dirty=False)
        self.check("Movie.2048.cc-Title.mp4", 2 * GB, ad=False, dirty=False)
        self.check("社 区 最 新 情 报.mp4", 14 * MB, spread=1, ad=False)
        self.check("2048.cc-IMG_1234.jpg", 400 * 1024, ad=False, clean="IMG_1234.jpg")
        self.check("2048.cc-clip-01.mp4", 3 * MB, ad=False, clean="clip-01.mp4")
        self.check("2048.cc-短视频合集第2期.mp4", 6 * MB, ad=False, clean="短视频合集第2期.mp4")
        self.check("2048.cc-某内容下载 (3).jpg", 400 * 1024, ad=False, clean="某内容下载 (3).jpg")
        self.check("kcf9.com-聊天记录 (12).jpg", 400 * 1024, ad=False, clean="聊天记录 (12).jpg")
        self.check("2048.cc-某某官网出品第1集.mp4.jpg", 400 * 1024, ad=False, clean="某某官网出品第1集.mp4.jpg")
        self.check("JDMY-01 某某官网作品.mp4.jpg", 400 * 1024, ad=False, dirty=False)
        self.check("微信图片_20230512225038.jpg", 400 * 1024, ad=False, dirty=False)
        self.check("点击进入有惊喜auu32.com.gif", 1 * MB, ad=False, dirty=True)

    def test_clean_edge_cases(self):
        self.check("tuu29.com.mp4", 3 * GB, ad=False, clean="", dirty=True)
        r = ads.analyze("tuu29.com.mp4", 3 * GB)
        self.assertEqual(r["note"], "去掉后名称为空")
        self.check("某视频官网专用版.mp4", 3 * GB, ad=False, clean="", dirty=False)
        self.check("某视频官网出品第2期【扫码获取地址】.mp4", 3 * GB, ad=False, clean="某视频官网出品第2期.mp4", dirty=True)
        r = ads.analyze("2048.cc-标题一.mp4", 3 * GB)
        self.assertEqual(r["reasons"], ["域名 2048.cc"])
        r = ads.analyze("社 区 最 新 情 报.mp4", 14 * MB, spread=286)
        self.assertEqual(r["reasons"][0], "含推广词，且曾在很多不同的下载包里出现")

    def test_split_and_cache(self):
        self.assertEqual(ads.split_name("a.b.mp4"), ("a.b", ".mp4"))
        self.assertEqual(ads.split_name("文件夹名", True), ("文件夹名", ""))
        self.assertEqual(ads.split_name(".hidden"), (".hidden", ""))
        first = ads.analyze_cached("2048.cc-x.mp4", 1)
        self.assertIs(first, ads.analyze_cached("2048.cc-x.mp4", 2))


if __name__ == "__main__":
    unittest.main(verbosity=2)
