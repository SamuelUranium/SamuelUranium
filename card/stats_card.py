"""Carte de stats de code pour le profil GitHub de SamuelUranium.

Parcourt tous les repos accessibles (les miens et ceux de mes organisations,
publics et privés, forks exclus) et ne compte que MES commits et MES lignes,
d'après les stats par contributeur de GitHub. La carte ne contient que des
agrégats. Aucun nom de repo ni d'organisation n'apparaît, ni dans la carte ni
dans les logs : les logs d'Actions d'un repo public sont publics.

Usage : STATS_TOKEN=<token perso> STATS_TOKEN_ORG=<token organisation> \\
        python card/stats_card.py --out stats.svg
Un token fine-grained ne couvre qu'un propriétaire, d'où deux tokens (lecture seule).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from html import escape

API = "https://api.github.com"
NN = "\u202f"  # espace fine insécable, entre un nombre et son unité

# Thème « uranium » : fond vert très sombre, verre d'uranium en accent.
# Contrastes mesurés sur SURFACE : INK 15,8:1 · INK_2 7,0:1 · ACCENT 11,9:1.
SURFACE = "#0f1411"
INK = "#e9eee9"
INK_2 = "#97a29a"
HAIRLINE = "#232b26"
AXIS = "#3a443e"
ACCENT = "#a3e05a"

# Couleurs des langages, attribuées par position dans la barre (du plus gros au
# plus petit). Cet ordre est validé sur SURFACE : voisins distincts en vision
# normale et pour les daltoniens, contraste 3:1. Une couleur fixe par langage ne
# le garantissait pas : selon les parts, deux teintes proches se retrouvaient côte à côte.
PALETTE = ("#e24d8b", "#d28e05", "#338ced", "#00a888", "#9887ef")
OTHER_COLOR = "#5d6660"
NAMED_LANGUAGES = len(PALETTE)

MONTHS_FR = ("janv.", "févr.", "mars", "avr.", "mai", "juin",
             "juil.", "août", "sept.", "oct.", "nov.", "déc.")
FONT = "system-ui, -apple-system, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif"

REPOS_QUERY = """
query($cursor: String) {
  viewer {
    login
    repositories(first: 50, after: $cursor, isFork: false,
                 affiliations: [OWNER, ORGANIZATION_MEMBER, COLLABORATOR],
                 ownerAffiliations: [OWNER, ORGANIZATION_MEMBER, COLLABORATOR]) {
      pageInfo { hasNextPage endCursor }
      nodes {
        nameWithOwner
        languages(first: 50) { edges { size node { name } } }
      }
    }
  }
}
"""


class ApiError(RuntimeError):
    """Erreur d'API. Le message ne cite jamais de repo."""


# --------------------------------------------------------------------------- API

class GitHubAPI:
    def __init__(self, token: str):
        self.token = token

    def _call(self, method: str, url: str, body: dict | None = None):
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "uranium-stats-card",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                return response.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as err:
            return err.code, None

    def graphql(self, query: str, variables: dict) -> dict:
        status, payload = self._call("POST", f"{API}/graphql", {"query": query, "variables": variables})
        if status != 200 or not payload or payload.get("errors"):
            raise ApiError(f"requête GraphQL refusée (HTTP {status})")
        return payload["data"]

    def rest(self, path: str):
        return self._call("GET", f"{API}{path}")


# ----------------------------------------------------------------------- données

@dataclass
class Stats:
    lines: int                       # mes lignes ajoutées moins supprimées, depuis le début
    commits: int                     # mes commits sur les branches par défaut
    repos: int                       # repos où j'ai au moins un commit
    languages: dict[str, int]        # octets de code par langage (Linguist) de ces repos
    monthly: list[tuple[str, int]]   # ("AAAA-MM", mes lignes modifiées), du plus ancien au plus récent


@dataclass
class LanguageRow:
    name: str
    share: float                     # en %
    color: str


def fetch_repos(api) -> tuple[str, list[dict]]:
    repos, cursor = [], None
    while True:
        viewer = api.graphql(REPOS_QUERY, {"cursor": cursor})["viewer"]
        page = viewer["repositories"]
        repos += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return viewer["login"], repos
        cursor = page["pageInfo"]["endCursor"]


