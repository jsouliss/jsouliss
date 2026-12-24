"""Tests for htb_badge.py, which sits in the folder above this one.

Run from the repository root:

    python3 -m unittest discover -s .github/htb-badge/tests -v

The JSON files in fixtures/ are real responses captured from the
endpoints the public Hack The Box profile page calls, trimmed to the
fields that matter plus a few the script must ignore.
"""

import contextlib
import copy
import dataclasses
import io
import json
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
sys.path.insert(0, str(HERE.parent))  # the folder that holds htb_badge.py

import htb_badge as hb  # noqa: E402  (path set up above)


def load(name):
    with open(FIXTURES / (name + ".json"), encoding="utf-8") as handle:
        return json.load(handle)


def real_stats():
    return hb.build_stats(load("profile"), load("experience"), load("prolab"))


class BuildStatsTests(unittest.TestCase):
    def test_reads_every_displayed_value_from_real_responses(self):
        self.assertEqual(
            real_stats(),
            hb.Stats(
                name="jsoul",
                level=50,
                title="Professional",
                grade="1",
                level_xp=1118,
                level_xp_needed=1319,
                total_xp=32320,
                hacker_rank="Hacker",
                user_owns=41,
                system_owns=36,
                pro_labs_completed=1,
            ),
        )

    def test_missing_field_is_reported_by_name(self):
        profile = load("profile")
        del profile["profile"]["user_owns"]
        with self.assertRaisesRegex(hb.BadgeError, r"profile\.user_owns"):
            hb.build_stats(profile, load("experience"), load("prolab"))

    def test_number_sent_as_text_is_rejected(self):
        experience = load("experience")
        experience["level"] = "50"
        with self.assertRaisesRegex(hb.BadgeError, r"experience\.level"):
            hb.build_stats(load("profile"), experience, load("prolab"))

    def test_boolean_is_not_accepted_as_a_number(self):
        profile = load("profile")
        profile["profile"]["system_owns"] = True
        with self.assertRaisesRegex(hb.BadgeError, r"profile\.system_owns"):
            hb.build_stats(profile, load("experience"), load("prolab"))

    def test_negative_count_is_rejected(self):
        profile = load("profile")
        profile["profile"]["user_owns"] = -1
        with self.assertRaisesRegex(hb.BadgeError, r"profile\.user_owns"):
            hb.build_stats(profile, load("experience"), load("prolab"))

    def test_empty_username_is_rejected(self):
        profile = load("profile")
        profile["profile"]["name"] = "   "
        with self.assertRaisesRegex(hb.BadgeError, r"profile\.name"):
            hb.build_stats(profile, load("experience"), load("prolab"))

    def test_error_page_shaped_payload_is_rejected(self):
        with self.assertRaisesRegex(hb.BadgeError, r"profile"):
            hb.build_stats({"message": "Not found"}, load("experience"), load("prolab"))

    def test_xp_needed_is_unknown_when_api_gives_no_next_level(self):
        experience = load("experience")
        experience["experienceUntilNextLevel"] = None
        stats = hb.build_stats(load("profile"), experience, load("prolab"))
        self.assertIsNone(stats.level_xp_needed)

    def test_grade_sent_as_a_number_is_shown_as_text(self):
        experience = load("experience")
        experience["levelGrade"] = 2
        stats = hb.build_stats(load("profile"), experience, load("prolab"))
        self.assertEqual(stats.grade, "2")

    def test_only_fully_completed_pro_labs_are_counted(self):
        prolab = load("prolab")
        labs = prolab["profile"]["prolabs"]
        partial = [lab for lab in labs if 0 < lab["completion_percentage"] < 100]
        self.assertTrue(partial, "fixture should contain a partly finished lab")
        done = copy.deepcopy(labs[0])
        done.update(name="Extra", completion_percentage=100)
        labs.append(done)
        stats = hb.build_stats(load("profile"), load("experience"), prolab)
        self.assertEqual(stats.pro_labs_completed, 2)


    def test_fractional_completion_percentage_is_accepted(self):
        prolab = load("prolab")
        prolab["profile"]["prolabs"][0]["completion_percentage"] = 99.5
        stats = hb.build_stats(load("profile"), load("experience"), prolab)
        self.assertEqual(stats.pro_labs_completed, 1)


class ProgressFractionTests(unittest.TestCase):
    def test_is_the_share_of_the_current_level_earned(self):
        self.assertAlmostEqual(hb.progress_fraction(1118, 1319), 1118 / 1319)

    def test_is_full_when_next_level_is_unknown(self):
        self.assertEqual(hb.progress_fraction(1118, None), 1.0)

    def test_is_full_when_nothing_is_needed(self):
        self.assertEqual(hb.progress_fraction(0, 0), 1.0)

    def test_never_exceeds_full(self):
        self.assertEqual(hb.progress_fraction(2000, 1319), 1.0)


