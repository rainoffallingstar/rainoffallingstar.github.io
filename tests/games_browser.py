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


def metadata(game_id, state: str) -> dict:
    return dict(id=game_id, black="黑方样本", white="白方样本", ended="2025-03-01T04:05:06Z",
                result="B+R", size=5, review=f"{game_id}.json", sgf=f"{game_id}.sgf", status=state)


FOX_ID = "1796564035030022782"


def long_id_metadata() -> dict:
    # Fox ids exceed Number.MAX_SAFE_INTEGER; the page must keep them as strings.
    return dict(id=FOX_ID, black="fallinstar", white="友邻", ended="2026-12-06T12:04:08Z",
                result="B+0", size=5, review=f"{FOX_ID}.json", sgf=f"{FOX_ID}.sgf", status="ready",
                provider="fox")



def sample() -> dict:
    start = ["WB...", ".....", ".....", ".....", "....."]
    moves = [dict(color=c, point=p, gtp=g) for c, p, g in (
        ("B", [0, 1], "A4"), ("W", None, "pass"), ("B", [1, 2], "B3"),
        ("W", [3, 1], "D4"), ("B", None, "pass"))]
    candidates = [dict(move="A4", blackWinrate=.53, visits=73, pv=["A4", "B3"]),
                  dict(move="pass", blackWinrate=.49, visits=9, pv=["pass", "C3"])]
    positions = [dict(blackWinrate=v, blackScoreLead=0, candidates=[]) if v is not None else None
                 for v in (.50, .45, .55, None, .65, .75)]
    positions[0]["candidates"] = candidates
    positions[1]["candidates"] = [dict(move="C3", blackWinrate=.46, visits=20, pv=["C3"])]
    positions[4]["candidates"] = [dict(move="D4", blackWinrate=.62, visits=12, pv=["D4"])]
    return dict(schemaVersion=2, size=5, initialBoard=start, moves=moves, positions=positions)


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
        self.fox = long_id_metadata()
        self.page.route("https://**", lambda r: r.abort())
        self.page.route("**/Games/data/*", self.intercept)
        self.page.route(f"**/Games/data/{FOX_ID}.json", self.intercept)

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
        elif name == f"{FOX_ID}.json":
            route.fulfill(json=self.game)
        else:
            route.abort()

    def test_string_game_id_from_fox(self):
        self.index["games"].append(self.fox)
        p = self.page
        p.goto(self.url)
        expect(p.locator(".g-sources")).to_contain_text("野狐围棋 1")
        expect(p.locator(".g-sources")).to_contain_text("OGS 2")
        link = p.locator(f'a[href="#game/{FOX_ID}/0"]')
        expect(link).to_contain_text("fallinstar")
        link.click()
        expect(p.locator("#games-title")).to_contain_text("fallinstar")
        expect(p.locator("#games-meta")).to_contain_text("野狐围棋")
        p.reload()
        expect(p.get_by_role("slider", name="手数", exact=True)).to_have_value("0")
        expect(p.get_by_role("link", name="下载 SGF")).to_have_attribute("href", f"/Games/data/{FOX_ID}.sgf")

    def test_list_history_and_deep_link(self):
        p = self.page
        p.goto(self.url)
        game = p.locator('a[href="#game/501/0"]')
        expect(game).to_contain_text("黑方样本")
        game.focus()
        game.press("Enter")
        expect(p.locator("#games-title")).to_contain_text("黑方样本")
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

    def test_overview_summary_badges_and_table_columns(self):
        p = self.page
        p.goto(self.url + "#game/501/1")
        overview = p.locator("#games-overview")
        expect(overview).to_contain_text("吻合度")
        expect(overview).to_contain_text("平均损失")
        expect(overview).to_contain_text("50%")
        expect(overview).to_contain_text("2.5%")
        rows = p.locator("#games-moves tbody tr")
        expect(rows.nth(1)).to_contain_text("一选")
        expect(rows.nth(1).locator(".g-spark--bad")).to_have_count(1)
        expect(rows.nth(2)).to_contain_text("推荐 C3")
        overview.locator(".g-badge--severe").first.click()
        expect(p.get_by_role("slider", name="手数", exact=True)).to_have_value("2")

    def test_candidate_hover_preview_and_lock(self):
        p = self.page
        p.goto(self.url + "#game/501/0")
        stones = p.locator("#games-board .pv-stone")
        expect(stones).to_have_count(0)
        p.locator("#games-candidates li").first.hover()
        expect(stones).to_have_count(2)
        p.mouse.move(4, 4)
        expect(stones).to_have_count(0)
        p.locator("#games-candidates li").first.click()
        expect(stones).to_have_count(2)
        p.mouse.move(4, 4)
        expect(stones).to_have_count(2)
        # A pass inside a variation flips the player instead of ending the line.
        p.locator("#games-candidates li").nth(1).click()
        expect(stones).to_have_count(1)
        p.get_by_role("button", name="下一手", exact=True).click()
        expect(stones).to_have_count(0)

    def test_board_candidate_circle_previews_its_line(self):
        p = self.page
        p.goto(self.url + "#game/501/0")
        stones = p.locator("#games-board .pv-stone")
        circle = p.locator("#games-board .candidate").first
        expect(stones).to_have_count(0)
        circle.hover()
        expect(stones).to_have_count(2)
        p.mouse.move(4, 4)
        expect(stones).to_have_count(0)
        circle.click()
        expect(stones).to_have_count(2)
        p.mouse.move(4, 4)
        expect(stones).to_have_count(2)

    def test_score_mode_and_key_moments(self):
        p = self.page
        p.goto(self.url + "#game/501/1")
        moments = p.locator("#games-curve .moment")
        expect(moments).to_have_count(2)
        p.locator('#games-curve .moment[data-ply="2"]').click()
        expect(p.get_by_role("slider", name="手数", exact=True)).to_have_value("2")
        p.get_by_role("button", name="目差", exact=True).click()
        expect(p.get_by_role("slider", name="黑方目差曲线")).to_be_visible()
        expect(p.locator("#games-mode-score")).to_have_attribute("aria-pressed", "true")
        expect(p.locator("#games-chart-note")).to_contain_text("目差")
        p.get_by_role("button", name="胜率", exact=True).click()
        expect(p.get_by_role("slider", name="黑方胜率曲线")).to_be_visible()

    def test_direct_link_starts_review_before_index_resolves(self):
        p = self.page
        seen = []
        p.on("request", lambda r: seen.append(r.url.rsplit("/", 1)[-1]) if "/Games/data/" in r.url else None)
        p.goto(self.url + "#game/501/0")
        expect(p.locator("#games-board svg")).to_have_count(1)
        self.assertIn("501.json", seen)
        self.assertIn("index.json", seen)
        self.assertLess(seen.index("501.json"), seen.index("index.json"))

    def test_list_prefetches_the_hovered_review(self):
        p = self.page
        p.goto(self.url)
        with p.expect_request("**/Games/data/501.json", timeout=4000):
            p.locator('a[href="#game/501/0"]').hover()

    def test_key_moment_tooltip_and_territory_toggle(self):
        p = self.page
        p.goto(self.url + "#game/501/1")
        toggle = p.locator("#games-territory")
        expect(toggle).to_be_hidden()
        p.locator('#games-curve .moment[data-ply="2"]').hover()
        expect(p.locator("#games-tip")).to_be_visible()
        expect(p.locator("#games-tip")).to_contain_text("第 2 手")
        expect(p.locator("#games-tip")).to_contain_text("-10.0")
        self.game["positions"][1]["ownership"] = [0.8] + [-0.9] * 24
        p.reload()
        expect(toggle).to_be_visible()
        expect(p.locator("#games-board .territory")).to_have_count(0)
        toggle.click()
        expect(p.locator("#games-board .territory")).to_have_count(25)
        toggle.click()
        expect(p.locator("#games-board .territory")).to_have_count(0)
        p.locator('#games-curve .moment[data-ply="2"]').hover()
        expect(p.locator("#games-tip")).to_be_visible()
        # Jumping from the marker hides the tip instead of leaving it floating.
        p.locator('#games-curve .moment[data-ply="2"]').click()
        expect(p.locator("#games-tip")).to_be_hidden()

    def test_move_number_toggle_cycles_three_states(self):
        p = self.page
        p.goto(self.url + "#game/501/3")
        toggle = p.locator("#games-numbers")
        label = p.locator("#games-numbers-label")
        # Default: no move numbers are drawn (moves 1 and 3 are on board).
        expect(label).to_have_text("无")
        expect(toggle).to_have_attribute("aria-pressed", "false")
        expect(p.locator("#games-board .move-num")).to_have_count(0)
        toggle.click()
        expect(label).to_have_text("仅末手")
        expect(p.locator("#games-board .move-num")).to_have_count(1)
        toggle.click()
        expect(label).to_have_text("全部")
        expect(p.locator("#games-board .move-num")).to_have_count(2)
        expect(p.locator("#games-board .move-num.current")).to_have_text("3")
        toggle.click()
        expect(label).to_have_text("无")
        expect(toggle).to_have_attribute("aria-pressed", "false")
        expect(p.locator("#games-board .move-num")).to_have_count(0)

    def test_trial_play_adds_and_undoes_moves(self):
        p = self.page
        p.goto(self.url + "#game/501/3")
        trial = p.locator("#games-trial")
        expect(trial).to_have_attribute("aria-pressed", "false")
        trial.click()
        expect(trial).to_have_attribute("aria-pressed", "true")
        expect(p.locator("#games-trial-note")).to_contain_text("试下已开启")
        board = p.locator("#games-board svg.g-board")
        box = board.bounding_box()
        # 5x5 board: MARGIN=30, CELL=24, so C3 sits at 78/156 of the viewBox.
        def click_point(gx, gy):
            p.mouse.click(box["x"] + box["width"] * (30 + gx * 24) / 156,
                          box["y"] + box["height"] * (30 + gy * 24) / 156)
        click_point(2, 2)
        expect(p.locator("#games-board .trial-stone")).to_have_count(1)
        expect(p.locator("#games-trial-undo")).to_be_visible()
        click_point(1, 1)
        expect(p.locator("#games-board .trial-stone")).to_have_count(2)
        p.locator("#games-trial-undo").click()
        expect(p.locator("#games-board .trial-stone")).to_have_count(1)
        expect(p.locator("#games-trial-note")).to_contain_text("试下中")
        # Stepping through the game leaves trial mode while preserving the branch in the tree.
        slider = p.get_by_role("slider", name="手数", exact=True)
        slider.focus()
        slider.press("ArrowLeft")
        slider.press("ArrowLeft")
        expect(p.locator("#games-board .trial-stone")).to_have_count(0)
        expect(p.locator("#games-trial")).to_have_attribute("aria-pressed", "false")
        expect(p.locator("#games-trial-note")).to_be_hidden()
        expect(p.locator("#games-tree-count")).to_have_text("1")

    def test_clicking_a_plain_empty_point_starts_trial_play(self):
        p = self.page
        p.goto(self.url + "#game/501/3")
        board = p.locator("#games-board svg.g-board")
        box = board.bounding_box()
        p.mouse.click(box["x"] + box["width"] * (30 + 2 * 24) / 156,
                      box["y"] + box["height"] * (30 + 2 * 24) / 156)
        expect(p.locator("#games-trial")).to_have_attribute("aria-pressed", "true")
        expect(p.locator("#games-board .trial-stone")).to_have_count(1)
        expect(p.locator("#games-trial-note")).to_contain_text("试下中")

    def test_trial_play_captures_real_stones(self):
        # White C3 is in atari; Black fills its last liberty at C2.
        rows = [".....", "..B..", ".BWB.", ".....", "....."]
        self.game.update(initialBoard=rows, moves=[dict(color="B", point=None, gtp="pass")],
                         positions=[dict(blackWinrate=.5, blackScoreLead=0, candidates=[]), None])
        p = self.page
        p.goto(self.url + "#game/501/0")
        board = p.locator("#games-board svg.g-board")
        box = board.bounding_box()
        p.mouse.click(box["x"] + box["width"] * (30 + 2 * 24) / 156,
                      box["y"] + box["height"] * (30 + 3 * 24) / 156)
        expect(p.locator("#games-board .trial-stone")).to_have_count(1)
        expect(p.locator('#games-board .pv-captured[data-stone="C3"]')).to_have_count(1)

    def test_save_ai_branch_updates_tree_and_candidate_click_only_previews(self):
        p = self.page
        p.goto(self.url + "#game/501/0")
        expect(p.locator("#games-tab-cands")).to_have_attribute("aria-selected", "true")
        expect(p.locator("#games-tree-count")).to_have_text("0")
        # Clicking a candidate item still only previews and does not save a branch.
        p.locator("#games-candidates li").first.click()
        expect(p.locator("#games-board .pv-stone")).to_have_count(2)
        expect(p.locator("#games-tree-count")).to_have_text("0")
        expect(p.locator("#games-tab-cands")).to_have_attribute("aria-selected", "true")
        # Release lock before saving so we also verify button does not trigger preview.
        p.locator("#games-candidates li").first.click()
        expect(p.locator("#games-board .pv-stone")).to_have_count(0)
        p.locator("#games-candidates li").first.locator(".g-save-branch").click()
        expect(p.locator("#games-tree-count")).to_have_text("1")
        expect(p.locator("#games-tab-tree")).to_have_attribute("aria-selected", "true")
        expect(p.locator("#games-tree")).to_be_visible()
        expect(p.locator("#games-tree")).to_contain_text("实战第 0 手")
        expect(p.locator("#games-tree")).to_contain_text("AI 一选")
        expect(p.locator("#games-tree .g-tree-node")).to_have_count(2)
        expect(p.locator("#games-return-main")).to_have_count(0)
        expect(p.locator("#games-board .pv-stone")).to_have_count(0)
        # Switch back to candidates with ArrowLeft; duplicate save is ignored.
        p.locator("#games-tab-tree").focus()
        p.locator("#games-tab-tree").press("ArrowLeft")
        expect(p.locator("#games-tab-cands")).to_have_attribute("aria-selected", "true")
        p.locator("#games-candidates li").first.locator(".g-save-branch").click()
        expect(p.locator("#games-tree-count")).to_have_text("1")
        # Saving candidate 2 skips the leading pass and stores C3.
        p.locator("#games-tab-cands").click()
        p.locator("#games-candidates li").nth(1).locator(".g-save-branch").click()
        expect(p.locator("#games-tree-count")).to_have_text("2")
        expect(p.locator("#games-tree .g-tree-node")).to_have_count(3)

    def test_trial_branch_undo_return_main_and_delete(self):
        p = self.page
        p.goto(self.url + "#game/501/3")
        board = p.locator("#games-board svg.g-board")
        box = board.bounding_box()

        def click_point(gx, gy):
            p.mouse.click(box["x"] + box["width"] * (30 + gx * 24) / 156,
                          box["y"] + box["height"] * (30 + gy * 24) / 156)

        click_point(2, 2)
        expect(p.locator("#games-tab-tree")).to_have_attribute("aria-selected", "true")
        expect(p.locator("#games-tree-count")).to_have_text("1")
        expect(p.locator("#games-tree")).to_contain_text("实战第 3 手")
        expect(p.locator("#games-tree")).to_contain_text("我的试下")
        expect(p.locator("#games-tree .g-tree-node.is-active")).to_contain_text("C3")
        expect(p.locator("#games-return-main")).to_be_visible()
        click_point(1, 1)
        expect(p.locator("#games-tree .g-tree-node")).to_have_count(2)
        expect(p.locator("#games-board .trial-stone")).to_have_count(2)
        # Return to main line keeps the branch in the tree.
        p.locator("#games-return-main").click()
        expect(p.locator("#games-return-main")).to_have_count(0)
        expect(p.locator("#games-board .trial-stone")).to_have_count(0)
        expect(p.locator("#games-trial")).to_have_attribute("aria-pressed", "false")
        expect(p.locator("#games-tree-count")).to_have_text("1")
        # Jump back into the branch via tree node and undo both moves.
        p.locator("#games-tree .g-tree-node").nth(1).click()
        expect(p.locator("#games-board .trial-stone")).to_have_count(2)
        p.locator("#games-trial-undo").click()
        expect(p.locator("#games-tree .g-tree-node")).to_have_count(1)
        p.locator("#games-trial-undo").click()
        expect(p.locator("#games-tree-count")).to_have_text("0")
        expect(p.locator("#games-tree")).to_contain_text("暂无变化分支")

    def test_trial_branch_keyboard_and_truncation(self):
        p = self.page
        p.goto(self.url + "#game/501/3")
        board = p.locator("#games-board svg.g-board")

        def click_point(gx, gy):
            box = board.bounding_box()
            p.mouse.click(box["x"] + box["width"] * (30 + gx * 24) / 156,
                          box["y"] + box["height"] * (30 + gy * 24) / 156)

        click_point(2, 2)
        click_point(1, 1)
        expect(p.locator("#games-tree .g-tree-node")).to_have_count(2)
        board.focus()
        p.keyboard.press("ArrowLeft")
        expect(p.locator("#games-tree .g-tree-node.is-active")).to_contain_text("C3")
        expect(p.locator("#games-board .trial-stone")).to_have_count(1)
        # Playing again from the earlier position truncates instead of forking.
        click_point(1, 1)
        expect(p.locator("#games-tree-count")).to_have_text("1")
        expect(p.locator("#games-tree .g-tree-node")).to_have_count(2)
        # Stepping left past the branch start returns to the anchor.
        p.keyboard.press("ArrowLeft")
        expect(p.locator("#games-tree .g-tree-node.is-active")).to_contain_text("C3")
        p.keyboard.press("ArrowLeft")
        expect(p.locator("#games-return-main")).to_have_count(0)
        expect(p.locator("#games-trial")).to_have_attribute("aria-pressed", "false")

    def test_export_sgf_with_variations(self):
        p = self.page
        p.goto(self.url + "#game/501/0")
        p.locator("#games-candidates li").first.locator(".g-save-branch").click()
        expect(p.locator("#games-tree-count")).to_have_text("1")
        with p.expect_download() as dl_info:
            p.get_by_role("link", name="下载 SGF").click()
        download = dl_info.value
        self.assertEqual(download.suggested_filename, "501-study.sgf")
        content = Path(download.path()).read_text(encoding="utf-8")
        self.assertIn("GM[1]FF[4]CA[UTF-8]SZ[5]", content)
        self.assertIn("PB[黑方样本]PW[白方样本]", content)
        self.assertIn("(;B[ab];W[];B[bc];W[db];B[])", content)
        self.assertIn("(;B[ab]C[AI 一选];W[bc])", content)

    def test_grade_badge_jumps_to_the_same_side(self):
        self.game["positions"] = [dict(blackWinrate=.50, blackScoreLead=0, candidates=[]),
                                  dict(blackWinrate=.45, blackScoreLead=0, candidates=[]),
                                  dict(blackWinrate=.50, blackScoreLead=0, candidates=[]),
                                  None, None, None]
        p = self.page
        p.goto(self.url + "#game/501/3")
        black = p.locator(".g-ov--B .g-badge--bad")
        white = p.locator(".g-ov--W .g-badge--bad")
        expect(black).to_have_count(1)
        expect(white).to_have_count(1)
        white.click()
        expect(p.get_by_role("slider", name="手数", exact=True)).to_have_value("2")
        black.click()
        expect(p.get_by_role("slider", name="手数", exact=True)).to_have_value("1")

    def test_invalid_review_is_refetched_on_retry(self):
        self.game["schemaVersion"] = 1
        p = self.page
        p.goto(self.url + "#game/501/0")
        expect(p.get_by_role("alert")).to_contain_text("棋谱数据")
        self.game["schemaVersion"] = 2
        p.get_by_role("button", name="重试").click()
        expect(p.locator("#games-board svg.g-board")).to_have_count(1)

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
        self.game = dict(schemaVersion=2, size=19, initialBoard=setup, moves=[],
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
        self.game["initialBoard"] = []
        p.reload()
        expect(p.get_by_role("alert")).to_contain_text("棋谱数据")
        p.get_by_role("link", name="返回棋谱目录").click()
        expect(p.locator('a[href="#game/501/0"]')).to_be_visible()


if __name__ == "__main__":
    unittest.main()
