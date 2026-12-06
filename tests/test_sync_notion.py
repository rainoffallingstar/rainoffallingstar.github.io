"""Notion sync contract: section routing, slugs, and index merging."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import sync_notion as notion


def entry(page_id, kind, title, date, status="可发布"):
    return {
        "id": page_id,
        "created_time": f"{date}T00:00:00.000Z",
        "properties": {
            "标题": {"type": "title", "title": [{"plain_text": title}]},
            "日期": {"type": "date", "date": {"start": date}},
            "类型": {"type": "select", "select": {"name": kind}},
            "状态": {"type": "status", "status": {"name": status}},
        },
    }


class Sections(unittest.TestCase):
    def test_blog_and_writings_have_their_own_targets(self):
        self.assertEqual(notion.SECTIONS["blog"].content, "Blog")
        self.assertEqual(notion.SECTIONS["blog"].index, "_data/posts.typ")
        self.assertEqual(notion.SECTIONS["writings"].content, "Writings")
        self.assertEqual(notion.SECTIONS["writings"].index, "_data/writings.typ")

    def test_section_for_routes_each_publishable_type(self):
        self.assertEqual(notion.section_for("Blogs"), "blog")
        self.assertEqual(notion.section_for("Protocols"), "writings")
        self.assertEqual(notion.section_for("Manuscripts"), "writings")
        self.assertIsNone(notion.section_for("Reports"))

    def test_publishable_types_exclude_reports(self):
        self.assertEqual(set(notion.PUBLISHABLE_TYPES), {"Blogs", "Protocols", "Manuscripts"})


class Slugs(unittest.TestCase):
    def test_strip_leading_number_and_punctuation(self):
        self.assertEqual(notion.protocol_slug("01-高温灭菌和烘干"), "高温灭菌和烘干")
        self.assertEqual(notion.protocol_slug("02. 细胞培养"), "细胞培养")
        self.assertEqual(notion.protocol_slug("3) 离心"), "离心")

    def test_inner_digits_and_hyphens_are_kept(self):
        self.assertEqual(notion.protocol_slug("WB-2 蛋白印迹"), "WB-2-蛋白印迹")

    def test_empty_title_falls_back(self):
        self.assertEqual(notion.protocol_slug("01-"), "untitled")


class IndexMerge(unittest.TestCase):
    def test_merge_keeps_other_sections_and_sorts_by_date(self):
        existing = (
            '// header\n'
            '#let posts = (\n'
            '  (date: "2026-10-01", title: "旧文", href: "/Blog/2026-10-01-旧文/"),\n'
            ')\n'
            '// footer\n'
        )
        synced = [("2026-11-21", "高温灭菌和烘干", "/Writings/2026-11-21-高温灭菌和烘干/")]
        text = notion.merge_index_text(existing, "posts", synced)
        self.assertIn("// header", text)
        self.assertIn("// footer", text)
        # newest first
        self.assertLess(text.index("2026-11-21"), text.index("2026-10-01"))
        self.assertIn('href: "/Writings/2026-11-21-高温灭菌和烘干/"', text)

    def test_merge_is_idempotent(self):
        existing = '#let posts = (\n)\n'
        synced = [("2026-11-21", "标题", "/Writings/2026-11-21-标题/")]
        once = notion.merge_index_text(existing, "posts", synced)
        twice = notion.merge_index_text(once, "posts", synced)
        self.assertEqual(once, twice)


if __name__ == "__main__":
    unittest.main()
