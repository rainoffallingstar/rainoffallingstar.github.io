#import "../../config.typ": template, tufted, archive
#import "../_data/writings.typ": writings

#show: template.with(
  title: "格物",
  description: "实验流程与文稿，从 Notion 同步。",
)

#if writings.len() == 0 [
  暂无文稿。
] else {
  archive(writings)
}