SVG_NS = "{http://www.w3.org/2000/svg}"


def render(theme="dark", **changes):
    return hb.render_svg(dataclasses.replace(real_stats(), **changes), theme)


def parse(svg):
    return ElementTree.fromstring(svg)


def texts(svg):
    return ["".join(node.itertext()) for node in parse(svg).iter(SVG_NS + "text")]


def by_id(svg, element_id):
    return [node for node in parse(svg).iter() if node.get("id") == element_id]


class RenderTests(unittest.TestCase):
    def test_output_is_a_well_formed_svg_with_fixed_size(self):
        root = parse(render())
        self.assertEqual(root.tag, SVG_NS + "svg")
        self.assertEqual(root.get("viewBox"), "0 0 480 170")
        self.assertEqual((root.get("width"), root.get("height")), ("480", "170"))

    def test_shows_username_rank_grade_level_and_xp(self):
        shown = texts(render())
        for expected in ("jsoul", "Professional · Grade 1", "50", "1,118 / 1,319 XP"):
            self.assertIn(expected, shown)

    def test_shows_each_stat_above_its_label(self):
        shown = texts(render())
        for value, label in (
            ("41", "USER OWNS"),
            ("36", "SYSTEM OWNS"),
            ("1", "PRO LABS"),
            ("Hacker", "HACKER RANK"),
        ):
            self.assertEqual(shown[shown.index(label) - 1], value)

    def test_username_markup_is_shown_literally(self):
        hostile = '<b x="y">&amp;'  # short enough not to be shortened
        self.assertIn(hostile, texts(render(name=hostile)))

    def test_characters_xml_cannot_carry_are_dropped_from_username(self):
        svg = render(name="a\x00\x1b\ud800b")
        self.assertIn("ab", texts(svg))
        svg.encode("utf-8")  # must be writable to disk

    def test_long_username_is_shortened_on_the_card_only(self):
        long_name = "a" * 40
        svg = render(name=long_name)
        self.assertIn("a" * 17 + "…", texts(svg))
        self.assertIn(long_name, parse(svg).find(SVG_NS + "title").text)

    def test_same_stats_give_byte_identical_output(self):
        self.assertEqual(render(), render())

    def test_dark_and_light_themes_differ(self):
        self.assertNotEqual(render("dark"), render("light"))

    def test_unknown_theme_is_rejected(self):
        with self.assertRaisesRegex(hb.BadgeError, "neon"):
            render("neon")

    def test_references_nothing_outside_the_file(self):
        svg = render()
        self.assertEqual(svg.count("http"), 1, "only the SVG namespace may be a URL")
        self.assertNotIn("href", svg)
        self.assertNotIn("<style", svg)
        self.assertNotIn("<script", svg)

    def test_progress_arc_length_matches_xp_fraction(self):
        (arc,) = by_id(render(), "xp-arc")
        drawn, circumference = (float(part) for part in arc.get("stroke-dasharray").split())
        self.assertAlmostEqual(drawn / circumference, 1118 / 1319, places=2)

    def test_no_progress_arc_at_zero_xp(self):
        self.assertEqual(by_id(render(level_xp=0), "xp-arc"), [])

    def test_shows_total_xp_when_next_level_is_unknown(self):
        shown = texts(render(level_xp_needed=None))
        self.assertIn("32,320 XP", shown)
        self.assertNotIn("1,118 / 1,319 XP", shown)

    def test_description_for_screen_readers_names_the_profile(self):
        root = parse(render())
        title = root.find(SVG_NS + "title")
        self.assertEqual(root.get("role"), "img")
        self.assertEqual(root.get("aria-labelledby"), title.get("id"))
        for expected in ("jsoul", "Hack The Box", "Professional", "level 50"):
            self.assertIn(expected, title.text)


def json_reply(payload, status=200):
    return (status, "application/json", json.dumps(payload).encode("utf-8"))


class FakeApi:
    """A local HTTP server that replays canned replies and records requests.

    routes maps a request path to a list of (status, content type, body)
    replies, served in order; the last one repeats.
    """

    def __init__(self, routes):
        self.requests = []
        recorded = self.requests
        pending = {path: list(replies) for path, replies in routes.items()}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                recorded.append((self.path, dict(self.headers)))
                replies = pending.get(self.path)
                if replies is None:
                    status, content_type, body = json_reply({"message": "Not found"}, 404)
                else:
                    status, content_type, body = replies.pop(0) if len(replies) > 1 else replies[0]
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = "http://127.0.0.1:%d" % self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def paths(self):
        return [path for path, _headers in self.requests]

    def close(self):
        self._server.shutdown()
        self._server.server_close()


