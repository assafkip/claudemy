"""Regression tests for skills/claudemy/scripts. Stdlib only.

Run from the repo root:  python3 -m unittest discover -s tests
Each test names the GitHub issue it guards.
"""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "claudemy" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import check_lessons  # noqa: E402
import package_class  # noqa: E402
import render_audio  # noqa: E402
import scrape  # noqa: E402


ATOM = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry>
  <title>Blogger order</title>
  <published>2024-01-02T00:00:00Z</published>
  <content type="html">short summary</content>
  <link rel="replies" type="application/atom+xml" href="https://blog.example.com/feeds/123/comments/default"/>
  <link rel="edit" type="application/atom+xml" href="https://www.blogger.com/feeds/1/posts/default/123"/>
  <link rel="self" type="application/atom+xml" href="https://www.blogger.com/feeds/1/posts/default/123"/>
  <link rel="alternate" type="text/html" href="https://blog.example.com/2024/01/my-post.html"/>
</entry>
<entry>
  <title>No rel at all</title>
  <link href="https://blog.example.com/2024/01/plain.html"/>
</entry>
<entry>
  <title>Enclosure first</title>
  <link rel="enclosure" type="audio/mpeg" href="https://blog.example.com/ep1.mp3"/>
  <link rel="alternate" type="text/html" href="https://blog.example.com/2024/01/ep1.html"/>
</entry>
<entry>
  <title>Only a self link</title>
  <link rel="self" href="https://blog.example.com/feeds/999"/>
</entry>
</feed>"""


class AtomLinks(unittest.TestCase):
    """Issue #2: the entry url is the rel="alternate" link, not the first <link>."""

    def test_prefers_alternate_over_earlier_links(self):
        urls = [it["url"] for it in scrape.feed_items(ATOM)]
        self.assertEqual(urls[0], "https://blog.example.com/2024/01/my-post.html")
        self.assertEqual(urls[1], "https://blog.example.com/2024/01/plain.html")
        self.assertEqual(urls[2], "https://blog.example.com/2024/01/ep1.html")

    def test_falls_back_to_the_only_link(self):
        urls = [it["url"] for it in scrape.feed_items(ATOM)]
        self.assertEqual(urls[3], "https://blog.example.com/feeds/999")


INDEX = """<?xml version="1.0"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://site.com/post-sitemap1.xml</loc><lastmod>2024-05-01</lastmod></sitemap>
<sitemap><loc>https://site.com/post-sitemap2.xml</loc><lastmod>2024-06-01</lastmod></sitemap>
<sitemap><loc>https://site.com/page-sitemap.xml</loc></sitemap>
</sitemapindex>"""

CHILD = """<?xml version="1.0"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://site.com/blog/{a}</loc><lastmod>{da}T10:00:00+00:00</lastmod></url>
<url><loc>https://site.com/blog/{b}</loc><lastmod>{db}</lastmod></url>
<url><loc>https://site.com/about</loc></url>
</urlset>"""

SELF_INDEX = """<sitemapindex><sitemap><loc>https://loop.com/sitemap.xml</loc></sitemap></sitemapindex>"""


class SitemapIndex(unittest.TestCase):
    """Issue #3: a sitemap index is followed instead of yielding zero posts."""

    def test_follows_child_sitemaps(self):
        pages = {
            "https://site.com/sitemap.xml": INDEX,
            "https://site.com/post-sitemap1.xml": CHILD.format(a="one", da="2024-01-05", b="two", db="2024-02-05"),
            "https://site.com/post-sitemap2.xml": CHILD.format(a="three", da="2024-03-05", b="four", db="2024-04-05"),
            "https://site.com/page-sitemap.xml": "<urlset><url><loc>https://site.com/contact</loc></url></urlset>",
        }
        site = {"sitemaps": ["https://site.com/sitemap.xml"], "url_pattern": r"site\.com/blog/"}
        with mock.patch.object(scrape, "fetch", side_effect=lambda u: pages[u]):
            entries = scrape.sitemap_entries(site)
        self.assertEqual(entries, [
            ("2024-04-05", "https://site.com/blog/four"),
            ("2024-03-05", "https://site.com/blog/three"),
            ("2024-02-05", "https://site.com/blog/two"),
            ("2024-01-05", "https://site.com/blog/one"),
        ])

    def test_plain_urlset_still_works(self):
        pages = {"https://site.com/post-sitemap1.xml": CHILD.format(a="x", da="2024-01-01", b="y", db="2024-01-02")}
        site = {"sitemaps": ["https://site.com/post-sitemap1.xml"], "url_pattern": r"site\.com/blog/"}
        with mock.patch.object(scrape, "fetch", side_effect=lambda u: pages[u]):
            entries = scrape.sitemap_entries(site)
        self.assertEqual([u for _, u in entries], ["https://site.com/blog/y", "https://site.com/blog/x"])

    def test_url_in_two_child_sitemaps_is_listed_once(self):
        # WordPress lists posts in its post sitemap and again in its image sitemap.
        pages = {
            "https://site.com/sitemap.xml": "<sitemapindex><sitemap><loc>https://site.com/posts.xml</loc></sitemap>"
                                            "<sitemap><loc>https://site.com/images.xml</loc></sitemap></sitemapindex>",
            "https://site.com/posts.xml": CHILD.format(a="one", da="2024-01-05", b="two", db="2024-02-05"),
            "https://site.com/images.xml": "<urlset><url><loc>https://site.com/blog/one</loc>"
                                           "<lastmod>2024-06-01</lastmod></url></urlset>",
        }
        site = {"sitemaps": ["https://site.com/sitemap.xml"], "url_pattern": r"site\.com/blog/"}
        with mock.patch.object(scrape, "fetch", side_effect=lambda u: pages[u]):
            entries = scrape.sitemap_entries(site)
        self.assertEqual(entries, [("2024-06-01", "https://site.com/blog/one"), ("2024-02-05", "https://site.com/blog/two")])

    def test_self_referencing_index_terminates(self):
        pages = {"https://loop.com/sitemap.xml": SELF_INDEX}
        site = {"sitemaps": ["https://loop.com/sitemap.xml"], "url_pattern": r"loop\.com/"}
        with mock.patch.object(scrape, "fetch", side_effect=lambda u: pages[u]) as f:
            entries = scrape.sitemap_entries(site)
        self.assertEqual(entries, [])
        self.assertLess(f.call_count, 10)


