#import "../../config.typ": template
#show: template.with(title: "棋谱", description: "围棋对局、棋谱回放与逐手复盘。")

#html.elem("link", attrs: (rel: "stylesheet", href: "/assets/games.css"))
#html.div(id: "games-app", {
  html.h1[棋谱]
  html.p[正在读取棋谱目录……]
  html.elem("noscript")[请启用 JavaScript 以浏览棋谱。]
})
#html.elem("script", attrs: (src: "/assets/games.js", defer: ""))
