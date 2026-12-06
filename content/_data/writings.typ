// 「文稿」栏目索引（/Writings/ 列表页与文末翻页共用）。
//
// 由 tools/sync_notion.py 维护：Notion 里类型为 Protocols / Manuscripts、
// 状态为「可发布 / 重新发布」的稿子会写进这里。手改会在下次同步时被覆盖。
//
// 字段：date 为 YYYY-MM-DD（补零，便于按字符串排序），href 可省略末尾斜杠。
#let writings = (
  (date: "2026-11-21", title: "01-高温灭菌和烘干", href: "/Writings/2026-11-21-高温灭菌和烘干/"),
)
