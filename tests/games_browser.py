"""围棋前端交互测试。所有对局和分析均为拦截请求提供的测试数据。"""

import shutil
import subprocess
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def metadata(game_id: int, state: str) -> dict:
    return dict(id=game_id, black="黑方样本", white="白方样本", ended="2025-03-01T04:05:06Z",
                result="B+R", size=5, review=f"{game_id}.json", sgf=f"{game_id}.sgf", status=state)


def sample() -> dict:
    start = ["WB...", ".....", ".....", ".....", "....."]
    captured = [".B...", "B....", ".....", ".....", "....."]
    later = [*captured[:2], ".B...", *captured[3:]]
    last = [later[0], "B..W.", *later[2:]]
    moves = [dict(color=c, point=p, board=b, gtp=g) for c, p, b, g in (
        ("B", [0, 1], captured, "A4"), ("W", None, captured, "pass"),
        ("B", [1, 2], later, "B3"), ("W", [3, 1], last, "D4"), ("B", None, last, "pass"))]
    candidates = [dict(move="A4", blackWinrate=.53, visits=73, pv=["A4", "B3"]),
                  dict(move="pass", blackWinrate=.49, visits=9, pv=["pass", "C3"])]
    positions = [dict(blackWinrate=v, blackScoreLead=0, candidates=[]) if v is not None else None
                 for v in (.50, .45, .55, None, .65, .75)]
    positions[0]["candidates"] = candidates
    return dict(schemaVersion=1, size=5, initialBoard=start, moves=moves, positions=positions)


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass


class GamesBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        site = Path(temp.name)
        (site / "Games").mkdir()
        (site / "assets").symlink_to(ROOT / "assets", target_is_directory=True)
        subprocess.run(["typst", "compile", "--root", ".", "--features", "html", "--format", "html",
                        "--input", "page-path=Games", "content/Games/index.typ", str(site / "Games/index.html")],
                       cwd=ROOT, check=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=site))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}/Games/"
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 1200, "height": 860}, has_touch=True)
        self.addCleanup(self.page.close)
        self.errors = []
        self.page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        self.page.set_default_timeout(4000)
        self.index = dict(schemaVersion=1, playerId=519303, games=[metadata(501, "ready"), metadata(502, "pending")])
        self.game = sample()
        self.http_error = False
        self.page.route("https://**", lambda r: r.abort())
        self.page.route("**/Games/data/*", self.intercept)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def intercept(self, route):
        name = route.request.url.rsplit("/", 1)[-1]
        if self.http_error:
            route.fulfill(status=503, body="unavailable")
        elif name == "index.json":
            route.fulfill(json=self.index)
        elif name == "501.json":
            route.fulfill(json=self.game)
        elif name == "502.json":
            route.fulfill(json=dict(self.game, positions=None))
        else:
            route.abort()

    def test_list_history_and_deep_link(self):
        p = self.page
        p.goto(self.url)
        game = p.locator('a[href="#game/501/0"]')
        expect(game).to_contain_text("黑方样本")
        game.focus()
        game.press("Enter")
        p.get_by_role("heading", level=1).press("ArrowRight")
        self.assertTrue(p.url.endswith("#game/501/1"))
        expect(p.get_by_role("link", name="下载 SGF")).to_have_attribute("href", "/Games/data/501.sgf")
        p.go_back()
        expect(game).to_be_focused()
        p.go_forward()
        slider = p.get_by_role("slider", name="手数", exact=True)
        expect(slider).to_have_value("1")
        p.reload()
        expect(slider).to_have_value("1")
        p.get_by_role("link", name="返回棋谱目录").click()
        expect(game).to_be_visible()
        p.go_back()
        expect(slider).to_have_value("1")

    def test_board_capture_pass_and_controls(self):
        p = self.page
        p.goto(self.url + "#game/501/0")
        board = p.get_by_role("img", name="棋盘", exact=False)
        expect(board.locator('[data-stone="A5"]')).to_have_count(1)
        expect(board.locator('[data-candidate="A4"]')).to_have_count(1)
        expect(p.locator("#games-candidates")).to_contain_text("A4 → B3")
        expect(p.locator("#games-candidates")).to_contain_text("73")
        p.get_by_role("button", name="下一手", exact=True).click()
        expect(board.locator('[data-stone="A5"]')).to_have_count(0)
        expect(board.locator('[data-stone="A4"]')).to_have_count(1)
        expect(p.locator("#games-current")).to_contain_text("提 1 子")
        p.get_by_role("button", name="下一手", exact=True).click()
        expect(p.locator("#games-current")).to_contain_text("停一手")
        expect(board.locator("[data-last]")).to_have_count(0)
        p.get_by_role("button", name="终局", exact=True).click()
        expect(p.get_by_role("button", name="下一手", exact=True)).to_be_disabled()
        p.get_by_role("button", name="初始局面", exact=True).click()
        expect(p.get_by_role("button", name="上一手", exact=True)).to_be_disabled()
        slider = p.get_by_role("slider", name="手数", exact=True)
        slider.focus()
        slider.press("ArrowRight")
        expect(slider).to_have_value("1")

    def test_analysis_sync_gaps_mover_and_chart(self):
        p = self.page
        p.goto(self.url + "#game/501/2")
        rows = p.locator("#games-moves tbody tr")
        expect(rows.nth(1)).to_contain_text("−5.0")
        expect(rows.nth(1)).to_contain_text("失误")
        expect(rows.nth(2)).to_contain_text("−10.0")
        expect(rows.nth(2)).to_contain_text("严重失误")
        expect(rows.nth(4)).to_contain_text("待分析")
        rows.nth(3).locator("td").last.click()
        slider = p.get_by_role("slider", name="手数", exact=True)
        expect(slider).to_have_value("3")
        expect(p.locator("#games-eval")).to_contain_text("待分析")
        expect(p.locator("#games-curve path.series")).to_have_count(2)
        chart = p.get_by_role("slider", name="黑方胜率曲线")
        box = chart.bounding_box()
        chart.click(position={"x": box["width"] - 3, "y": box["height"] / 2})
        expect(slider).to_have_value("5")
        expect(rows.nth(5).locator("button")).to_have_attribute("aria-current", "step")
        chart.press("ArrowLeft")
        expect(slider).to_have_value("4")
        expect(p.locator("#games-eval")).to_contain_text("65.0%")

    def test_hover_does_not_change_position_or_fill_a_gap(self):
        p = self.page
        p.goto(self.url + "#game/501/0")
        chart = p.get_by_role("slider", name="黑方胜率曲线")
        chart.hover()
        cursor_x = p.locator("#games-curve .cursor").get_attribute("d")
        box = chart.bounding_box()
        chart.hover(position={"x": 38 + (box["width"] - 50) * 3 / 5, "y": 70})
        expect(p.locator("#games-chart-note")).to_contain_text("第 3 手 · 胜率待分析")
        expect(p.get_by_role("slider", name="手数", exact=True)).to_have_value("0")
        expect(p.locator("#games-curve .cursor")).to_have_attribute("d", cursor_x)
        chart.click(position={"x": 38 + (box["width"] - 50) * 3 / 5, "y": 70})
        expect(p.get_by_role("slider", name="手数", exact=True)).to_have_value("3")
        expect(p.locator("#games-curve .selected")).to_have_attribute("visibility", "hidden")
        expect(p.locator("#games-curve .cursor")).not_to_have_attribute("d", cursor_x)

    def test_mobile_routes_and_pending(self):
        p = self.page
        p.set_viewport_size({"width": 360, "height": 740})
        p.goto(self.url)
        p.locator('a[href="#game/502/0"]').tap()
        expect(p.locator("#games-eval")).to_contain_text("待分析")
        expect(p.locator("#games-curve path.series")).to_have_count(0)
        expect(p.locator("#games-candidates")).to_contain_text("待分析")
        p.get_by_role("button", name="下一手", exact=True).click()
        expect(p.get_by_role("slider", name="手数", exact=True)).to_have_value("1")
        p.get_by_role("link", name="返回棋谱目录").tap()
        p.locator('a[href="#game/501/0"]').tap()
        chart = p.get_by_role("slider", name="黑方胜率曲线")
        chart.tap(position={"x": chart.bounding_box()["width"] - 3, "y": 50})
        expect(p.get_by_role("slider", name="手数", exact=True)).to_have_value("5")
        p.locator("#games-moves tbody tr").nth(2).tap()
        expect(p.get_by_role("slider", name="手数", exact=True)).to_have_value("2")
        expect(p.locator("#games-board")).to_be_in_viewport()
        for route, locator in [("#game/502/1", p.locator("#games-eval").get_by_text("待分析")),
                               ("#game/501/1", p.locator("#games-eval").get_by_text("45.0%")),
                               ("#game/987/1", p.get_by_role("alert")), ("#games", p.locator(".g-index"))]:
            p.goto(self.url + route)
            expect(locator).to_be_visible()
            self.assertTrue(p.evaluate("document.documentElement.scrollWidth <= innerWidth"), route)

    def test_full_size_setup_no_moves_and_valid_zero_rate(self):
        self.index["games"][0]["size"] = 19
        setup = ["." * 8 + "B" + "." * 10, *(["." * 19] * 18)]
        self.game = dict(schemaVersion=1, size=19, initialBoard=setup, moves=[],
                         positions=[dict(blackWinrate=0, blackScoreLead=-3.5, candidates=[])])
        p = self.page
        p.goto(self.url + "#game/501/999")
        expect(p.locator('#games-board [data-stone="J19"]')).to_have_count(1)
        expect(p.locator("#games-eval")).to_contain_text("0.0%")
        expect(p.locator("#games-eval")).to_contain_text("白方预计领先 3.5 点")
        expect(p.get_by_role("slider", name="手数", exact=True)).to_be_disabled()
        expect(p.locator("#games-candidates")).to_contain_text("未记录候选点")
        self.assertTrue(p.url.endswith("#game/501/0"))

    def test_empty_error_and_retry(self):
        p = self.page
        self.http_error = True
        p.goto(self.url)
        expect(p.get_by_role("alert")).to_contain_text("未能读取")
        self.http_error = False
        self.index["games"] = []
        p.get_by_role("button", name="重试").click()
        expect(p.locator("#games-app")).to_contain_text("暂无对局")
        self.index["games"] = [metadata(501, "ready")]
        p.goto(self.url + "#game/501/2")
        p.reload()
        expect(p.get_by_role("slider", name="手数", exact=True)).to_have_value("2")
        self.game["moves"][0]["board"] = []
        p.reload()
        expect(p.get_by_role("alert")).to_contain_text("棋谱数据")
        p.get_by_role("link", name="返回棋谱目录").click()
        expect(p.locator('a[href="#game/501/0"]')).to_be_visible()


if __name__ == "__main__":
    unittest.main()