def fetch_contributors(api, full_names: list[str], sleep, attempts: int = 12, delay: float = 5) -> dict[str, list]:
    """Stats hebdo par contributeur ({w, a, d, c}) de chaque repo.

    GitHub répond 202 tant qu'il calcule : on réessaie. On échoue plutôt que de
    publier des chiffres incomplets ; l'ancienne carte reste alors en place.
    """
    stats, pending = {}, list(full_names)
    for _ in range(attempts):
        busy = []
        for name in pending:
            status, data = api.rest(f"/repos/{name}/stats/contributors")
            if status == 202:
                busy.append(name)
            elif status == 200:
                stats[name] = data if isinstance(data, list) else []
            elif status in (204, 422):   # repo vide, ou trop gros pour ces stats
                stats[name] = []
            else:
                raise ApiError(f"stats de code refusées (HTTP {status})")
        pending = busy
        if not pending:
            return stats
        sleep(delay)
    raise ApiError(f"GitHub calcule encore les stats de {len(pending)} repo(s), réessayer plus tard")


def last_months(today: dt.date, count: int) -> list[str]:
    now = today.year * 12 + today.month - 1
    return [f"{i // 12}-{i % 12 + 1:02d}" for i in range(now - count + 1, now + 1)]


def collect(apis, today: dt.date, sleep=time.sleep) -> Stats:
    """Agrège mes contributions sur tous les repos visibles par au moins un token."""
    login, seen = None, {}                      # nameWithOwner -> (api qui le voit, repo)
    for api in apis:
        viewer, repos = fetch_repos(api)
        if login and viewer.lower() != login.lower():
            raise ApiError("les tokens ne sont pas ceux du même compte GitHub")
        login = viewer
        for repo in repos:
            seen.setdefault(repo["nameWithOwner"], (api, repo))
    seen.pop(next((k for k in seen if k.lower() == f"{login}/{login}".lower()), None), None)  # repo de profil

    contributors = {}
    for api in apis:
        contributors.update(fetch_contributors(api, [k for k, (a, _) in seen.items() if a is api], sleep))

    commits = lines = repos = 0
    languages, per_month = {}, {}
    for name, (_, repo) in seen.items():
        weeks = [w for c in contributors.get(name, [])
                 if ((c.get("author") or {}).get("login") or "").lower() == login.lower()
                 for w in c["weeks"]]
        mine = sum(w["c"] for w in weeks)
        if not mine:
            continue
        repos += 1
        commits += mine
        for w in weeks:
            lines += w["a"] - w["d"]
            if w["a"] or w["d"]:
                month = dt.datetime.fromtimestamp(w["w"], dt.timezone.utc).strftime("%Y-%m")
                per_month[month] = per_month.get(month, 0) + w["a"] + w["d"]
        for edge in repo["languages"]["edges"]:
            languages[edge["node"]["name"]] = languages.get(edge["node"]["name"], 0) + edge["size"]

    stats = Stats(lines=lines, commits=commits, repos=repos, languages=languages,
                  monthly=[(m, per_month.get(m, 0)) for m in last_months(today, 12)])
    print(f"Carte : {stats.repos} repos avec mes commits sur {len(seen)} examinés, "
          f"{stats.commits} commits, {stats.lines} lignes, {len(stats.languages)} langages.")
    return stats


def language_rows(languages: dict[str, int]) -> list[LanguageRow]:
    total = sum(languages.values())
    if not total:
        return []
    ranked = sorted(languages.items(), key=lambda kv: (-kv[1], kv[0]))
    named = ranked if len(ranked) <= NAMED_LANGUAGES else ranked[:NAMED_LANGUAGES]
    rows = [LanguageRow(name, size / total * 100, PALETTE[i]) for i, (name, size) in enumerate(named)]
    rest = sum(size for _, size in ranked[len(named):])
    if rest:
        rows.append(LanguageRow("Autres", rest / total * 100, OTHER_COLOR))
    return rows


