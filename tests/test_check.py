import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import build_feed  # noqa: E402
import check  # noqa: E402
import seed  # noqa: E402

# Only present inside the app's repository, not in a copy of this folder.
STARTER = os.path.join(ROOT, "..", "rust", "crates", "ds-shorts", "assets", "starter-feed.json")

with open(os.path.join(ROOT, "cases.json"), encoding="utf-8") as _handle:
    CASES = json.load(_handle)


def quiet(function, *args, **kwargs):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = function(*args, **kwargs)
    return code, out.getvalue()


class NoNet:
    def get(self, *args, **kwargs):
        raise AssertionError("the network was asked")


class FakeNet:
    """Answers by the start of the address; anything else is 404."""

    def __init__(self, **answers):
        self.answers = answers
        self.asked = []

    def get(self, url, headers=None, body=True):
        self.asked.append(url)
        for key, prefix in (("video", "https://www.youtube.com/"), ("api", "https://api.github.com/"),
                            ("marker", "https://raw.githubusercontent.com/"), ("site", "https://example.org/")):
            if url.startswith(prefix) and key in self.answers:
                answer = self.answers[key]
                if isinstance(answer, Exception):
                    raise answer
                status, value = answer
                data = value if isinstance(value, bytes) else json.dumps(value).encode()
                return status, data, url
        return 404, b"", url


