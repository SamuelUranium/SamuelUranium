import contextlib
import datetime as dt
import io
import unittest
import xml.dom.minidom

import stats_card as sc

NN = "\u202f"  # espace fine insécable


def ts(year, month, day):
    return int(dt.datetime(year, month, day, tzinfo=dt.timezone.utc).timestamp())


class FakeAPI:
    """Imite GitHubAPI : une page GraphQL, puis code_frequency (202 la première fois)."""

    def __init__(self, repos, weeks, busy_once=()):
        self.repos, self.weeks, self.busy = repos, weeks, set(busy_once)

    def graphql(self, query, variables):
        nodes = [{
            "nameWithOwner": f"me/{name}",
            "name": name,
            "languages": {"edges": [{"size": s, "node": {"name": l}} for l, s in langs.items()]},
            "defaultBranchRef": {"target": {"history": {"totalCount": commits}}} if commits is not None else None,
        } for name, commits, langs in self.repos]
        return {"viewer": {"login": "me", "repositories": {
            "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}

    def rest(self, path):
        name = path.split("/")[3]
        if name in self.busy:
            self.busy.discard(name)
            return 202, None
        return (200, self.weeks[name]) if name in self.weeks else (204, None)


class Formatting(unittest.TestCase):
    def test_compact(self):
        self.assertEqual(sc.compact(657), "657")
        self.assertEqual(sc.compact(5000), f"5{NN}k")
        self.assertEqual(sc.compact(5234), f"5,2{NN}k")
        self.assertEqual(sc.compact(9960), f"10{NN}k")
        self.assertEqual(sc.compact(222_727), f"223{NN}k")
        self.assertEqual(sc.compact(999_600), f"1{NN}M")
        self.assertEqual(sc.compact(1_172_954), f"1,2{NN}M")

    def test_grouped(self):
        self.assertEqual(sc.grouped(222_727), f"222{NN}727")
        self.assertEqual(sc.grouped(42), "42")

    def test_percent(self):
        self.assertEqual(sc.percent(63.44), f"63,4{NN}%")
        self.assertEqual(sc.percent(0.04), f"<0,1{NN}%")


class Months(unittest.TestCase):
    def test_last_months_spans_year_boundary(self):
        keys = sc.last_months(dt.date(2026, 2, 10), 12)
        self.assertEqual(len(keys), 12)
        self.assertEqual(keys[0], "2025-03")
        self.assertEqual(keys[-1], "2026-02")


class Languages(unittest.TestCase):
    def test_top_five_then_autres(self):
        langs = {"HTML": 600, "TypeScript": 250, "JavaScript": 60, "Shell": 20, "CSS": 17, "Python": 3, "RPGLE": 1}
        rows = sc.language_rows(langs)
        self.assertEqual([r.name for r in rows], ["HTML", "TypeScript", "JavaScript", "Shell", "CSS", "Autres"])
        self.assertAlmostEqual(sum(r.share for r in rows), 100.0)
        self.assertEqual(rows[-1].color, sc.OTHER_COLOR)

    def test_color_follows_language_not_rank(self):
        a = {r.name: r.color for r in sc.language_rows({"HTML": 10, "TypeScript": 5})}
        b = {r.name: r.color for r in sc.language_rows({"TypeScript": 10, "HTML": 5})}
        self.assertEqual(a, b)

    def test_unknown_languages_get_distinct_free_colors(self):
        rows = sc.language_rows({"Go": 5, "Rust": 4, "Lua": 3, "Zig": 2, "Nim": 1})
        colors = [r.color for r in rows]
        self.assertEqual(len(set(colors)), 5)
        self.assertTrue(set(colors) <= set(sc.PALETTE))

    def test_no_language(self):
        self.assertEqual(sc.language_rows({}), [])


class Collect(unittest.TestCase):
    def setUp(self):
        self.api = FakeAPI(
            repos=[("app", 40, {"TypeScript": 900, "CSS": 100}),
                   ("me", 7, {"Markdown": 5}),          # le repo de profil : exclu
                   ("empty", None, {})],
            weeks={"app": [[ts(2026, 11, 2), 1000, -200], [ts(2026, 12, 7), 50, -10]],
                   "me": [[ts(2026, 12, 7), 999, 0]]},
            busy_once={"app"},
        )

    def collect(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            stats = sc.collect(self.api, dt.date(2026, 12, 21), sleep=lambda s: None)
        return stats, out.getvalue()

    def test_aggregates(self):
        stats, _ = self.collect()
        self.assertEqual(stats.repos, 2)
        self.assertEqual(stats.commits, 40)
        self.assertEqual(stats.lines, 1000 - 200 + 50 - 10)
        self.assertEqual(stats.languages, {"TypeScript": 900, "CSS": 100})
        self.assertEqual(dict(stats.monthly)["2026-11"], 1200)
        self.assertEqual(dict(stats.monthly)["2026-12"], 60)
        self.assertEqual(len(stats.monthly), 12)

    def test_logs_never_name_a_repo(self):
        _, log = self.collect()
        self.assertNotIn("app", log)
        self.assertNotIn("empty", log)

    def test_gives_up_when_github_keeps_computing(self):
        api = FakeAPI(repos=[("app", 1, {})], weeks={})
        api.rest = lambda path: (202, None)
        with self.assertRaises(sc.ApiError) as ctx:
            sc.collect(api, dt.date(2026, 12, 21), sleep=lambda s: None)
        self.assertNotIn("app", str(ctx.exception))


class Render(unittest.TestCase):
    def stats(self, **kw):
        base = dict(lines=222_727, commits=642, repos=11,
                    languages={"HTML": 6000, "TypeScript": 2400, "C<script>": 5},
                    monthly=[(f"2026-{m:02d}", m * 1000) for m in range(1, 13)])
        base.update(kw)
        return sc.Stats(**base)

    def test_valid_svg_with_escaped_names(self):
        svg = sc.render(self.stats(), dt.date(2026, 12, 21))
        xml.dom.minidom.parseString(svg)
        self.assertIn(f"222{NN}727", svg)
        self.assertIn("C&lt;script&gt;", svg)
        self.assertIn("21/12/2026", svg)

    def test_empty_account_still_renders(self):
        svg = sc.render(self.stats(lines=0, commits=0, repos=0, languages={},
                                   monthly=[(f"2026-{m:02d}", 0) for m in range(1, 13)]),
                        dt.date(2026, 12, 21))
        xml.dom.minidom.parseString(svg)


if __name__ == "__main__":
    unittest.main()
