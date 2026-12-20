"""Issue #752: Elo ranking tiles, change column and W/R/P bar (arena.js)."""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS = (ROOT / "web/js/arena.js").read_text(encoding="utf-8")
START = JS.index("function renderEloRanking(")
RENDERER = JS[START:JS.index("\nlet selectedTournamentId", START)]

HARNESS = r"""
const vm = require('node:vm');
class El {
  constructor(tag) { this.tag = tag; this.children = []; this.attrs = {}; this.dataset = {}; this.style = {}; this.className = ''; this._text = ''; this.classList = { add: c => { this.className += ' ' + c; } }; }
  set textContent(t) { this._text = String(t); this.children = []; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  append(...xs) { this.children.push(...xs); }
  appendChild(x) { this.children.push(x); return x; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
}
const hosts = {};
const document = { createElement: t => new El(t), createTextNode: t => { const e = new El('#text'); e.textContent = t; return e; } };
const ctx = vm.createContext({ document, $: id => (hosts[id] ||= new El('div')) });
vm.runInContext(process.argv[1], ctx);
const all = (n, f, out = []) => { if (f(n)) out.push(n); n.children.forEach(c => all(c, f, out)); return out; };
const out = {};
for (const [name, rows] of Object.entries(JSON.parse(process.argv[2]))) {
  vm.runInContext('renderEloRanking(' + JSON.stringify(name) + ',' + JSON.stringify(rows) + ',"PURE_AI")', ctx);
  const host = hosts[name];
  out[name] = {
    text: host.textContent,
    tiles: all(host, n => n.className === 'elo-ranking__tile').map(n => n.textContent),
    headers: all(host, n => n.tag === 'th').map(n => n.textContent),
    trends: all(host, n => n.className === 'elo-ranking__change').map(n => [n.dataset.trend || null, n.textContent]),
    bars: all(host, n => (n.className || '').startsWith('wdl-bar ') || n.className === 'wdl-bar').map(n => [n.attrs['aria-hidden'], n.children.map(c => c.style.width)]),
    srOnly: all(host, n => n.className === 'sr-only').map(n => n.textContent),
    legend: all(host, n => n.className === 'wdl-legend').map(n => n.textContent),
    region: all(host, n => n.className === 'elo-ranking__scroll').map(n => [n.tabIndex, n.attrs.role, n.attrs['aria-label']]),
  };
}
console.log(JSON.stringify(out));
"""


class EloRankingUiTests(unittest.TestCase):
    def render(self, cases):
        node = shutil.which("node")
        if not node:
            self.skipTest("node unavailable")
        result = subprocess.run([node, "-e", HARNESS, RENDERER, json.dumps(cases)],
                                capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_tiles_table_bar_and_reader_text(self):
        rows = [
            {"name": "Alpha", "elo": 1216, "elo_change": 16, "wins": 3, "draws": 1, "losses": 0, "games": 4},
            {"name": "Beta", "elo": 1190, "elo_change": 24, "wins": 1, "draws": 2, "losses": 1, "games": 4},
            {"name": "Gamma", "elo": 1150, "elo_change": -50, "wins": 0, "draws": 1, "losses": 3, "games": 4},
        ]
        out = self.render({"pure": rows})["pure"]
        self.assertEqual(out["tiles"][0], "LiderAlpha1216 Elo")
        self.assertEqual(out["tiles"][1], "Największy wzrostBeta+24 pkt od startu")
        # 12 player-games = 6 games, 4 draw entries = 2 drawn games.
        self.assertEqual(out["tiles"][2], "Remisy w lidze33%2 z 6 partii")
        self.assertEqual(out["headers"], ["#", "Model", "Elo", "Zmiana", "Partie", "Wygrane / remisy / porażki"])
        self.assertEqual(out["trends"], [["up", "▲ +16"], ["up", "▲ +24"], ["down", "▼ −50"]])
        self.assertEqual(out["bars"][0], ["true", ["75%", "25%", "0%"]])
        self.assertIn("3 wygrane, 1 remis, 0 porażek", out["srOnly"])
        self.assertIn("0 wygranych, 1 remis, 3 porażki", out["srOnly"])
        self.assertEqual(out["legend"], ["wygraneremisyporażki"])
        self.assertEqual(out["region"], [[0, "region", "Tabela rankingu Elo PURE_AI"]])

    def test_empty_and_missing_change_are_explicit(self):
        out = self.render({
            "empty": [],
            "old": [{"name": "Solo", "elo": 1200, "wins": 0, "draws": 0, "losses": 0, "games": 0}],
        })
        self.assertEqual(out["empty"]["text"], "Brak danych.")
        old = out["old"]
        self.assertEqual(old["tiles"][0], "LiderSolo1200 Elo · bez partii")
        self.assertEqual(old["tiles"][1], "Największy wzrost—Żaden model nie zyskał jeszcze punktów")
        self.assertEqual(old["tiles"][2], "Remisy w lidze—0 z 0 partii")
        self.assertEqual(old["trends"], [[None, "—"]])
        self.assertEqual(old["bars"][0][1], ["0%", "0%", "0%"])

    def test_ranking_uses_new_renderer_and_api_field(self):
        self.assertIn("renderEloRanking('pure-ranking',pure,'PURE_AI')", JS)
        self.assertIn("renderEloRanking('engine-ranking',engine,'AI_ENGINE')", JS)
        league = (ROOT / "league.py").read_text(encoding="utf-8")
        self.assertIn("elo_change=round(ratings[p['id']]-INITIAL_ELO)", league)


if __name__ == "__main__":
    unittest.main()