CARD_OK = """**Listen:** x.mp3 (2 min)
**The idea, in three lines**
**Impact:** things
**Who says it:** people
**Try it** · Quick Win · 5 min
**Rule to keep** rule
**Skip** none
**Go deeper (optional)** links
https://example.com/a"""

CARD_TRY_IT_COMMENTED = """<!-- draft: **Try it** placeholder to fill in after render -->
**Listen:** x.mp3 (2 min)
**The idea, in three lines**
**Impact:** things
**Who says it:** people
**Rule to keep** rule
**Skip** none
**Go deeper (optional)** links
https://example.com/a"""

CARD_DEMAND_IN_COMMENT = CARD_OK.replace("**Try it**", "<!-- editor note: you must fix the ending -->\n**Try it**")

CARD_URL_ONLY_IN_COMMENT = CARD_OK.replace("\nhttps://example.com/a", "\n<!-- https://example.com/a -->")

CARD_BAD_URL_IN_COMMENT = CARD_OK + "\n<!-- maybe also https://example.com/never-fetched -->"


class CardComments(unittest.TestCase):
    """Issue #4: every card check runs on the text the learner sees, comments removed."""

    URLS = {"https://example.com/a"}

    def test_clean_card_passes(self):
        self.assertEqual(check_lessons.check_card(CARD_OK, self.URLS), [])

    def test_section_only_inside_a_comment_is_missing(self):
        problems = check_lessons.check_card(CARD_TRY_IT_COMMENTED, self.URLS)
        self.assertIn("card missing '**Try it**'", problems)

    def test_demand_phrase_inside_a_mid_card_comment_is_ignored(self):
        self.assertEqual(check_lessons.check_card(CARD_DEMAND_IN_COMMENT, self.URLS), [])

    def test_url_only_inside_a_comment_does_not_count_as_a_source(self):
        problems = check_lessons.check_card(CARD_URL_ONLY_IN_COMMENT, self.URLS)
        self.assertIn("card cites no source", problems)

    def test_unfetched_url_inside_a_comment_does_not_fail(self):
        self.assertEqual(check_lessons.check_card(CARD_BAD_URL_IN_COMMENT, self.URLS), [])


