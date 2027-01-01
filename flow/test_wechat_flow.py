# -*- coding: utf-8 -*-
"""离线单测：只看关键词命中，不解析列表。样本来自群里真实抓到过的回复原文。"""
import unittest

import wechat_flow as wf

FOUND_TWO = (
    "@云容 共为您找到:2本书 ---------- "
    "1.《穿越女敌蜜炫技狂说诗，可这是唐朝，她说的李白的词啊》一朝穿越，我到了唐朝。长安贵女圈爱附庸风雅。我.txt_20.81 KB "
    "2.《穿越女敌蜜炫技狂说诗，可这是唐朝，她说的李白的词啊》一朝穿越，我到了钟爱诗歌的唐朝。我一个原本就爱.txt_20.81 KB "
    "---------- 页数：1/0 发送：[序号]获得文件 切换页数：上一页/下一页"
)

DOWNLOAD = (
    "@云容 不想和亲，我说孩子是国师的.txt 链接：https://read.wahaka.shop/download?key=HoMeYZXAyCE2INEJc8rskFhmK9hW2tlj "
    "链接复制到浏览器就能下载 txt 文档，有效期只有两分钟，过期失效记得再来找我哦"
)

NOT_FOUND = "@云容 暂无匹配资源，请联系群内客服，直接私聊发送：售后 两个字，即可进入售后群，享受人工找书服务。"


class ListStageTest(unittest.TestCase):
    def test_real_found_reply(self):
        self.assertEqual(wf.classify_list_reply(FOUND_TWO), "found")

    def test_found_is_just_the_keyword(self):
        self.assertEqual(wf.classify_list_reply("共为您找到"), "found")
        self.assertEqual(wf.classify_list_reply("@云容 共为您找到:1本书 ---------- 1.随便什么格式都不重要"), "found")

    def test_real_not_found_reply(self):
        self.assertEqual(wf.classify_list_reply(NOT_FOUND), "not_found")

    def test_not_found_wording(self):
        self.assertEqual(wf.classify_list_reply("@云容 未找到相关书籍"), "not_found")

    def test_other_reply_is_unknown(self):
        self.assertEqual(wf.classify_list_reply("收到，稍等"), "unknown")
        self.assertEqual(wf.classify_list_reply(""), "unknown")

    def test_no_list_parser_left(self):
        self.assertFalse(hasattr(wf, "parse_book_list"))
        self.assertFalse(hasattr(wf, "classify_reply"))


class LinkStageTest(unittest.TestCase):
    def test_real_download_reply(self):
        kind, data = wf.classify_link_reply(DOWNLOAD)
        self.assertEqual(kind, "download_link")
        self.assertEqual(
            data["url"],
            "https://read.wahaka.shop/download?key=HoMeYZXAyCE2INEJc8rskFhmK9hW2tlj",
        )
        self.assertEqual(set(data), {"url"})

    def test_not_found_after_pick(self):
        self.assertEqual(wf.classify_link_reply(NOT_FOUND), ("not_found", {}))

    def test_other_reply_is_unknown(self):
        self.assertEqual(wf.classify_link_reply("共为您找到:2本书"), ("unknown", {}))
        self.assertEqual(wf.classify_link_reply("稍等"), ("unknown", {}))

    def test_url_trims_trailing_punctuation(self):
        self.assertEqual(
            wf.extract_url("链接：https://example.invalid/a?key=1。"),
            "https://example.invalid/a?key=1",
        )
        self.assertIsNone(wf.extract_url(FOUND_TWO))


if __name__ == "__main__":
    unittest.main()
