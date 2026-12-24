"""What's said in a file: sentences, pauses, words and the cache around them."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from editroom import actions, transcripts
from editroom.captions import CaptionError
from editroom.model import CLIP_AUDIO, CLIP_IMAGE, MediaAsset, Project


def media(path: str, has_audio: bool = True, kind: str = "video") -> MediaAsset:
    return MediaAsset(
        id="asset-1",
        path=path,
        name=Path(path).name,
        duration=6.0,
        width=640,
        height=360,
        fps=30,
        has_audio=has_audio,
        kind=kind,
    )


SPOKEN = (
    [
        {"start": 0.0, "end": 1.4, "text": "第一句"},
        {"start": 2.0, "end": 3.2, "text": "第二句"},
        {"start": 3.3, "end": 4.0, "text": "第三句"},
    ],
    [],
)


class DeliveryCaptionTests(unittest.TestCase):
    def test_short_tail_keeps_price_unit_and_last_word(self):
        from editroom.delivery import speech_cues
        for text in ('四个人吃这一桌团购132元', '翻过去纹理紧实吃着特别够味'):
            words = [dict(start=i * .15, end=(i + 1) * .15, word=char) for i, char in enumerate(text)]
            sentences = [dict(start=0, end=words[-1]['end'], text=text)]
            cues = speech_cues(sentences, words)
            self.assertEqual([cue.text for cue in cues], [text])
            self.assertAlmostEqual(cues[0].end, words[-1]['end'])

    def test_missing_word_times_keep_full_sentence(self):
        from editroom.delivery import speech_cues
        text = '四个人吃这一桌团购132元荤素主食饮料都配齐'
        cues = speech_cues([dict(start=0, end=4, text=text)], [])
        self.assertEqual(''.join(cue.text for cue in cues), text)
        self.assertTrue(any('132元' in cue.text for cue in cues))
        self.assertEqual(cues[-1].end, 4)


class PauseTests(unittest.TestCase):
    def test_gaps_between_sentences_become_pauses(self):
        found = transcripts.pauses(SPOKEN[0])
        self.assertEqual(len(found), 1)
        self.assertAlmostEqual(found[0]["start"], 1.4, places=3)
        self.assertAlmostEqual(found[0]["end"], 2.0, places=3)
        self.assertAlmostEqual(found[0]["length"], 0.6, places=3)

    def test_short_gaps_are_not_pauses(self):
        sentences = [
            {"start": 0.0, "end": 1.0, "text": "a"},
            {"start": 1.1, "end": 2.0, "text": "b"},
        ]
        self.assertEqual(transcripts.pauses(sentences), [])

    def test_one_sentence_has_no_pauses(self):
        self.assertEqual(transcripts.pauses(SPOKEN[0][:1]), [])


class HearTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="editroom-hear-")
        self.root = Path(self._dir.name)
        self.media_file = self.root / "talk.mp4"
        self.media_file.write_bytes(b"stub")
        self._cache = Path(tempfile.gettempdir()) / "editroom-transcripts"
        for stale in self._cache.glob("*.json"):
            stale.unlink()

    def tearDown(self):
        self._dir.cleanup()

    def test_hear_returns_sentences_pauses_and_words(self):
        with mock.patch.object(transcripts, "_listen", return_value=SPOKEN) as listen:
            heard = transcripts.hear(self.media_file, words=True)
        listen.assert_called_once()
        self.assertEqual([item["text"] for item in heard["sentences"]], ["第一句", "第二句", "第三句"])
        self.assertEqual(len(heard["pauses"]), 1)
        self.assertIn("words", heard)

    def test_a_file_is_only_heard_once(self):
        with mock.patch.object(transcripts, "_listen", return_value=SPOKEN) as listen:
            first = transcripts.hear(self.media_file)
            second = transcripts.hear(self.media_file)
        self.assertEqual(listen.call_count, 1)
        self.assertEqual(first, second)

    def test_words_and_sentences_have_their_own_cache(self):
        with mock.patch.object(transcripts, "_listen", return_value=SPOKEN) as listen:
            transcripts.hear(self.media_file)
            transcripts.hear(self.media_file, words=True)
        self.assertEqual(listen.call_count, 2)

    def test_the_cache_is_json_on_disk(self):
        with mock.patch.object(transcripts, "_listen", return_value=SPOKEN):
            transcripts.hear(self.media_file)
        written = list(self._cache.glob("*.json"))
        self.assertEqual(len(written), 1)
        data = json.loads(written[0].read_text(encoding="utf-8"))
        self.assertEqual(len(data["sentences"]), 3)

    def test_a_missing_file_says_so(self):
        with self.assertRaises(CaptionError):
            transcripts.hear(self.root / "nope.mp4")

    def test_without_faster_whisper_it_says_what_to_install(self):
        with mock.patch.dict("sys.modules", {"faster_whisper": None}):
            with self.assertRaises(CaptionError) as caught:
                transcripts._listen(self.media_file, False)
        self.assertIn("faster-whisper", str(caught.exception))

    def test_available_reports_a_bool(self):
        self.assertIsInstance(transcripts.available(), bool)


class TranscriptToolTests(unittest.TestCase):
    def test_the_tool_is_listed_and_reads_only(self):
        self.assertIn("get_transcript", actions.TOOLS)
        self.assertFalse(actions.TOOLS["get_transcript"].write)

    def test_what_was_said_comes_back(self):
        with tempfile.TemporaryDirectory(prefix="editroom-ask-") as directory:
            path = Path(directory) / "talk.mp4"
            path.write_bytes(b"stub")
            project = Project.from_asset(media(str(path)))
            with mock.patch.object(actions.transcripts, "hear", return_value={
                "sentences": SPOKEN[0], "words": [], "pauses": transcripts.pauses(SPOKEN[0])
            }) as hear:
                result = actions.call_tool(project, "get_transcript", {"asset_id": "asset-1", "words": True})
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(result["sentences"]), 3)
        self.assertTrue(hear.call_args.kwargs["words"])

    def test_a_silent_file_says_there_is_no_sound(self):
        project = Project.from_asset(media("C:/video/still.mp4", has_audio=False))
        result = actions.call_tool(project, "get_transcript", {"asset_id": "asset-1"})
        self.assertEqual(result["status"], "no_sound")

    def test_no_speech_recognition_reads_as_unavailable(self):
        project = Project.from_asset(media("C:/video/talk.mp4"))
        with mock.patch.object(actions.transcripts, "hear", side_effect=CaptionError("装 faster-whisper")):
            result = actions.call_tool(project, "get_transcript", {"asset_id": "asset-1"})
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("faster-whisper", result["note"])

    def test_a_picture_has_nothing_to_say(self):
        project = Project.from_asset(media("C:/video/still.png", kind=CLIP_IMAGE))
        with self.assertRaises(ValueError):
            actions.call_tool(project, "get_transcript", {"asset_id": "asset-1"})

    def test_sound_files_are_heard_too(self):
        with tempfile.TemporaryDirectory(prefix="editroom-ask-") as directory:
            path = Path(directory) / "talk.wav"
            path.write_bytes(b"stub")
            project = Project.from_asset(media(str(path), kind=CLIP_AUDIO))
            with mock.patch.object(actions.transcripts, "hear", return_value={
                "sentences": SPOKEN[0], "words": [], "pauses": transcripts.pauses(SPOKEN[0])
            }):
                result = actions.call_tool(project, "get_transcript", {"asset_id": "asset-1"})
        self.assertEqual(result["status"], "ok")


if __name__ == "__main__":
    unittest.main()
