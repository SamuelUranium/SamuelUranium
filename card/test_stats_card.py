import contextlib
import datetime as dt
import io
import unittest
import xml.dom.minidom

import stats_card as sc

NN = "\u202f"  # espace fine insécable


def ts(year, month, day):
    return int(dt.datetime(year, month, day, tzinfo=dt.timezone.utc).timestamp())


def week(stamp, added, deleted, commits):
    return {"w": stamp, "a": added, "d": deleted, "c": commits}


def author(login, *weeks):
    return {"author": {"login": login} if login else None, "total": sum(w["c"] for w in weeks), "weeks": list(weeks)}


class FakeAPI:
    """Imite GitHubAPI : une page GraphQL, puis stats/contributors (202 la première fois)."""

    def __init__(self, repos, contributors, busy_once=(), login="Me"):
        self.repos, self.contributors, self.busy, self.login = repos, contributors, set(busy_once), login

    def graphql(self, query, variables):
        nodes = [{"nameWithOwner": full,
                  "languages": {"edges": [{"size": s, "node": {"name": l}} for l, s in langs.items()]}}
                 for full, langs in self.repos]
        return {"viewer": {"login": self.login, "repositories": {
            "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}

    def rest(self, path):
        full = "/".join(path.split("/")[2:4])
        if full in self.busy:
            self.busy.discard(full)
            return 202, None
        return (200, self.contributors[full]) if full in self.contributors else (204, None)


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

    def test_neighbours_in_the_bar_always_follow_the_validated_order(self):
        # Orange (HTML) collé au jaune (JS) était illisible : les couleurs suivent la position.
        rows = sc.language_rows({"HTML": 600, "JavaScript": 500, "TypeScript": 300,
                                 "CLLE": 200, "RPGLE": 100, "Go": 1})
        self.assertEqual([r.color for r in rows[:5]], list(sc.PALETTE))

    def test_unknown_languages_get_distinct_free_colors(self):
        rows = sc.language_rows({"Go": 5, "Rust": 4, "Lua": 3, "Zig": 2, "Nim": 1})
        colors = [r.color for r in rows]
        self.assertEqual(len(set(colors)), 5)
        self.assertTrue(set(colors) <= set(sc.PALETTE))

    def test_no_language(self):
        self.assertEqual(sc.language_rows({}), [])


class Collect(unittest.TestCase):
    """Seuls MES commits et MES lignes comptent, dans mes repos comme dans ceux d'une organisation."""

    def setUp(self):
        personal = FakeAPI(
            repos=[("Me/app", {"TypeScript": 900, "CSS": 100}),
                   ("Me/Me", {"Markdown": 5}),                  # le repo de profil : exclu
                   ("Me/empty", {}),
                   ("Me/unlinked", {"Go": 50})],                # commits sans compte lié : pas les miens
            contributors={
                "Me/app": [author("me", week(ts(2026, 11, 2), 1000, 200, 30), week(ts(2026, 12, 7), 50, 10, 10)),
                           author("dependabot[bot]", week(ts(2026, 12, 7), 7000, 0, 3))],
                "Me/Me": [author("me", week(ts(2026, 12, 7), 999, 0, 1))],
                "Me/unlinked": [author(None, week(ts(2026, 12, 7), 400, 0, 4))],
            },
            busy_once={"Me/app"},
        )
        work = FakeAPI(
            repos=[("acme/erp", {"RPGLE": 300, "SQL": 100}),
                   ("Me/app", {"TypeScript": 900, "CSS": 100}),  # vu par les deux tokens : compté une fois
                   ("acme/not-mine", {"Java": 5000})],
            contributors={
                "acme/erp": [author("ME", week(ts(2026, 12, 14), 500, 100, 5)),
                             author("colleague", week(ts(2026, 12, 14), 90000, 0, 80))],
                "Me/app": personal.contributors["Me/app"],
                "acme/not-mine": [author("colleague", week(ts(2026, 12, 14), 10, 0, 1))],
            },
        )
        self.apis = [personal, work]

    def collect(self, apis=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            stats = sc.collect(apis or self.apis, dt.date(2026, 12, 21), sleep=lambda s: None)
        return stats, out.getvalue()

    def test_counts_only_my_commits_and_lines(self):
        stats, _ = self.collect()
        self.assertEqual(stats.commits, 30 + 10 + 5)
        self.assertEqual(stats.lines, (1000 - 200) + (50 - 10) + (500 - 100))
        self.assertEqual(dict(stats.monthly)["2026-11"], 1200)
        self.assertEqual(dict(stats.monthly)["2026-12"], 60 + 600)
        self.assertEqual(len(stats.monthly), 12)

    def test_repos_and_languages_only_where_i_committed(self):
        stats, _ = self.collect()
        self.assertEqual(stats.repos, 2)
        self.assertEqual(stats.languages, {"TypeScript": 900, "CSS": 100, "RPGLE": 300, "SQL": 100})

    def test_logs_never_name_a_repo_or_an_owner(self):
        _, log = self.collect()
        for secret in ("app", "erp", "acme", "unlinked", "not-mine", "empty"):
            self.assertNotIn(secret, log)

    def test_gives_up_when_github_keeps_computing(self):
        api = FakeAPI(repos=[("acme/erp", {})], contributors={})
        api.rest = lambda path: (202, None)
        with self.assertRaises(sc.ApiError) as ctx:
            sc.collect([api], dt.date(2026, 12, 21), sleep=lambda s: None)
        self.assertNotIn("erp", str(ctx.exception))
        self.assertNotIn("acme", str(ctx.exception))

    def test_tokens_must_belong_to_the_same_account(self):
        with self.assertRaises(sc.ApiError):
            self.collect([self.apis[0], FakeAPI(repos=[], contributors={}, login="someone-else")])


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
