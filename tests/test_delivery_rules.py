"""交付规则回归：价格花字只认完整金额、AI 纠错要落到字幕、删句切点覆盖尾音。"""

import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np

from editroom import delivery, stickerlib
from editroom.model import CaptionBlock, Clip, Project


class PriceRuleTests(unittest.TestCase):
    """价格花字：不拆小数、不靠子串补价、不跨句。确认不了完整金额就不显示。"""

    def test_full_amount_is_accepted(self):
        self.assertEqual(delivery._valid_price("146.8元", "人均146.8元随便吃"), "146.8元")

    def test_decimal_fragment_is_rejected(self):
        self.assertIsNone(delivery._valid_price("46.8元", "人均146.8元随便吃"))
        self.assertIsNone(delivery._valid_price("146.8", "人均146.8元随便吃"))
        self.assertIsNone(delivery._valid_price("8元", "人均146.8元随便吃"))

    def test_partial_colloquial_amount_is_rejected(self):
        self.assertIsNone(delivery._valid_price("9块9", "现价9块9一份"))
        self.assertIsNone(delivery._valid_price("八元", "人均一百四十六点八元随便吃"))

    def test_two_amounts_in_one_sentence_are_rejected(self):
        self.assertIsNone(delivery._valid_price("30元", "原价30元现价19元"))

    def test_chinese_amount_is_accepted(self):
        self.assertEqual(delivery._valid_price("一百块", "人均一百块吃到饱"), "一百块")

    def test_flower_must_come_from_the_same_sentence(self):
        cues = [
            CaptionBlock(0.0, 2.0, "我们还有自助水果"),
            CaptionBlock(2.0, 4.0, "只要146.8元"),
        ]
        # 模型把价格挂到了前一句的时间点：不能顺延，也不能改写金额
        picked = delivery._pack_words(cues, None, [], plan=None)
        for phrase, start, _stop, kind in picked:
            if kind == "price":
                cue = next(item for item in cues if item.start <= start < item.end)
                self.assertEqual(delivery._valid_price(phrase, cue.text), phrase)