# ------------------------------------------------------------------- formatage

def compact(n: int) -> str:
    if abs(n) < 1000:
        return str(n)
    value, unit = n / 1000, "k"
    if abs(value) >= 999.5:
        value, unit = n / 1_000_000, "M"
    text = f"{value:.1f}" if abs(value) < 9.95 else f"{value:.0f}"
    return text.replace(".", ",").removesuffix(",0") + NN + unit


def grouped(n: int) -> str:
    return f"{n:,}".replace(",", NN)


def percent(value: float) -> str:
    return f"<0,1{NN}%" if 0 < value < 0.05 else f"{value:.1f}".replace(".", ",") + f"{NN}%"


def nice_ceiling(value: float) -> float:
    magnitude = 10 ** math.floor(math.log10(value))
    for step in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if step * magnitude >= value:
            return step * magnitude
    return 10 * magnitude


# ----------------------------------------------------------------------- rendu

W, H = 900, 496
PAD = 32

CSS = """
.glow { animation: glow 3.2s ease-in-out infinite alternate; }
@keyframes glow { from { opacity: .35; } to { opacity: .95; } }
.rise { animation: rise .7s cubic-bezier(.2,.7,.2,1) both; }
@keyframes rise { from { opacity: 0; transform: translateY(6px); } }
.reveal { transform-box: fill-box; transform-origin: left; animation: reveal 1.1s .25s cubic-bezier(.3,.7,.2,1) both; }
@keyframes reveal { from { transform: scaleX(0); } }
.draw { stroke-dasharray: 1; stroke-dashoffset: 1; animation: draw 1.8s .4s cubic-bezier(.3,.7,.2,1) forwards; }
@keyframes draw { to { stroke-dashoffset: 0; } }
.wash { opacity: 0; animation: show .9s 1.3s ease-out forwards; }
.late { opacity: 0; animation: show .5s 1.9s ease-out forwards; }
@keyframes show { to { opacity: 1; } }
.num { font-variant-numeric: tabular-nums; }
@media (prefers-reduced-motion: reduce) {
  .glow, .rise, .reveal, .draw, .wash, .late { animation: none; }
  .draw { stroke-dashoffset: 0; }
  .wash, .late { opacity: 1; }
}
"""


def _text(x, y, content, size=12, fill=INK_2, weight=None, anchor=None, cls=None, style=None) -> str:
    attrs = [f'x="{x:.1f}"', f'y="{y:.1f}"', f'font-size="{size}"', f'fill="{fill}"']
    if weight:
        attrs.append(f'font-weight="{weight}"')
    if anchor:
        attrs.append(f'text-anchor="{anchor}"')
    if cls:
        attrs.append(f'class="{cls}"')
    if style:
        attrs.append(f'style="{style}"')
    return f'<text {" ".join(attrs)}>{escape(str(content))}</text>'


def _header(today: dt.date) -> str:
    return "".join([
        f'<circle class="glow" cx="{PAD + 24}" cy="52" r="26" fill="{ACCENT}" fill-opacity=".22" filter="url(#blur)"/>',
        f'<rect x="{PAD}" y="28" width="48" height="48" rx="10" fill="{ACCENT}" fill-opacity=".08" '
        f'stroke="{ACCENT}" stroke-opacity=".55"/>',
        _text(PAD + 6, 41, "92", size=9),
        _text(PAD + 24, 63, "U", size=22, fill=ACCENT, weight=700, anchor="middle"),
        _text(PAD + 64, 48, "SamuelUranium", size=17, fill=INK, weight=600),
        _text(PAD + 64, 68, "Stats de code · repos perso et d'organisation, privés inclus · forks exclus"),
        _text(W - PAD, 48, f"Mis à jour le {today:%d/%m/%Y}", anchor="end"),
        f'<line x1="{PAD}" y1="100" x2="{W - PAD}" y2="100" stroke="{HAIRLINE}"/>',
    ])


