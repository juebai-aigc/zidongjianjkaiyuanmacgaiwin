"""交付规则回归：价格花字只认完整金额、AI 纠错要落到字幕、删句切点覆盖尾音。"""

import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from editroom import delivery
from editroom.model import CaptionBlock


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


class CaptionFixTests(unittest.TestCase):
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