class StickerRuleTests(unittest.TestCase):
    def test_sticker_targets_exist_in_library(self):
        table = stickerlib.name_map()
        for mapping in (stickerlib.ALIAS_NAMES, stickerlib._ROLE_ICONS):
            for word, targets in mapping.items():
                with self.subTest(word=word):
                    self.assertTrue(targets)
                    for name in targets:
                        self.assertIn(name, table)
                        self.assertTrue(table[name].is_file(), name)

    def test_cross_industry_stickers(self):
        names = set(stickerlib.names())
        cases = {
            '现烤五花肉': '夹子翻动烤肉', '火锅锅底': '热汤蒸汽',
            '手工意大利面': '软陶卷意面叉', '健身器械': '波普闪电团',
            '咖啡拿铁': '咖啡萃取滴流', '手作蛋糕烘焙': '软陶裱花袋',
            '亲子游乐场': '灿烂大笑爆花', '宝贝王乐园抓娃娃': '灿烂大笑爆花',
            '39.9元100个游戏币': '薄荷翡翠代币', '赛车投篮机': '闪电爆闪',
            '民宿大床房': '软陶星芒', '美甲做工精致': '软陶放大镜',
            '护肤补水': '波普水滴群', '宠物寄养很贴心': '软陶爱心',
            '洗车清洁': '软陶放大镜', '摄影棚灯光': '软陶星芒',
            '口腔检查': '软陶放大镜', '代理记账报税': '软陶放大镜',
            '报价收费透明': '薄荷方孔钱袋',
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertIn(expected, stickerlib.semantic_candidates(text, names))
        for text in ('宠物寄养', '洗车', '摄影写真'):
            with self.subTest(text=text):
                self.assertEqual(stickerlib.semantic_candidates(text, names), [])

    def test_market_positioning_is_not_map_location(self):
        names = {'定位', '一笔到达定位', '软陶放大镜'}
        self.assertNotIn('定位', stickerlib.semantic_candidates('高档型定位', names))
        self.assertIn('定位', stickerlib.semantic_candidates('门店位置定位导航', names))

    def test_free_cancel_does_not_show_english_badge(self):
        icon = delivery._pick_sticker('预订支持免费取消', {'sticker_name':'免费'}, set())
        self.assertIsNotNone(icon)
        self.assertNotEqual(icon.stem, '免费')

    def test_negative_queue_phrase_does_not_pick_queue_sticker(self):
        with patch.object(delivery, '_sticker_table', return_value={'排队长龙爆发': Path(__file__)}):
            self.assertIsNone(delivery._pick_sticker('不用长时间排队', {}, set()))

    def test_new_industry_terms_enter_sticker_plan(self):
        for text in ('抓娃娃赛车', '100个游戏币', '代理记账报税', '报价收费透明', '自助穿戴甲'):
            with self.subTest(text=text):
                self.assertRegex(text, delivery._STICKER_STRONG_CUE)

    def test_ai_skip_and_negative_speech_block_icons(self):
        project = Project(captions=[CaptionBlock(0, 2, '健身训练'), CaptionBlock(2, 4, '没有团课')])
        layout = {0: {'no_sticker': 'explicit_skip'}, 2: {'sticker_name': '波普闪电团'}}
        with patch.object(delivery, '_sticker_table', return_value={'波普闪电团': Path(__file__)}):
            self.assertEqual(delivery._pack_stickers(project, [], [], 30, layout, {}, [], 10), 0)

    def test_auto_matches_speech_and_respects_shot_and_motion_bounds(self):
        project = Project(captions=[CaptionBlock(0, 2, '全场器械')])
        boxes = []
        clip = Clip()
        with patch.object(delivery, '_sticker_table', return_value={'波普闪电团': Path(__file__)}), \
                patch.object(delivery, '_png_size', return_value=(100, 100)), \
                patch.object(delivery.packaging, 'add_sticker', return_value=clip) as add:
            count = delivery._pack_stickers(project, [], [], 30, {0: {'sticker_auto': True}}, {}, boxes, 10, cuts=[1.2])
        self.assertEqual(count, 1)
        start, span, x, y, scale, _ = boxes[0]
        self.assertAlmostEqual(start + span, 1.2)
        clip.transform.scale = scale
        clip.transform.x, clip.transform.y = add.call_args.kwargs['x'], add.call_args.kwargs['y']
        for t in (0, .1, .4, span - .1, span):
            frame = clip.transform.at(t)
            self.assertAlmostEqual(frame.x, x)
            self.assertAlmostEqual(frame.y + .5, y)
            self.assertLessEqual(frame.scale, scale + 1e-6)
        self.assertLess(clip.transform.at(0).scale, clip.transform.at(.4).scale)

    def test_animated_sticker_slices_cover_each_frame_once(self):
        import re
        for frames in (21, 22, 32, 37, 42, 49):
            graph = delivery.render._Graph(Project(), 720, 1282, 30)
            clip = Clip(duration=frames/30)
            clip.transform.zoom_move = delivery.ZoomMove(from_scale=.1)
            graph.animated_picture('source', clip, clip.duration)
            ranges = re.findall(r'trim=start_frame=(\d+):end_frame=(\d+)', ';'.join(graph.filters))
            actual = [i for a, b in ranges for i in range(int(a), int(b))]
            self.assertEqual(actual, list(range(frames)))

    def test_retry_after_cut_and_allow_last_sentence(self):
        project = Project(captions=[CaptionBlock(8, 10, '采光好')])
        with patch.object(delivery.packaging, 'add_sticker', return_value=Clip()) as add:
            count = delivery._pack_stickers(project, [], [], 30, {}, {}, [], 10, cuts=[8.5])
        self.assertEqual(count, 1)
        _, path, at, span = add.call_args.args
        self.assertEqual(path, stickerlib.name_map()['黄油小太阳'])
        self.assertGreater(at, 8.5)
        self.assertGreaterEqual(span, .7)
        self.assertLessEqual(at + span, 10)

    def test_independent_selling_points_get_distinct_stickers(self):
        cues = [CaptionBlock(i * 2, i * 2 + 1.5, text) for i, text in enumerate(('记账', '按时申报', '欢迎私信'))]
        with patch.object(delivery.packaging, 'add_sticker', side_effect=lambda *a, **kw: Clip()) as add:
            count = delivery._pack_stickers(Project(captions=cues), [], [], 30, {}, {}, [], 8)
        self.assertEqual(count, 3)
        self.assertEqual(len({call.args[1] for call in add.call_args_list}), count)

    def test_no_safe_area_means_no_sticker(self):
        occupied = [(0, 2, 0, .4, 1, .8)]
        spot = delivery._sticker_spot(.16, .56, 0, 1, occupied, [], (0, 1, 0, .3, .4, .1), {})
        self.assertIsNone(spot)


class CaptionFixTests(unittest.TestCase):
    def test_short_greeting_keeps_store_intact(self):
        parts = ['大家好','我是','潮','牛','道','建水店','的老板']
        words = [dict(word=w, start=i*.3, end=(i+1)*.3) for i,w in enumerate(parts)]
        cues = delivery.speech_cues([dict(start=0,end=2.1,text=''.join(parts))], words)
        self.assertEqual([c.text for c in cues], ['大家好我是','潮牛道建水店的老板'])
        for text in ('来店里尝尝', '有空来店里坐坐', '贴一圈玉米粑粑'):
            self.assertFalse(delivery.suspect_cues([CaptionBlock(0,2,text)]))
        self.assertTrue(delivery.suspect_cues([CaptionBlock(0,2,'欢迎来店店里')]))

    def test_store_match_requires_second_listen_and_same_suffix(self):
        name = '坤鼎煌崇墅度假酒店'
        self.assertEqual(delivery._store_correction(name, '藤葱这家昆鼎黄虫树度假酒店', '腾冲这家坤鼎煌崇书度假酒店'), ('昆鼎黄虫树度假酒店', name))
        self.assertIsNone(delivery._store_correction(name, '大家来这家看看', '腾冲这家坤鼎煌崇书度假酒店'))
        self.assertIsNone(delivery._store_correction(name, '这家昆鼎黄虫树度假酒店', '这家风景很好的度假酒店'))

    def test_keep_terms_intact(self):
        for text, term in [('39.9元拿下100个游戏币', '游戏币'), ('姐妹们好我是二丫自助穿戴甲的老板', '穿戴甲'),
                           ('不伤本甲摘戴自由还能反复使用', '反复使用'), ('腾冲这家坤鼎煌崇墅度假酒店', '度假酒店')]:
            with self.subTest(text=text):
                words = [dict(start=i*.18, end=(i+1)*.18, word=c) for i,c in enumerate(text)]
                cues = delivery.speech_cues([dict(start=0, end=words[-1]['end'], text=text)], words)
                self.assertEqual(''.join(c.text for c in cues), text)
                self.assertTrue(any(term in c.text for c in cues))
                self.assertTrue(all(len(c.text) >= 3 for c in cues))

    def test_real_repeats_still_flagged(self):
        self.assertFalse(delivery.suspect_cues([CaptionBlock(0, 2, '100个游戏币抓娃娃')]))
        self.assertTrue(delivery.suspect_cues([CaptionBlock(0, 2, '财会会计')]))

    def test_corrected_sentence_overrides_word_text(self):
        """逐词结果只提供时间，字幕文字用纠错后的整句（否则 AI 改了也白改）。"""
        words = [
            {"start": 0.0, "end": 0.3, "word": "三"},
            {"start": 0.3, "end": 0.55, "word": "恩"},
            {"start": 0.55, "end": 0.9, "word": "餐"},
            {"start": 0.9, "end": 1.3, "word": "只"},
            {"start": 1.3, "end": 1.7, "word": "要"},
            {"start": 1.7, "end": 2.6, "word": "三十九"},
        ]
        sentences = [{"start": 0.0, "end": 2.6, "text": "三人餐只要三十九"}]
        cues = delivery.speech_cues(sentences, words)
        joined = "".join(cue.text for cue in cues)
        self.assertIn("三人餐", joined)
        self.assertIn("三十九", joined)
        self.assertAlmostEqual(cues[0].start, 0.0, places=2)
        self.assertAlmostEqual(cues[-1].end, 2.6, places=2)

    def test_uncorrected_sentence_keeps_word_split(self):
        words = [dict(start=i * 0.15, end=(i + 1) * 0.15, word=char)
                 for i, char in enumerate("四个人吃这一桌团购132元")]
        cues = delivery.speech_cues(
            [{"start": 0, "end": words[-1]["end"], "text": "四个人吃这一桌团购132元"}], words
        )
        self.assertEqual("".join(cue.text for cue in cues), "四个人吃这一桌团购132元")


class SpeechCutTests(unittest.TestCase):
    """整句删除：切点要盖住最后一个字的收音尾巴，并落在帧网格上（音画同切）。"""

    def setUp(self):
        self.rate = 16000
        seconds = 4.0
        pcm = np.zeros(int(self.rate * seconds), dtype=np.int16)
        tone = np.sin(np.linspace(0, 2 * np.pi * 220 * 1.7, int(self.rate * 1.7))) * 9000
        start = int(self.rate * 0.6)
        pcm[start:start + tone.size] = tone.astype(np.int16)
        handle = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        handle.close()
        self.path = Path(handle.name)
        with wave.open(str(self.path), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(self.rate)
            f.writeframes(pcm.tobytes())

    def tearDown(self):
        self.path.unlink(missing_ok=True)

    def test_auto_out_waits_for_tail_but_drops_unused_silence(self):
        self.assertIsNone(delivery.STANDARD.seconds)
        out = delivery._out_point(self.path, [dict(start=.6, end=2.08)], [], None, 4, 30)
        self.assertGreater(out, 2.3)
        self.assertLess(out, 2.55)
        self.assertAlmostEqual(out*30, round(out*30))

    def test_target_is_only_a_reference(self):
        lines = [dict(start=.6, end=1.5), dict(start=1.6, end=2.3), dict(start=3., end=3.9)]
        self.assertEqual(delivery._out_point(self.path, lines, [], None, 4, 30), 4)
        end = delivery._out_point(self.path, lines, [], 1.5, 4, 30)
        self.assertTrue(2.3 < end < 3.)
        self.assertEqual(delivery._out_point(self.path, [dict(start=0, end=25)], [], None, 25.1, 30), 25.1)

    def test_isolated_flash_is_removed_from_source_not_only_stats(self):
        cuts = [1.2, 1.5, 3.1, 3.5]
        bounds = delivery._shot_bounds(cuts, 4)
        self.assertGreaterEqual(4-bounds[-2], .8)
        plan = delivery._smooth_shots(cuts, 4, bounds)
        self.assertAlmostEqual(sum(b-a for a,b,_,_ in plan), 4.)
        for a,b,src,speed in plan:
            self.assertTrue(src >= 1.5 or src+(b-a)*speed <= 1.2 + 1e-6)
        self.assertEqual(plan[-1][-1], 1.)

    def test_flash_at_join_and_end(self):
        for a,b,total in [(0,1/30,2),(188/30,189/30,9),(2,2+8/30,2+8/30),(2,3,5)]:
            cuts = [v for v in (a,b) if 0 < v < total]
            plan = delivery._smooth_shots(cuts,total,delivery._shot_bounds(cuts,total))
            self.assertAlmostEqual(sum(y-x for x,y,_,_ in plan),total)
            for x,y,src,speed in plan:
                self.assertTrue(src >= b-1e-6 or src+(y-x)*speed <= a+1e-6)
                self.assertGreaterEqual(speed,.59999)

    def test_dense_motion_is_not_retimed(self):
        cuts = [1., 1.2, 1.4, 1.6, 1.8]
        plan = delivery._smooth_shots(cuts, 4, delivery._shot_bounds(cuts, 4))
        self.assertTrue(all(src == a and speed == 1. for a, b, src, speed in plan))

    def test_cut_covers_trailing_syllable(self):
        sentences = [{"start": 0.55, "end": 2.30, "text": "这一句要删掉"}]
        words = [  # 语音识别把词末报早了 0.2 秒，真实收音到 2.28
            {"start": 0.60, "end": 1.10, "word": "这一句"},
            {"start": 1.10, "end": 1.60, "word": "要"},
            {"start": 1.60, "end": 2.08, "word": "删掉"},
        ]
        left, right = delivery._speech_cut(str(self.path), sentences, words, 0, 30.0)
        self.assertLessEqual(left, 0.66)
        self.assertGreaterEqual(right, 2.24)
        self.assertAlmostEqual(right * 30, round(right * 30), places=6)

    def test_missing_word_times_refuse_to_cut(self):
        with self.assertRaises(ValueError):
            delivery._speech_cut(str(self.path), [{"start": 0, "end": 2, "text": "x"}], [], 0, 30.0)


if __name__ == "__main__":
    unittest.main()