class ApiTestCase(unittest.TestCase):
    """Runs against a FakeApi and never waits for real between retries."""

    def setUp(self):
        patcher = mock.patch.object(hb.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def serve(self, routes):
        api = FakeApi(routes)
        self.addCleanup(api.close)
        return api


class FetchJsonTests(ApiTestCase):
    def test_returns_the_parsed_json_object(self):
        api = self.serve({"/thing": [json_reply({"level": 50})]})
        self.assertEqual(hb.fetch_json(api.base_url + "/thing"), {"level": 50})

    def test_identifies_itself_and_asks_for_json(self):
        api = self.serve({"/thing": [json_reply({})]})
        hb.fetch_json(api.base_url + "/thing")
        headers = api.requests[0][1]
        self.assertTrue(headers["User-Agent"].startswith("htb-readme-badge/"))
        self.assertEqual(headers["Accept"], "application/json")

    def test_user_agent_names_the_repository_running_it(self):
        api = self.serve({"/thing": [json_reply({})]})
        with mock.patch.dict(hb.os.environ, {"GITHUB_REPOSITORY": "octo/readme"}):
            hb.fetch_json(api.base_url + "/thing")
        self.assertIn("https://github.com/octo/readme", api.requests[0][1]["User-Agent"])

    def test_retries_after_server_errors_then_succeeds(self):
        busy = json_reply({"message": "busy"}, 503)
        api = self.serve({"/thing": [busy, busy, json_reply({"ok": 1})]})
        self.assertEqual(hb.fetch_json(api.base_url + "/thing"), {"ok": 1})
        self.assertEqual(len(api.requests), 3)
        self.assertEqual(self.sleep.call_count, 2)

    def test_retries_when_rate_limited(self):
        api = self.serve({"/thing": [json_reply({}, 429), json_reply({"ok": 1})]})
        self.assertEqual(hb.fetch_json(api.base_url + "/thing"), {"ok": 1})

    def test_gives_up_after_three_server_errors(self):
        api = self.serve({"/thing": [json_reply({}, 503)]})
        with self.assertRaisesRegex(hb.BadgeError, "503"):
            hb.fetch_json(api.base_url + "/thing")
        self.assertEqual(len(api.requests), 3)

    def test_refusals_are_not_retried(self):
        for status in (403, 404):
            with self.subTest(status=status):
                api = self.serve({"/thing": [json_reply({}, status)]})
                with self.assertRaisesRegex(hb.BadgeError, str(status)):
                    hb.fetch_json(api.base_url + "/thing")
                self.assertEqual(len(api.requests), 1)

    def test_error_replies_are_closed(self):
        # An unclosed HTTPError leaks its connection; Python 3.14 warns about it.
        for status in (403, 503):
            with self.subTest(status=status):
                raised = []  # kept alive, so garbage collection cannot close them for us

                def refuse(request, timeout, status=status):
                    error = hb.urllib.error.HTTPError(request.full_url, status, "refused", {}, io.BytesIO(b"{}"))
                    raised.append(error)
                    raise error

                with mock.patch.object(hb.urllib.request, "urlopen", refuse):
                    with self.assertRaises(hb.BadgeError):
                        hb.fetch_json("https://example.invalid/thing")
                self.assertTrue(raised)
                self.assertEqual([error.fp.closed for error in raised], [True] * len(raised))

    def test_html_where_json_was_expected_is_an_error(self):
        page = (200, "text/html", b"<html><title>Just a moment...</title></html>")
        api = self.serve({"/thing": [page]})
        with self.assertRaisesRegex(hb.BadgeError, "not JSON"):
            hb.fetch_json(api.base_url + "/thing")

    def test_json_that_is_not_an_object_is_an_error(self):
        api = self.serve({"/thing": [json_reply([1, 2, 3])]})
        with self.assertRaisesRegex(hb.BadgeError, "JSON object"):
            hb.fetch_json(api.base_url + "/thing")

    def test_oversized_reply_is_an_error(self):
        api = self.serve({"/thing": [json_reply({"padding": "x" * 200})]})
        with mock.patch.object(hb, "MAX_RESPONSE_BYTES", 100):
            with self.assertRaisesRegex(hb.BadgeError, "larger than"):
                hb.fetch_json(api.base_url + "/thing")

    def test_unreachable_host_is_an_error_after_retries(self):
        with socket.socket() as placeholder:
            placeholder.bind(("127.0.0.1", 0))
            closed_port = placeholder.getsockname()[1]
        with self.assertRaisesRegex(hb.BadgeError, "after 3 attempts"):
            hb.fetch_json("http://127.0.0.1:%d/thing" % closed_port)
        self.assertEqual(self.sleep.call_count, 2)

    def test_only_web_addresses_are_fetched(self):
        with self.assertRaisesRegex(hb.BadgeError, "http"):
            hb.fetch_json("file:///etc/hostname")


USER_ID = 859671
ACCOUNT_ID = "9b1ed1b0-b825-4834-908a-b9aa8253a8d6"
PROFILE_PATH = "/api/v4/profile/%d" % USER_ID
EXPERIENCE_PATH = "/api/experience/v1/account/%s" % ACCOUNT_ID
PROLAB_PATH = "/api/v4/profile/progress/prolab/%d" % USER_ID


def real_routes():
    return {
        PROFILE_PATH: [json_reply(load("profile"))],
        EXPERIENCE_PATH: [json_reply(load("experience"))],
        PROLAB_PATH: [json_reply(load("prolab"))],
    }


class CollectTests(unittest.TestCase):
    def test_asks_the_live_api_for_profile_then_experience_then_pro_labs(self):
        replies = {
            "https://labs.hackthebox.com" + PROFILE_PATH: load("profile"),
            "https://labs.hackthebox.com" + EXPERIENCE_PATH: load("experience"),
            "https://labs.hackthebox.com" + PROLAB_PATH: load("prolab"),
        }
        asked = []

        def get_json(url):
            asked.append(url)
            return replies[url]

        self.assertEqual(hb.collect(USER_ID, get_json), real_stats())
        self.assertEqual(asked, list(replies))


class MainTests(ApiTestCase):
    def run_main(self, api, out_dir, *extra):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
            code = hb.main(
                ["--user-id", str(USER_ID), "--out-dir", str(out_dir), "--api-base", api.base_url, *extra]
            )
        return code, errors.getvalue()

    def temp_dir(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return Path(folder.name)

    def test_writes_one_card_per_theme_from_the_api(self):
        out_dir = self.temp_dir() / "assets"  # does not exist yet
        code, _errors = self.run_main(self.serve(real_routes()), out_dir)
        self.assertEqual(code, 0)
        self.assertEqual(
            sorted(path.name for path in out_dir.iterdir()),
            ["htb-badge-dark.svg", "htb-badge-light.svg"],
        )
        for theme in ("dark", "light"):
            written = (out_dir / ("htb-badge-%s.svg" % theme)).read_text(encoding="utf-8")
            self.assertEqual(written, hb.render_svg(real_stats(), theme))

    def test_api_failure_leaves_existing_cards_untouched(self):
        out_dir = self.temp_dir()
        for theme in ("dark", "light"):
            (out_dir / ("htb-badge-%s.svg" % theme)).write_text("previous " + theme, encoding="utf-8")
        routes = real_routes()
        routes[EXPERIENCE_PATH] = [json_reply({"message": "Server Error"}, 500)]

        code, errors = self.run_main(self.serve(routes), out_dir)

        self.assertEqual(code, 1)
        self.assertIn(EXPERIENCE_PATH, errors)
        self.assertIn("500", errors)
        self.assertEqual(
            {path.name: path.read_text(encoding="utf-8") for path in out_dir.iterdir()},
            {"htb-badge-dark.svg": "previous dark", "htb-badge-light.svg": "previous light"},
        )

    def test_changed_api_shape_leaves_existing_cards_untouched(self):
        out_dir = self.temp_dir()
        (out_dir / "htb-badge-dark.svg").write_text("previous", encoding="utf-8")
        routes = real_routes()
        routes[EXPERIENCE_PATH] = [json_reply({"lvl": 50})]

        code, errors = self.run_main(self.serve(routes), out_dir)

        self.assertEqual(code, 1)
        self.assertIn("experience.", errors)
        self.assertEqual([path.name for path in out_dir.iterdir()], ["htb-badge-dark.svg"])
        self.assertEqual((out_dir / "htb-badge-dark.svg").read_text(encoding="utf-8"), "previous")

    def test_user_id_must_be_a_positive_number(self):
        api = self.serve(real_routes())
        for bad in ("0", "-5", "jsoul"):
            with self.subTest(user_id=bad), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    hb.main(["--user-id", bad, "--out-dir", str(self.temp_dir()), "--api-base", api.base_url])
        self.assertEqual(api.requests, [])


class AccountIdTests(unittest.TestCase):
    def test_reads_account_id_from_real_profile(self):
        self.assertEqual(
            hb.account_id_from_profile(load("profile")),
            "9b1ed1b0-b825-4834-908a-b9aa8253a8d6",
        )

    def test_rejects_value_that_is_not_a_uuid(self):
        profile = load("profile")
        profile["profile"]["account_id"] = "../../v4/user/settings"
        with self.assertRaisesRegex(hb.BadgeError, r"profile\.account_id"):
            hb.account_id_from_profile(profile)


if __name__ == "__main__":
    unittest.main()