class ZipMembers(unittest.TestCase):
    """Issue #5: two mp3s in one lesson folder keep distinct names in the zip."""

    def test_duplicate_mp3s_keep_distinct_member_names(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            one = ws / "class" / "01-lesson"
            two = ws / "class" / "02-other"
            one.mkdir(parents=True)
            two.mkdir(parents=True)
            (one / "old.mp3").write_bytes(b"OLD AUDIO")
            (one / "new.mp3").write_bytes(b"NEW AUDIO")
            (two / "other.mp3").write_bytes(b"OTHER")
            out = ws / "deliver"
            out.mkdir()
            made = package_class.zip_audio(ws, out, 1024 * 1024)
            with zipfile.ZipFile(made[0]) as z:
                names = z.namelist()
                self.assertEqual(len(names), 3)
                self.assertEqual(len(set(names)), 3, names)
                # A folder with one mp3 keeps the numbered lesson name the learner sees today.
                self.assertIn("02-other.mp3", names)
                self.assertEqual(z.read("02-other.mp3"), b"OTHER")
                payloads = {z.read(n) for n in names}
                self.assertEqual(payloads, {b"OLD AUDIO", b"NEW AUDIO", b"OTHER"})


REPO = Path(__file__).resolve().parents[1]


def quiet():
    """Capture stdout and stderr together; returns (context manager, buffer)."""
    buf = io.StringIO()
    stack = contextlib.ExitStack()
    stack.enter_context(contextlib.redirect_stdout(buf))
    stack.enter_context(contextlib.redirect_stderr(buf))
    return stack, buf


def long_html(words=300, paras=1):
    return "".join("<p>" + "word " * (words // paras) + "</p>" for _ in range(paras))


class SubstackNotJson(unittest.TestCase):
    """A Substack host answering HTML (bot check, login page) fails that author, not the run."""

    def test_other_authors_still_run(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "sources.json").write_text(json.dumps({"authors": [
                {"name": "First", "substack": "first.substack.com"},
                {"name": "Second", "substack": "second.substack.com"}]}))
            stack, buf = quiet()
            with stack, mock.patch.object(scrape, "fetch", return_value="<html>Just a moment...</html>"):
                scrape.main(ws)
            out = buf.getvalue()
        self.assertIn("First: FAILED", out)
        self.assertIn("Second: FAILED", out)
        self.assertIn("not JSON", out)


class CheckerUrlForms(unittest.TestCase):
    """The same page in a slightly different spelling is the same page."""

    URLS = {"https://www.a.com/post"}

    def test_harmless_variants_pass(self):
        for variant in ["https://www.a.com/post/", "https://www.a.com/post#method", "**https://www.a.com/post**",
                        "https://www.a.com/post;", "http://a.com/post", "https://www.a.com/post."]:
            self.assertEqual(check_lessons.check_card(CARD_OK.replace("https://example.com/a", variant), self.URLS),
                             [], variant)

    def test_a_different_page_still_fails(self):
        problems = check_lessons.check_card(CARD_OK.replace("https://example.com/a", "https://www.a.com/post-2"), self.URLS)
        self.assertEqual(len(problems), 1)
        self.assertIn("not in raw/", problems[0])

    def test_plan_uses_the_same_forms(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "class").mkdir()
            (ws / "class" / "lesson-plan.md").write_text("Lesson 1 draws on https://www.a.com/post/ and http://a.com/post#x")
            stack, buf = quiet()
            with stack:
                failed = check_lessons.check_plan(ws, self.URLS)
        self.assertFalse(failed, buf.getvalue())


SITEMAP_TWO = ("<urlset><url><loc>https://s.com/blog/a</loc></url>"
               "<url><loc>https://s.com/blog/b</loc></url></urlset>")
THIN_PAGE = "<html><body><main>too short</main></body></html>"


class PersonModeReasons(unittest.TestCase):
    """Sitemap and RSS modes name every page they did not save, like web mode does."""

    def test_sitemap_mode_prints_reasons(self):
        pages = {"https://s.com/sitemap.xml": SITEMAP_TWO, "https://s.com/blog/a": THIN_PAGE, "https://s.com/blog/b": THIN_PAGE}
        with tempfile.TemporaryDirectory() as td:
            stack, buf = quiet()
            with stack, mock.patch.object(scrape, "fetch", side_effect=lambda u: pages[u]), \
                    mock.patch.object(scrape, "fetch_bytes", side_effect=lambda u: pages[u].encode()), \
                    mock.patch.object(scrape.time, "sleep"):
                scrape.scrape_sitemap(Path(td), {"name": "Site Person"},
                                      {"sitemaps": ["https://s.com/sitemap.xml"], "url_pattern": r"s\.com/blog/"})
        out = buf.getvalue()
        self.assertIn("thin or JavaScript-only", out)
        self.assertIn("https://s.com/blog/a", out)
        self.assertIn("https://s.com/blog/b", out)

    def test_rss_mode_prints_reasons(self):
        feed = ('<rss><channel><item><title>t</title><link>https://s.com/blog/a</link>'
                '<description>short</description></item></channel></rss>')
        with tempfile.TemporaryDirectory() as td:
            stack, buf = quiet()
            with stack, mock.patch.object(scrape, "fetch_bytes", side_effect=lambda u: (feed if u.endswith("/feed") else THIN_PAGE).encode()), \
                    mock.patch.object(scrape.time, "sleep"):
                scrape.scrape_rss(Path(td), {"name": "Feed Person"}, {"feed": "https://s.com/feed"})
        out = buf.getvalue()
        self.assertIn("thin or JavaScript-only", out)
        self.assertIn("https://s.com/blog/a", out)


class WebFilenames(unittest.TestCase):
    """Two pages that would share a filename both stay on disk."""

    def test_same_slug_same_date_keeps_both(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            web = {"name": "web"}
            scrape.write_post(out, web, "A", "undated", "https://docs.example.com/guide/intro", "word " * 200)
            scrape.write_post(out, web, "B", "undated", "https://docs.example.com/tutorial/intro", "word " * 200)
            scrape.write_post(out, web, "A again", "undated", "https://docs.example.com/guide/intro", "word " * 201)
            files = sorted(p.name for p in out.glob("*.md"))
            self.assertEqual(len(files), 2, files)
            self.assertEqual(scrape.urls_on_disk(out),
                             {"https://docs.example.com/guide/intro", "https://docs.example.com/tutorial/intro"})


class SubstackLimits(unittest.TestCase):
    """Substack mode honours limit and min_words like the other modes."""

    def test_limit_and_min_words(self):
        archive = [{"slug": "one", "post_date": "2024-03-01T00:00:00Z", "canonical_url": "https://j.substack.com/p/one"},
                   {"slug": "short", "post_date": "2024-02-01T00:00:00Z", "canonical_url": "https://j.substack.com/p/short"},
                   {"slug": "three", "post_date": "2024-01-01T00:00:00Z", "canonical_url": "https://j.substack.com/p/three"},
                   {"slug": "four", "post_date": "2023-12-01T00:00:00Z", "canonical_url": "https://j.substack.com/p/four"}]
        calls = []

        def get_json(url):
            calls.append(url)
            if "/archive" in url:
                return [] if "offset=4" in url else archive
            slug = url.rsplit("/", 1)[-1]
            body = "<p>tiny</p>" if slug == "short" else long_html()
            return {"title": slug, "body_html": body, "canonical_url": f"https://j.substack.com/p/{slug}", "audience": "everyone"}

        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            stack, buf = quiet()
            with stack, mock.patch.object(scrape, "get_json", side_effect=get_json), mock.patch.object(scrape.time, "sleep"):
                scrape.scrape_substack(ws, {"name": "Jane", "substack": "j.substack.com", "limit": 2, "min_words": 150},
                                       "j.substack.com")
            urls = scrape.urls_on_disk(ws / "raw" / "jane")
        self.assertEqual(urls, {"https://j.substack.com/p/one", "https://j.substack.com/p/three"})
        self.assertIn("https://j.substack.com/p/short", buf.getvalue())
        self.assertFalse(any(u.endswith("/posts/four") for u in calls), "stopped at the limit")
        self.assertFalse(any("offset=4" in u for u in calls), "no archive page past the limit")


ATOM_XHTML = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>t</title>
<link rel="alternate" href="https://x.com/p"/>
<content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml"><p>%s</p><p>%s</p></div></content>
</entry></feed>""" % ("alpha " * 200, "beta " * 200)


class AtomXhtml(unittest.TestCase):
    """<content type="xhtml"> carries the post as child elements, not text."""

    def test_xhtml_content_is_read(self):
        html = next(scrape.feed_items(ATOM_XHTML))["html"]
        text = scrape.to_text(html)
        self.assertEqual(len(text.split()), 400)
        self.assertIn("\n", text.strip(), "paragraph break kept")


class RssLimitSemantics(unittest.TestCase):
    """limit is the number of posts on disk, in RSS mode as in sitemap mode."""

    def test_limit_counts_posts_on_disk(self):
        items = "".join(f"<item><title>t{i}</title><link>https://s.com/blog/{i}</link>"
                        f"<description><![CDATA[{long_html()}]]></description></item>" for i in range(3))
        feed = f"<rss><channel>{items}</channel></rss>".encode()
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            out = scrape.out_dir(ws, {"name": "Feed Person"})
            scrape.write_post(out, {"name": "Feed Person"}, "t9", "2024-01-01", "https://s.com/blog/9", "word " * 200)
            stack, buf = quiet()
            with stack, mock.patch.object(scrape, "fetch_bytes", return_value=feed), mock.patch.object(scrape.time, "sleep"):
                scrape.scrape_rss(ws, {"name": "Feed Person"}, {"feed": "https://s.com/feed", "limit": 2})
            self.assertEqual(len(scrape.urls_on_disk(out)), 2)
        self.assertIn("2 posts on disk", buf.getvalue())


class VersionStrings(unittest.TestCase):
    """The site's structured data names the same version as the plugin."""

    def test_site_matches_plugin(self):
        plugin = json.loads((REPO / ".claude-plugin" / "plugin.json").read_text())["version"]
        site = re.search(r'"softwareVersion":\s*"([^"]+)"', (REPO / "docs" / "index.html").read_text()).group(1)
        self.assertEqual(site, plugin)


class KeyHook(unittest.TestCase):
    """Repeated SessionStart runs write the export line once."""

    def test_one_export_line(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / "env"
            env_file.touch()
            env = {k: v for k, v in os.environ.items() if k != "ELEVENLABS_API_KEY"}
            env.update({"CLAUDE_PLUGIN_OPTION_ELEVENLABS_API_KEY": "sk-test", "CLAUDE_ENV_FILE": str(env_file)})
            for _ in range(3):
                subprocess.run([sys.executable, str(REPO / "hooks" / "export_elevenlabs_key.py")], env=env, check=True)
            lines = env_file.read_text().splitlines()
        self.assertEqual(lines, ["export ELEVENLABS_API_KEY='sk-test'"])


class ElevenLabsErrors(unittest.TestCase):
    """An HTTP error from ElevenLabs shows the API's own message."""

    def test_error_body_is_shown(self):
        body = io.BytesIO(b'{"detail":{"status":"invalid_api_key","message":"Invalid API key"}}')
        err = urllib.error.HTTPError("https://api.elevenlabs.io/v1/text-to-dialogue", 401, "Unauthorized", {}, body)
        with tempfile.TemporaryDirectory() as td, mock.patch.object(render_audio.urllib.request, "urlopen", side_effect=err):
            with self.assertRaises(SystemExit) as cm:
                render_audio.elevenlabs_parts([("A", "Hello"), ("B", "Hi")], Path(td), "sk-test")
        self.assertIn("401", str(cm.exception))
        self.assertIn("invalid_api_key", str(cm.exception))


class ElevenLabsDefaultVoices(unittest.TestCase):
    """With no override, the request carries two distinct, well-formed voice ids, neither of them
    the retired Liam or Jessica (ElevenLabs drops those on 2026-12-31, PR #19). This checks shape
    only: it cannot tell a real id from a made-up one without calling ElevenLabs."""

    RETIRED = {"TX3LPaxmHKxFdv7VOQHJ", "cgSgspJ2msm6clMCkdW9"}

    def test_defaults_are_wellformed_and_not_retired(self):
        sent = []

        def fake_urlopen(req, timeout=None):
            sent.append(json.loads(req.data))
            return contextlib.nullcontext(io.BytesIO(b"mp3"))

        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDEMY_VOICE_A", "CLAUDEMY_VOICE_B")}
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(render_audio.urllib.request, "urlopen", side_effect=fake_urlopen):
            render_audio.elevenlabs_parts([("A", "Hello"), ("B", "Hi")], Path(td), "sk-test")
        ids = [turn["voice_id"] for body in sent for turn in body["inputs"]]
        self.assertEqual(len(ids), 2)
        self.assertNotEqual(ids[0], ids[1])
        for vid in ids:
            self.assertRegex(vid, r"^[A-Za-z0-9]{20}$")
            self.assertNotIn(vid, self.RETIRED)


class Utf8Reading(unittest.TestCase):
    """Pages and feeds are read as UTF-8, as in v0.3.1. One stray byte costs that byte,
    never the page or the feed. Other encodings are a known gap: GitHub issue #6."""

    def test_utf8_feed_with_one_stray_byte_keeps_its_items(self):
        feed = (b'<?xml version="1.0" encoding="utf-8"?><rss><channel><item><title>It\x92s caf\xc3\xa9</title>'
                b'<link>https://x.com/1</link><description>' + b"word " * 200 + b'</description></item></channel></rss>')
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            stack, buf = quiet()
            with stack, mock.patch.object(scrape, "fetch_bytes", return_value=feed):
                scrape.scrape_rss(ws, {"name": "Feed Person"}, {"feed": "https://x.com/feed"})
            self.assertEqual(scrape.urls_on_disk(ws / "raw" / "feed-person"), {"https://x.com/1"}, buf.getvalue())

    def save(self, page):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            with mock.patch.object(scrape, "fetch_bytes", return_value=page):
                self.assertTrue(scrape.save_page(out, {"name": "web"}, "https://x.com/p", "", 150))
            return next(out.glob("*.md")).read_text(encoding="utf-8")

    def test_utf8_page_with_one_stray_byte(self):
        text = self.save(b'<html><head><meta charset="utf-8"></head><body><main><h1>Caf\xc3\xa9</h1>'
                         + b"word " * 200 + b"It\x92s</main></body></html>")
        self.assertIn("Café", text)
        self.assertNotIn("Ã", text)

    def test_page_declared_latin1_but_sent_as_utf8(self):
        text = self.save(b'<html><head><meta charset="iso-8859-1"></head><body><main><h1>caf\xc3\xa9</h1>'
                         + b"word " * 200 + b"</main></body></html>")
        self.assertIn("café", text)
        self.assertNotIn("Ã", text)


class CheckerUrlEdges(unittest.TestCase):
    """Urls that really end in marks, carry parentheses or sit in backticks still match."""

    def card(self, cite):
        return CARD_OK.replace("https://example.com/a", cite)

    def test_url_that_really_ends_in_an_underscore(self):
        self.assertEqual(check_lessons.check_card(self.card("https://x.com/wiki/Foo_"), {"https://x.com/wiki/Foo_"}), [])
        self.assertEqual(check_lessons.check_card(self.card("https://x.com/yes!"), {"https://x.com/yes!"}), [])

    def test_wikipedia_parentheses_in_a_markdown_link(self):
        url = "https://en.wikipedia.org/wiki/Mercury_(planet)"
        self.assertEqual(check_lessons.check_card(self.card(f"[Mercury]({url})"), {url}), [])

    def test_backticked_url(self):
        self.assertEqual(check_lessons.check_card(self.card("`https://a.com/post`"), {"https://a.com/post"}), [])


class CheckerLocale(unittest.TestCase):
    """The checker reads raw/ as UTF-8, the encoding scrape.py writes, whatever the locale."""

    def test_non_utf8_locale(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "raw" / "web").mkdir(parents=True)
            (ws / "raw" / "web" / "p.md").write_text("---\nauthor: web\ntitle: \"Иван\"\nurl: https://example.com/a\n---\n\nИван\n",
                                                    encoding="utf-8")
            lesson = ws / "class" / "01-x"
            lesson.mkdir(parents=True)
            (lesson / "card.md").write_text(CARD_OK.replace("people", "Иван"), encoding="utf-8")
            (lesson / "script.txt").write_text("\n".join(["A: " + "word " * 15, "B: " + "word " * 15] * 10), encoding="utf-8")
            env = dict(os.environ, LC_ALL="ru_RU.CP1251", PYTHONUTF8="0")
            r = subprocess.run([sys.executable, str(SCRIPTS / "check_lessons.py"), str(ws)], env=env,
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertNotIn("UnicodeDecodeError", r.stderr)
        self.assertIn("ok   01-x", r.stdout, r.stdout + r.stderr)


class CombineCardsLocale(unittest.TestCase):
    """package_class.py combines cards written as UTF-8 too, same as check_lessons.py
    reads raw/, so that must not depend on the locale either."""

    def test_non_utf8_locale(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            lesson = ws / "class" / "01-x"
            lesson.mkdir(parents=True)
            (lesson / "card.md").write_text("**Listen:** x.mp3\nИван café\n", encoding="utf-8")
            env = dict(os.environ, LC_ALL="ru_RU.CP1251", PYTHONUTF8="0")
            r = subprocess.run([sys.executable, str(SCRIPTS / "package_class.py"), str(ws)], env=env,
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertNotIn("UnicodeDecodeError", r.stderr, r.stdout + r.stderr)
            combined = (ws / "deliver" / "cards.md").read_text(encoding="utf-8")
        self.assertIn("Иван café", combined)


class KeyHookEdges(unittest.TestCase):
    """The newest key wins, and a foreign byte in the env file never crashes the hook."""

    def run_hook(self, env_file, key):
        env = {k: v for k, v in os.environ.items() if k != "ELEVENLABS_API_KEY"}
        env.update({"CLAUDE_PLUGIN_OPTION_ELEVENLABS_API_KEY": key, "CLAUDE_ENV_FILE": str(env_file)})
        return subprocess.run([sys.executable, str(REPO / "hooks" / "export_elevenlabs_key.py")], env=env,
                              capture_output=True, text=True)

    def test_switching_back_to_an_earlier_key(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / "env"
            env_file.touch()
            for key in ("sk-a", "sk-b", "sk-a"):
                self.run_hook(env_file, key)
            exports = [l for l in env_file.read_text().splitlines() if l.startswith("export ELEVENLABS_API_KEY=")]
        self.assertEqual(exports[-1], "export ELEVENLABS_API_KEY='sk-a'")

    def test_non_utf8_bytes_in_the_env_file(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / "env"
            env_file.write_bytes(b"export OTHER='caf\xe9'\n")
            r = self.run_hook(env_file, "sk-a")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(env_file.read_bytes().endswith(b"export ELEVENLABS_API_KEY='sk-a'\n"))


class SubstackPaging(unittest.TestCase):
    """No archive request past the limit."""

    def run_substack(self, ws, calls):
        pages = {0: [{"slug": "one", "post_date": "2024-03-01", "canonical_url": "https://j.substack.com/p/one"},
                     {"slug": "two", "post_date": "2024-02-01", "canonical_url": "https://j.substack.com/p/two"}],
                 2: [{"slug": "three", "post_date": "2024-01-01", "canonical_url": "https://j.substack.com/p/three"}]}

        def get_json(url):
            calls.append(url)
            if "/archive" in url:
                return pages.get(int(re.search(r"offset=(\d+)", url).group(1)), [])
            slug = url.rsplit("/", 1)[-1]
            return {"title": slug, "body_html": long_html(), "canonical_url": f"https://j.substack.com/p/{slug}",
                    "audience": "everyone"}

        stack, _ = quiet()
        with stack, mock.patch.object(scrape, "get_json", side_effect=get_json), mock.patch.object(scrape.time, "sleep"):
            scrape.scrape_substack(ws, {"name": "Jane", "limit": 2}, "j.substack.com")

    def test_limit_reached_at_a_page_boundary(self):
        calls = []
        with tempfile.TemporaryDirectory() as td:
            self.run_substack(Path(td), calls)
        self.assertFalse(any("offset=2" in u for u in calls), calls)

    def test_rerun_already_at_the_limit(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            self.run_substack(ws, [])
            calls = []
            self.run_substack(ws, calls)
        self.assertEqual(calls, [])


class NonUtf8RawFile(unittest.TestCase):
    """A raw/ file that isn't UTF-8 (v0.3.1 on a Windows locale, or added by hand) doesn't stop the run."""

    def test_run_continues(self):
        feed = ('<rss><channel><item><title>t</title><link>https://b.com/1</link><description>'
                + "word " * 200 + '</description></item></channel></rss>').encode()
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "sources.json").write_text(json.dumps({"authors": [
                {"name": "Ann", "site": {"kind": "rss", "feed": "https://a.com/feed"}},
                {"name": "Bob", "site": {"kind": "rss", "feed": "https://b.com/feed"}}]}))
            (ws / "raw" / "ann").mkdir(parents=True)
            (ws / "raw" / "ann" / "old.md").write_bytes(b"---\ntitle: caf\xe9\nurl: https://a.com/old\n---\n\ncaf\xe9\n")
            stack, buf = quiet()
            with stack, mock.patch.object(scrape, "fetch_bytes", return_value=feed):
                scrape.main(ws)
            self.assertIn("https://a.com/old", scrape.urls_on_disk(ws / "raw" / "ann"))
            self.assertEqual(scrape.urls_on_disk(ws / "raw" / "bob"), {"https://b.com/1"}, buf.getvalue())


class FeedEncodingValueError(unittest.TestCase):
    """Issue #6: a feed whose declared encoding the XML parser rejects (Shift_JIS,
    EUC-KR, GB2312...) raises ValueError, not ET.ParseError. main() did not catch
    ValueError, so one such feed stopped every author listed after it."""

    def test_other_authors_still_run(self):
        good_feed = ('<rss><channel><item><title>t</title><link>https://b.com/1</link><description>'
                     + "word " * 200 + '</description></item></channel></rss>').encode()
        bad_feed = ('<?xml version="1.0" encoding="Shift_JIS"?><rss><channel><item><title>t</title>'
                    '<link>https://a.jp/1</link></item></channel></rss>').encode("shift_jis")
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "sources.json").write_text(json.dumps({"authors": [
                {"name": "Jp", "site": {"kind": "rss", "feed": "https://a.jp/feed"}},
                {"name": "Bob", "site": {"kind": "rss", "feed": "https://b.com/feed"}}]}))
            stack, buf = quiet()
            with stack, mock.patch.object(scrape, "fetch_bytes",
                                          side_effect=lambda u: bad_feed if "a.jp" in u else good_feed):
                scrape.main(ws)
            self.assertEqual(scrape.urls_on_disk(ws / "raw" / "bob"), {"https://b.com/1"}, buf.getvalue())
        self.assertIn("Jp: FAILED", buf.getvalue())


class SubstackSkipRecord(unittest.TestCase):
    """A resume does not fetch teasers and short posts again; a lower min_words does."""

    ARCHIVE = [{"slug": s, "post_date": "2024-01-01", "canonical_url": f"https://j.substack.com/p/{s}"}
               for s in ("long", "teaser", "short")]

    def run_once(self, ws, min_words=150):
        calls = []

        def get_json(url):
            calls.append(url)
            if "/archive" in url:
                return self.ARCHIVE if "offset=0" in url else []
            slug = url.rsplit("/", 1)[-1]
            body = {"long": long_html(), "teaser": "<p>" + "word " * 40 + "</p>", "short": "<p>tiny</p>"}[slug]
            return {"title": slug, "body_html": body, "canonical_url": f"https://j.substack.com/p/{slug}",
                    "audience": "only_paid" if slug == "teaser" else "everyone"}

        stack, buf = quiet()
        with stack, mock.patch.object(scrape, "get_json", side_effect=get_json), mock.patch.object(scrape.time, "sleep"):
            scrape.scrape_substack(ws, {"name": "Jane", "min_words": min_words}, "j.substack.com")
        return [u for u in calls if "/posts/" in u], buf.getvalue()

    def test_resume_skips_what_was_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            first, out1 = self.run_once(ws)
            second, out2 = self.run_once(ws)
            self.assertEqual(len(first), 3)
            self.assertIn("paywalled teaser (40 words)", out1)
            self.assertEqual(second, [])
            self.assertIn("2 skipped on an earlier run", out2)
            self.assertEqual([p.name for p in (ws / "raw" / "jane").glob("*.md")], ["2024-01-01-long.md"])

    def test_lower_min_words_fetches_them_again(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            self.run_once(ws)
            again, _ = self.run_once(ws, min_words=30)
            self.assertEqual(again, ["https://j.substack.com/api/v1/posts/teaser"])
            self.assertIn("https://j.substack.com/p/teaser", scrape.urls_on_disk(ws / "raw" / "jane"))


def resolves_to(*ips):
    """Patch DNS so every host resolves to the given addresses; no network is used."""
    return mock.patch.object(scrape.socket, "getaddrinfo",
                             return_value=[(2, 1, 6, "", (ip, 0)) for ip in ips])


class FetchGuard(unittest.TestCase):
    """Only http(s) on public addresses is fetched, redirects included, so a planted
    url can't make the scraper read localhost, the LAN or a cloud metadata service."""

    def blocked(self, url):
        with self.assertRaises(scrape.BlockedUrl) as ctx:
            scrape.check_url(url)
        return str(ctx.exception)

    def test_percent_encoded_authority_is_blocked(self):
        # urllib unquotes the authority before connecting, so this reaches 127.0.0.1:8080.
        for url in ("http://127.0.0.1%3A8080/secret", "http://localhost%2Eexample.com/"):
            with self.subTest(url=url):
                self.assertIn("percent-encoded", self.blocked(url))

    def test_unparseable_url_is_blocked_not_a_crash(self):
        self.assertIn("could not be parsed", self.blocked("http://[::1/"))

    def test_bad_port_is_blocked_not_a_crash(self):
        for url in ("http://example.com:abc/", "http://example.com:99999/"):
            with self.subTest(url=url):
                self.assertIn("port", self.blocked(url))

    def test_opener_checks_redirects(self):
        # Every other test calls check_url directly, so the redirect hook could be
        # dropped from the opener and they would all still pass.
        self.assertTrue(any(isinstance(h, scrape.CheckedRedirects) for h in scrape.OPENER.handlers))

    def test_non_http_schemes_are_blocked(self):
        for url in ("file:///etc/passwd", "ftp://example.com/x", "data:text/html,hi", "example.com/no-scheme"):
            with self.subTest(url=url):
                self.assertIn("only http and https", self.blocked(url))

    def test_local_and_private_addresses_are_blocked(self):
        for ip in ("127.0.0.1", "10.0.0.5", "172.16.3.4", "192.168.1.1", "169.254.169.254",
                   "0.0.0.0", "::1", "fd00::1", "fe80::1", "::ffff:127.0.0.1", "100.64.0.1"):
            with self.subTest(ip=ip), resolves_to(ip):
                self.assertIn("local or private address", self.blocked("http://innocent.example.com/"))

    def test_one_private_address_among_public_ones_is_blocked(self):
        with resolves_to("93.184.215.14", "127.0.0.1"):
            self.assertIn("127.0.0.1", self.blocked("https://example.com/"))

    def test_public_address_passes(self):
        with resolves_to("93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"):
            scrape.check_url("https://example.com/guide")

    def test_unresolvable_host_is_left_to_urlopen(self):
        with mock.patch.object(scrape.socket, "getaddrinfo", side_effect=scrape.socket.gaierror("nope")):
            scrape.check_url("https://no-such-host.invalid/")

    def test_redirect_to_a_private_address_is_blocked(self):
        handler = scrape.CheckedRedirects()
        req = scrape.urllib.request.Request("https://example.com/start")
        with resolves_to("169.254.169.254"), self.assertRaises(scrape.BlockedUrl):
            handler.redirect_request(req, None, 302, "Found", {}, "http://metadata.internal/latest/")

    def test_redirect_to_a_public_address_is_followed(self):
        handler = scrape.CheckedRedirects()
        req = scrape.urllib.request.Request("https://example.com/start")
        with resolves_to("93.184.215.14"):
            new = handler.redirect_request(req, None, 302, "Found", {}, "https://www.example.com/next")
        self.assertEqual(new.full_url, "https://www.example.com/next")

    def test_fetch_checks_before_opening(self):
        with resolves_to("127.0.0.1"), mock.patch.object(scrape.OPENER, "open") as opened:
            with self.assertRaises(scrape.BlockedUrl):
                scrape.fetch("http://localhost:8080/admin")
        opened.assert_not_called()

    def test_web_mode_names_a_blocked_page_and_keeps_going(self):
        with tempfile.TemporaryDirectory() as td:
            stack, buf = quiet()
            with stack, resolves_to("127.0.0.1"), mock.patch.object(scrape.time, "sleep"):
                scrape.scrape_pages(Path(td), ["http://localhost/secret", "file:///etc/hosts"])
        out = buf.getvalue()
        self.assertIn("not saved, blocked: localhost is a local or private address", out)
        self.assertIn("not saved, blocked: only http and https", out)


class DomainBlocklist(unittest.TestCase):
    """Domains the user blocks are never fetched, from sources.json or a blocklist file."""

    def setUp(self):
        self.addCleanup(scrape.BLOCKED_DOMAINS.clear)

    def test_parse_drops_comments_scheme_www_and_path(self):
        text = "# content farms\nexample.com\n  https://www.Spam.org/path  # trailing note\n\n"
        self.assertEqual(scrape.parse_blocklist(text), {"example.com", "spam.org"})

    def test_subdomains_are_blocked_but_lookalikes_are_not(self):
        scrape.BLOCKED_DOMAINS.update({"example.com"})
        with resolves_to("93.184.215.14"):
            for url in ("https://example.com/a", "https://blog.example.com/a", "https://EXAMPLE.com./a"):
                with self.subTest(url=url), self.assertRaises(scrape.BlockedUrl):
                    scrape.check_url(url)
            scrape.check_url("https://notexample.com/a")
            scrape.check_url("https://example.com.evil.net/a")

    def test_blocked_domain_is_refused_before_dns(self):
        scrape.BLOCKED_DOMAINS.update({"spam.org"})
        with mock.patch.object(scrape.socket, "getaddrinfo") as dns, self.assertRaises(scrape.BlockedUrl) as ctx:
            scrape.check_url("https://spam.org/")
        dns.assert_not_called()
        self.assertIn("spam.org is on the blocklist", str(ctx.exception))

    def test_load_merges_sources_json_and_the_file(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "blocklist.txt"
            f.write_text("from-file.com\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"CLAUDEMY_BLOCKLIST": str(f)}):
                got = scrape.load_blocklist({"blocklist": ["from-json.com"]})
        self.assertEqual(got, {"from-file.com", "from-json.com"})

    def test_missing_default_file_is_fine_but_a_named_missing_file_is_an_error(self):
        with tempfile.TemporaryDirectory() as td:
            env = {k: v for k, v in os.environ.items() if k != "CLAUDEMY_BLOCKLIST"}
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(scrape, "DEFAULT_BLOCKLIST", Path(td) / "absent.txt"):
                self.assertEqual(scrape.load_blocklist({}), set())
            with mock.patch.dict(os.environ, {"CLAUDEMY_BLOCKLIST": str(Path(td) / "absent.txt")}):
                with self.assertRaises(SystemExit):
                    scrape.load_blocklist({})

    def test_main_skips_blocked_pages_with_a_reason(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "sources.json").write_text(json.dumps(
                {"pages": ["https://spam.org/x"], "blocklist": ["spam.org"]}), encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if k != "CLAUDEMY_BLOCKLIST"}
            stack, buf = quiet()
            with stack, mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(scrape, "DEFAULT_BLOCKLIST", ws / "absent.txt"), \
                    mock.patch.object(scrape.time, "sleep"):
                scrape.main(ws)
        self.assertIn("not saved, blocked: spam.org is on the blocklist: https://spam.org/x", buf.getvalue())


class StampCardLines(unittest.TestCase):
    """stamp_card rewrites the time on the Listen line and touches nothing else.
    Its pattern ended in \\s*$ under re.M, so the match ran on through the newline
    and deleted the blank line under the Listen line on every render."""

    def stamp(self, card_text):
        with tempfile.TemporaryDirectory() as td:
            card = Path(td) / "card.md"
            card.write_text(card_text, encoding="utf-8")
            done = subprocess.CompletedProcess([], 0, stdout="273.12\n", stderr="")
            with mock.patch.object(render_audio.subprocess, "run", return_value=done):
                length = render_audio.stamp_card(card, Path(td) / "x.mp3")
            return length, card.read_text(encoding="utf-8")

    def test_blank_line_after_listen_line_is_kept(self):
        length, text = self.stamp("# Lesson 1. X\n\n**Listen:** x.mp3 (2 min)\n\n**The idea, in three lines**\n")
        self.assertEqual(length, "4:33")
        self.assertEqual(text, "# Lesson 1. X\n\n**Listen:** x.mp3 (4:33)\n\n**The idea, in three lines**\n")

    def test_parenthesised_next_line_is_not_eaten(self):
        # A Listen line with no time yet must not reach down and match the next line's parentheses.
        text = self.stamp("**Listen:** x.mp3\n(Recorded with two voices.)\n")[1]
        self.assertEqual(text, "**Listen:** x.mp3\n(Recorded with two voices.)\n")

    def test_restamp_replaces_the_old_time(self):
        text = self.stamp("**Listen:** x.mp3 (2:10)\n\n**Impact:** y\n")[1]
        self.assertEqual(text, "**Listen:** x.mp3 (4:33)\n\n**Impact:** y\n")


class RenderPreflight(unittest.TestCase):
    """main() names a missing ffprobe up front, and reads the script as UTF-8 under any locale."""

    def test_missing_ffprobe_exits_before_rendering(self):
        which = lambda tool: None if tool == "ffprobe" else "/usr/bin/" + tool
        with mock.patch.object(render_audio.shutil, "which", side_effect=which), \
                mock.patch.object(render_audio, "elevenlabs_parts") as paid:
            with self.assertRaises(SystemExit) as cm:
                render_audio.main("unused.txt", "unused.mp3")
        self.assertIn("ffprobe", str(cm.exception))
        paid.assert_not_called()

    def test_script_read_as_utf8_under_non_utf8_locale(self):
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "script.txt"
            script.write_text("A: So Иван said café pricing works.\nB: Right.\n", encoding="utf-8")
            code = ("import sys; from pathlib import Path; from unittest import mock; sys.path.insert(0, sys.argv[1]); "
                    "import render_audio as r; "
                    "mock.patch.object(r.shutil, 'which', return_value='/usr/bin/x').start(); "
                    "mock.patch.object(r, 'say_parts', return_value=[]).start(); "
                    "mock.patch.object(r, 'stitch').start(); "
                    "mock.patch.object(r, 'stamp_card', return_value='0:01').start(); "
                    "r.main(sys.argv[2], str(Path(sys.argv[2]).with_name('x.mp3')))")
            env = {k: v for k, v in os.environ.items() if k != "ELEVENLABS_API_KEY"}
            env.update(LC_ALL="ru_RU.CP1251", PYTHONUTF8="0")
            r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS), str(script)], env=env,
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("from 2 turns", r.stdout)


class ScrapeSourcesLocale(unittest.TestCase):
    """sources.json is read as UTF-8, so a non-Latin author name does not stop the scrape."""

    def test_non_utf8_locale(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "sources.json").write_text(json.dumps({"authors": [{"name": "Иван café"}]}, ensure_ascii=False),
                                             encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if k != "CLAUDEMY_BLOCKLIST"}
            env.update(LC_ALL="ru_RU.CP1251", PYTHONUTF8="0", HOME=td)
            r = subprocess.run([sys.executable, str(SCRIPTS / "scrape.py"), str(ws)], env=env,
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class StampCardLocale(unittest.TestCase):
    """stamp_card rewrites a UTF-8 card, so like combine_cards it must not use the locale encoding."""

    def test_non_utf8_locale(self):
        with tempfile.TemporaryDirectory() as td:
            card = Path(td) / "card.md"
            card.write_text("**Listen:** x.mp3 (2 min)\n\nИван café\n", encoding="utf-8")
            code = ("import subprocess, sys; from pathlib import Path; from unittest import mock; sys.path.insert(0, sys.argv[1]); "
                    "import render_audio; done = subprocess.CompletedProcess([], 0, stdout='273.12\\n', stderr=''); "
                    "mock.patch.object(render_audio.subprocess, 'run', return_value=done).start(); "
                    "render_audio.stamp_card(Path(sys.argv[2]), Path(sys.argv[2]).with_name('x.mp3'))")
            env = dict(os.environ, LC_ALL="ru_RU.CP1251", PYTHONUTF8="0")
            r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS), str(card)], env=env,
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            text = card.read_text(encoding="utf-8")
        self.assertEqual(text, "**Listen:** x.mp3 (4:33)\n\nИван café\n")


if __name__ == "__main__":
    unittest.main()
