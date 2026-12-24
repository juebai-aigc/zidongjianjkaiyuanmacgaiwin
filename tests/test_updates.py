import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from editroom import updates


class VersionTests(unittest.TestCase):
    def test_version_tuple_pads_and_ignores_noise(self):
        self.assertEqual(updates.version_tuple("1.2.3"), (1, 2, 3, 0))
        self.assertEqual(updates.version_tuple("v0.10"), (0, 10, 0, 0))
        self.assertEqual(updates.version_tuple(""), (0, 0, 0, 0))

    def test_newer_compares_each_part(self):
        self.assertTrue(updates.is_newer("0.2.0", "0.1.9"))
        self.assertFalse(updates.is_newer("0.1.0", "0.1.0"))
        self.assertFalse(updates.is_newer("0.0.9", "0.1.0"))

    def test_parse_feed_needs_a_version(self):
        found = updates.parse_feed(json.dumps({"version": "0.3.0", "url": "https://x/y.exe"}))
        self.assertIsNotNone(found)
        self.assertEqual(found.version, "0.3.0")
        self.assertEqual(found.url, "https://x/y.exe")
        self.assertIsNone(updates.parse_feed("not json"))
        self.assertIsNone(updates.parse_feed(json.dumps({"url": "https://x"})))

    def test_check_without_feed_never_goes_online(self):
        with mock.patch("urllib.request.urlopen") as opened:
            self.assertIsNone(updates.check(""))
            opened.assert_not_called()

    def test_local_file_feed_is_supported(self):
        with tempfile.TemporaryDirectory(prefix="editroom-feed-") as folder:
            feed = Path(folder) / "feed.json"
            feed.write_text(json.dumps({"version": "9.0.0", "url": "https://x"}), encoding="utf-8")
            found = updates.check(str(feed))
            self.assertIsNotNone(found)
            self.assertEqual(found.version, "9.0.0")
            self.assertIsNone(updates.check(str(Path(folder) / "absent.json")))

    def test_check_returns_only_when_newer(self):
        body = json.dumps({"version": "9.9.9", "url": "https://x"}).encode()

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _limit=0):
                return body

        with mock.patch("urllib.request.urlopen", return_value=Response()):
            found = updates.check("https://feed")
        self.assertIsNotNone(found)
        self.assertEqual(found.version, "9.9.9")

        older = json.dumps({"version": "0.0.1"}).encode()

        class Old:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _limit=0):
                return older

        with mock.patch("urllib.request.urlopen", return_value=Old()):
            self.assertIsNone(updates.check("https://feed"))


if __name__ == "__main__":
    unittest.main()