def _figures(stats: Stats) -> str:
    parts = [
        _text(PAD, 132, "Lignes de code"),
        _text(PAD - 2, 188, grouped(stats.lines), size=56, fill=INK, weight=600),
    ]
    col_w, gap, y = 388, 12, 212
    tile_w = (col_w - 2 * gap) / 3
    tiles = (("Commits", compact(stats.commits)), ("Repos", compact(stats.repos)),
             ("Langages", compact(len(stats.languages))))
    for i, (label, value) in enumerate(tiles):
        x = PAD + i * (tile_w + gap)
        parts.append(
            f'<g class="rise" style="animation-delay:{.15 + i * .08:.2f}s">'
            f'<rect x="{x:.1f}" y="{y}" width="{tile_w:.1f}" height="72" rx="10" fill="#ffffff" '
            f'fill-opacity=".03" stroke="#ffffff" stroke-opacity=".08"/>'
            + _text(x + 14, y + 26, label)
            + _text(x + 14, y + 56, value, size=24, fill=INK, weight=600)
            + "</g>")
    return "".join(parts)


def _languages(stats: Stats) -> str:
    x0, x1 = 468, W - PAD
    rows = language_rows(stats.languages)
    parts = [f'<line x1="440" y1="120" x2="440" y2="284" stroke="{HAIRLINE}"/>',
             _text(x0, 132, "Langages")]
    if not rows:
        parts.append(_text(x0, 170, "Aucun code pour l'instant"))
        return "".join(parts)

    # Barre segmentée fine : une part par langage, 2px de fond entre les parts.
    bar_y, bar_h, gap = 150, 8, 2
    usable = (x1 - x0) - gap * (len(rows) - 1)
    segments, x = [], x0
    for row in rows:
        width = max(1.5, usable * row.share / 100)
        segments.append(f'<rect x="{x:.2f}" y="{bar_y}" width="{width:.2f}" height="{bar_h}" fill="{row.color}"/>')
        x += width + gap
    parts.append(f'<clipPath id="bar"><rect x="{x0}" y="{bar_y}" width="{x1 - x0}" height="{bar_h}" rx="4"/></clipPath>'
                 f'<g clip-path="url(#bar)"><g class="reveal">{"".join(segments)}</g></g>')

    # Légende sur deux colonnes, remplies de haut en bas.
    col_w, col_gap, per_col = 188, 24, 3
    for i, row in enumerate(rows):
        cx = x0 + (i // per_col) * (col_w + col_gap)
        cy = 196 + (i % per_col) * 34
        parts.append(
            f'<g class="rise" style="animation-delay:{.3 + i * .06:.2f}s">'
            f'<rect x="{cx}" y="{cy - 10}" width="10" height="10" rx="3" fill="{row.color}"/>'
            + _text(cx + 18, cy, row.name, size=13, fill=INK)
            + _text(cx + col_w, cy, percent(row.share), size=13, anchor="end", cls="num")
            + "</g>")
    return "".join(parts)


def _month_label(key: str) -> str:
    year, month = int(key[:4]), int(key[5:])
    return f"{MONTHS_FR[month - 1]} {year}" if month == 1 else MONTHS_FR[month - 1]


def _activity(stats: Stats) -> str:
    left, right, top, bottom = PAD + 44, W - PAD, 384, 452
    parts = [f'<line x1="{PAD}" y1="312" x2="{W - PAD}" y2="312" stroke="{HAIRLINE}"/>',
             _text(PAD, 344, "Activité · lignes modifiées par mois"),
             _text(W - PAD, 344, "12 derniers mois", anchor="end")]

    values = [v for _, v in stats.monthly]
    peak = max(values, default=0)
    scale = nice_ceiling(peak) if peak else 1
    band = (right - left) / len(values)
    xs = [left + band * (i + .5) for i in range(len(values))]
    ys = [bottom - (bottom - top) * v / scale for v in values]

    # Échelle : trois repères, traits fins pleins.
    for frac in ((0, .5, 1) if peak else (0,)):
        y = bottom - (bottom - top) * frac
        parts.append(f'<line x1="{left - 4}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}" '
                     f'stroke="{AXIS if frac == 0 else HAIRLINE}"/>')
        parts.append(_text(left - 10, y + 4, compact(round(scale * frac)), size=11, anchor="end", cls="num"))

    # Courbe lissée sans dépassement : tangentes horizontales à chaque mois.
    path = f"M{xs[0]:.1f} {ys[0]:.1f}"
    for x0, y0, x1, y1 in zip(xs, ys, xs[1:], ys[1:]):
        mid = (x0 + x1) / 2
        path += f" C{mid:.1f} {y0:.1f} {mid:.1f} {y1:.1f} {x1:.1f} {y1:.1f}"
    parts.append(f'<path class="wash" d="{path} L{xs[-1]:.1f} {bottom} L{xs[0]:.1f} {bottom} Z" fill="url(#wash)"/>')
    parts.append(f'<path class="draw" pathLength="1" d="{path}" fill="none" stroke="{ACCENT}" '
                 f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>')

    # Étiquettes sélectives : le pic et le mois en cours.
    last = len(values) - 1
    marked = {last} | ({values.index(peak)} if peak else set())
    for i in sorted(marked):
        parts.append(f'<g class="late"><circle cx="{xs[i]:.1f}" cy="{ys[i]:.1f}" r="4.5" fill="{ACCENT}" '
                     f'stroke="{SURFACE}" stroke-width="2"/>')
        if values[i]:
            lx = min(max(xs[i], left + 20), right - 20)
            parts.append(_text(lx, ys[i] - 12, compact(values[i]), fill=INK, weight=600, anchor="middle"))
        parts.append("</g>")

    for i, (key, _) in enumerate(stats.monthly):
        current = i == last
        parts.append(_text(xs[i], bottom + 20, _month_label(key), size=11, anchor="middle",
                           fill=INK if current else INK_2, weight=600 if current else None))
    return "".join(parts)


def render(stats: Stats, today: dt.date) -> str:
    summary = (f"{grouped(stats.lines)} lignes de code, {stats.commits} commits, "
               f"{stats.repos} repos, {len(stats.languages)} langages")
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
        f'role="img" aria-label="{escape(summary)}" font-family="{FONT}">'
        f"<title>{escape(summary)}</title>"
        "<defs>"
        f"<style>{CSS}</style>"
        '<filter id="blur" x="-100%" y="-100%" width="300%" height="300%"><feGaussianBlur stdDeviation="10"/></filter>'
        f'<radialGradient id="halo" cx="6%" cy="10%" r="65%"><stop offset="0" stop-color="{ACCENT}" stop-opacity=".09"/>'
        f'<stop offset="1" stop-color="{ACCENT}" stop-opacity="0"/></radialGradient>'
        f'<linearGradient id="wash" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{ACCENT}" stop-opacity=".16"/>'
        f'<stop offset="1" stop-color="{ACCENT}" stop-opacity=".02"/></linearGradient>'
        "</defs>"
        f'<rect width="{W}" height="{H}" rx="16" fill="{SURFACE}"/>'
        f'<rect width="{W}" height="{H}" rx="16" fill="url(#halo)"/>'
        f'<rect x=".5" y=".5" width="{W - 1}" height="{H - 1}" rx="15.5" fill="none" stroke="#ffffff" stroke-opacity=".08"/>'
        + _header(today) + _figures(stats) + _languages(stats) + _activity(stats)
        + "</svg>\n"
    )


# ------------------------------------------------------------------------ main

def main() -> int:
    parser = argparse.ArgumentParser(description="Génère la carte de stats SVG.")
    parser.add_argument("--out", default="stats.svg")
    args = parser.parse_args()

    tokens = [os.environ.get(k) for k in ("STATS_TOKEN", "STATS_TOKEN_ORG")]
    if not any(tokens):
        print("STATS_TOKEN manquant.", file=sys.stderr)
        return 1
    today = dt.date.today()
    try:
        stats = collect([GitHubAPI(t) for t in tokens if t], today)
    except (ApiError, urllib.error.URLError, TimeoutError) as err:
        print(f"Échec : {err}", file=sys.stderr)
        return 1
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(render(stats, today))
    print(f"Écrit : {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