class Folder(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        os.mkdir(os.path.join(self.root, "entries"))
        guard = mock.patch("socket.socket.connect", side_effect=AssertionError("network"))
        guard.start()
        self.addCleanup(guard.stop)

    def put(self, entry, name=None):
        path = os.path.join(self.root, "entries", name or entry["id"] + ".json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(entry, handle, ensure_ascii=False)

    def offline(self, *extra):
        return quiet(check.main, ["--root", self.root, "--offline", *extra], net=NoNet())


class Cases(unittest.TestCase):
    def test_every_shared_case(self):
        self.assertGreaterEqual(len(CASES), 20)
        for case in CASES:
            with self.subTest(case["name"]):
                issues = check.validate(case["entry"])
                if case["ok"]:
                    self.assertEqual(issues, [])
                else:
                    self.assertEqual({field for field, _ in issues}, {case["field"]}, issues)

    def test_addresses_are_read_as_a_browser_reads_them(self):
        for bad in ("https://0x7f.1/", "https://127.1/", "https://１２７.0.0.1/", "https://localhost。/",
                    "https://%6cocalhost/", "https://[::ffff:10.0.0.1]/", "https://a.example..1/",
                    "https:///example.org/", "https://example.org:99999/"):
            with self.subTest(bad), self.assertRaises(ValueError):
                check.check_https(bad)
        self.assertEqual(check.repo_of("https://GitHub.com:443/a/b.git/"), ("github", "a/b"))
        self.assertEqual(check.repo_of("https://github.com/a/x/../b"), ("github", "a/b"))
        for bad in ("https://github.com/a/b?", "https://github.com/a/b#x", "https://github.com:8443/a/b"):
            self.assertIsNone(check.repo_of(bad), bad)

    def test_a_private_answer_of_the_resolver_is_refused(self):
        answers = [(0, 0, 0, "", ("93.184.216.34", 443)), (0, 0, 0, "", ("10.0.0.1", 443))]
        with mock.patch("socket.getaddrinfo", return_value=answers), self.assertRaises(check.Refused):
            check.Net().get("https://example.org/")

    def test_a_redirect_to_a_private_address_is_refused(self):
        reply = mock.Mock(status=302)
        reply.getheader.return_value = "https://127.0.0.1/"
        public = [(0, 0, 0, "", ("93.184.216.34", 443))]
        with mock.patch("socket.getaddrinfo", return_value=public), \
                mock.patch.object(check._PinnedConnection, "request"), \
                mock.patch.object(check._PinnedConnection, "getresponse", return_value=reply), \
                self.assertRaises(check.Refused):
            check.Net().get("https://example.org/")


class Entries(Folder):
    def good(self, **changes):
        return {**CASES[0]["entry"], **changes}

    def test_file_names_ids_and_videos(self):
        self.put(self.good())
        self.assertEqual(self.offline()[0], 0)
        self.put(self.good(id="another-id"), "wrong-name.json")
        code, out = self.offline()
        self.assertEqual(code, 1)
        self.assertIn("must be named another-id.json", out)
        self.assertIn("is already in", out)

    def test_only_entries_may_change(self):
        self.put(self.good())
        changed = os.path.join(self.root, "changed.txt")
        with open(changed, "wb") as handle:
            handle.write(b"entries/2026-12-so-arm100.json\0check.py\0")
        code, out = self.offline("--changed", changed, "--author", "someone-else")
        self.assertEqual(code, 1)
        self.assertIn("error: check.py", out)
        self.assertIn("submitter: must be the account that opens this pull request", out)

    def test_links_and_other_files_are_refused(self):
        os.symlink("/etc/hosts", os.path.join(self.root, "entries", "link.json"))
        with open(os.path.join(self.root, "entries", "nan.json"), "w") as handle:
            handle.write('{"x": NaN}')
        os.mkdir(os.path.join(self.root, "entries", "sub"))
        entries, errors = check.load_entries(self.root)
        self.assertEqual(entries, {})
        self.assertEqual([name for name, _ in errors], ["link.json", "nan.json", "sub"])

    def test_a_site_that_will_not_say_is_for_a_person(self):
        self.put(self.good())
        net = FakeNet(video=(429, {}), api=(403, {}))
        code, out = quiet(check.main, ["--root", self.root], net=net)
        self.assertEqual(code, 0)
        self.assertEqual(out.count("needs manual review:"), 2)
        code, out = quiet(check.main, ["--root", self.root], net=FakeNet())
        self.assertEqual(code, 1)

    @unittest.skipUnless(os.path.isfile(STARTER), "the app's starter feed is not here")
    def test_seed_then_check_and_build_offline(self):
        with open(STARTER, encoding="utf-8") as handle:
            starter = json.load(handle)["entries"]
        code, out = quiet(seed.main, [STARTER, "--root", self.root])
        self.assertEqual(code, 0, out)
        code, out = self.offline()
        self.assertEqual(code, 0, out)
        self.assertIn(f"{len(starter)} good entries", out)
        code, out = quiet(build_feed.main, ["--root", self.root, "--offline"], net=NoNet())
        self.assertEqual(code, 0, out)
        with open(os.path.join(self.root, "feed.json"), encoding="utf-8") as handle:
            feed = json.load(handle)
        self.assertEqual({e["id"] for e in feed["entries"]}, {e["id"] for e in starter})
        self.assertFalse(any("meta" in e for e in feed["entries"]))


class Feed(Folder):
    def setUp(self):
        super().setUp()
        self.entry = json.loads(json.dumps(CASES[0]["entry"]))
        self.put(self.entry)

    def run_day(self, day, **answers):
        answers.setdefault("video", (200, {"author_name": "Maker"}))
        feed, status, _ = build_feed.build(self.root, FakeNet(**answers), f"2026-12-{day:02d}")
        for name, value in (("feed.json", feed), ("status.json", status)):
            build_feed._write(os.path.join(self.root, name), value)
        return feed["entries"][0]["meta"], status["links"].get(self.entry["id"])

    def test_a_link_is_dead_after_failures_on_three_days(self):
        ok = (200, {"stargazers_count": 7, "archived": False, "license": {"spdx_id": "MIT"}})
        meta, _ = self.run_day(1, api=ok)
        self.assertEqual((meta["link_ok"], meta["stars"], meta["license"], meta["video_author"]),
                         (True, 7, "MIT", "Maker"))
        self.assertTrue(self.run_day(2, api=(404, {}))[0]["link_ok"])
        meta, link = self.run_day(2, api=(404, {}))  # the same day counts once
        self.assertEqual(link["failed_days"], ["2026-12-02"])
        self.assertTrue(self.run_day(3, api=(404, {}))[0]["link_ok"])
        self.assertEqual(self.run_day(4, api=(429, {}))[1]["failed_days"], ["2026-12-02", "2026-12-03"])
        meta, _ = self.run_day(5, api=(404, {}))
        self.assertFalse(meta["link_ok"])
        self.assertEqual(meta["stars"], 7)  # what was known is kept
        meta, link = self.run_day(6, api=ok)
        self.assertTrue(meta["link_ok"])
        self.assertIsNone(link)

    def test_who_is_verified_as_the_author(self):
        api = (200, {})
        self.assertFalse(self.run_day(1, api=api)[0]["author_verified"])
        self.assertTrue(self.run_day(2, api=api, marker=(200, b"# makers\n@Octo-Cat\n"))[0]["author_verified"])
        self.assertTrue(self.run_day(3, api=api, marker=check.Unreachable("x"))[0]["author_verified"])
        self.entry["submitter"] = "therobotstudio"
        self.put(self.entry)
        self.assertTrue(self.run_day(4, api=api)[0]["author_verified"])

    def test_a_website_is_verified_by_its_well_known_file(self):
        self.entry.update(openness="closed", project={"type": "homepage", "url": "https://example.org/arm"})
        net = FakeNet(site=(200, b"octo-cat\n"))
        self.assertTrue(build_feed.author_verified(net, self.entry))
        self.assertEqual(net.asked, ["https://example.org/.well-known/builder-shorts.txt"])


if __name__ == "__main__":
    unittest.main()
