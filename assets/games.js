(() => {
    "use strict";

    const root = document.getElementById("games-app");
    if (!root) return;

    const dataDir = "/Games/data/";
    const letters = "ABCDEFGHJKLMNOPQRSTUVWXYZ";
    const ns = "http://www.w3.org/2000/svg";
    const colorName = { B: "黑", W: "白" };
    const pct = v => `${(v * 100).toFixed(1)}%`;
    const moveName = gtp => /^pass$/i.test(gtp) ? "停一手" : gtp;
    const clamp = (x, max) => Math.max(0, Math.min(x, max));
    const fragment = () => document.createDocumentFragment();
    const byId = id => document.getElementById(`games-${id}`);
    const back = () => el("a", { href: "#games", class: "g-back", "aria-label": "返回棋谱目录" }, "← 棋谱目录");
    let index, request, resize, lastId;

    function element(node, attrs, children) {
        for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
        node.append(...children);
        return node;
    }
    function el(tag, attrs = {}, ...children) {
        return element(document.createElement(tag), attrs, children);
    }
    function svg(tag, attrs, ...children) {
        return element(document.createElementNS(ns, tag), attrs, children);
    }
    function check(ok) {
        if (!ok) throw new Error("数据格式不正确");
    }
    function validIndex(i) {
        check(i?.schemaVersion === 1 && Number.isSafeInteger(i.playerId) && Array.isArray(i.games));
        for (const g of i.games) {
            check(Number.isSafeInteger(g.id) && g.id > 0 && typeof g.black === "string" && typeof g.white === "string"
                && typeof g.result === "string" && Number.isFinite(Date.parse(g.ended)) && Number.isInteger(g.size)
                && ["ready", "pending"].includes(g.status) && g.review === `${g.id}.json` && g.sgf === `${g.id}.sgf`);
        }
        return i;
    }
    function validReview(g, size) {
        const board = b => Array.isArray(b) && b.length === size && b.every(row =>
            typeof row === "string" && row.length === size && /^[.BW]+$/.test(row));
        const rate = r => Number.isFinite(r) && r >= 0 && r <= 1;
        check(g?.schemaVersion === 1 && g.size === size && size >= 2 && size <= letters.length && board(g.initialBoard));
        check(Array.isArray(g.moves) && g.moves.every(m => m && ["B", "W"].includes(m.color) && board(m.board)
            && typeof m.gtp === "string" && (m.point === null || (Array.isArray(m.point) && m.point.length === 2
                && m.point.every(p => Number.isInteger(p) && p >= 0 && p < size)))));
        const candidate = c => c && typeof c.move === "string" && rate(c.blackWinrate)
            && Number.isSafeInteger(c.visits) && c.visits >= 0
            && Array.isArray(c.pv) && c.pv.every(s => typeof s === "string");
        const position = p => p === null || (p && rate(p.blackWinrate) && Number.isFinite(p.blackScoreLead)
            && Array.isArray(p.candidates) && p.candidates.every(candidate));
        check(g.positions === null || (Array.isArray(g.positions) && g.positions.length === g.moves.length + 1
            && g.positions.every(position)));
        return g;
    }
    async function read(name, signal) {
        const r = await fetch(dataDir + name, { signal });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
    }
    function state(title, message, retry = false, isGame = false) {
        const box = el("div", { class: "g-state" });
        if (isGame) box.append(back());
        box.append(el("h1", {}, title), el("p", { role: retry || isGame ? "alert" : "status" }, message));
        if (retry) {
            const button = el("button", { type: "button" }, "重试");
            button.addEventListener("click", route);
            box.append(button);
        }
        root.replaceChildren(box);
    }
    function result(raw) {
        const m = /^([BW])\+(.+)$/i.exec(raw);
        if (!m) return /^(0|draw|jigo)$/i.test(raw) ? "和棋" : raw || "结果未记录";
        const who = colorName[m[1].toUpperCase()];
        const kind = { R: "中盘胜", RESIGN: "中盘胜", T: "超时胜", TIME: "超时胜", F: "弃权胜", FORFEIT: "弃权胜" };
        return kind[m[2].toUpperCase()] ? who + kind[m[2].toUpperCase()]
            : /^\d+(\.\d+)?$/.test(m[2]) ? `${who}胜 ${m[2]} 点` : raw;
    }
    function player(color, name) {
        return el("span", { class: "g-player" }, el("span", { class: `g-pebble ${color}`, "aria-hidden": true }),
            el("span", { class: "g-sr" }, `${colorName[color]}方 `), name);
    }
    function kicker(label) {
        return el("div", { class: "g-kicker" }, label);
    }
    function renderList() {
        document.title = "棋谱";
        const body = fragment();
        const games = [...index.games].sort((a, b) => Date.parse(b.ended) - Date.parse(a.ended) || b.id - a.id);
        body.append(kicker("棋谱档案　/　GAME RECORDS"), el("h1", {}, "对局目录"),
            el("p", { class: "g-intro" }, "按终局日期收录。选择一局，沿手顺回看棋盘与胜率。"),
            el("div", { class: "g-list-meta" }, el("span", {}, `${games.length} 局`),
                el("span", {}, `OGS · 玩家 ${index.playerId}`)));
        let year, list;
        for (const g of games) {
            const date = new Date(g.ended).toISOString().slice(0, 10);
            if (year !== date.slice(0, 4)) {
                year = date.slice(0, 4);
                list = el("ul", { class: "g-index", "aria-label": `${year} 年对局` });
                body.append(el("h2", { class: "g-year" }, year), list);
            }
            const a = el("a", { href: `#game/${g.id}/0`, class: "g-entry" },
                el("time", { datetime: g.ended, title: `${date} UTC` }, date.slice(5).replace("-", ".")),
                el("span", { class: "g-match" }, player("B", g.black), el("span", { class: "g-vs" }, "对"), player("W", g.white)),
                el("span", { class: "g-outcome" }, result(g.result)),
                el("span", { class: "g-state-label" }, g.status === "ready" ? "已分析" : "待分析"),
                el("span", { class: "g-open", "aria-hidden": true }, "↗"));
            list.append(el("li", {}, a));
        }
        if (!games.length) body.append(el("p", { role: "status", class: "g-empty" }, "暂无对局。"));
        root.replaceChildren(body);
        root.querySelector(`a[href="#game/${lastId}/0"]`)?.focus();
    }

    function grade(g, i) {
        if (!i || !g.positions?.[i] || !g.positions[i - 1]) return null;
        const sign = g.moves[i - 1].color === "B" ? 1 : -1;
        // 仅消除二进制小数在分级边界上的舍入误差。
        const d = Number(((g.positions[i].blackWinrate - g.positions[i - 1].blackWinrate) * sign * 100).toFixed(10));
        const label = d <= -10 ? "严重失误" : d <= -5 ? "失误" : d <= -2 ? "缓手" : d >= 2 ? "改善" : "平稳";
        return { delta: `${d < 0 ? "−" : d > 0 ? "+" : ""}${Math.abs(d).toFixed(1)}`, label };
    }
    function moveTable(g, go) {
        const table = byId("moves");
        const body = el("tbody");
        const nodes = [];
        for (let i = 0; i <= g.moves.length; ++i) {
            const move = g.moves[i - 1], analysis = g.positions?.[i], change = grade(g, i);
            const row = el("tr", { "data-ply": i });
            const button = el("button", { type: "button", "aria-label": move ? `第 ${i} 手 ${colorName[move.color]} ${moveName(move.gtp)}` : "查看初始局面" }, String(i));
            row.append(el("td", {}, button), el("td", {}, move ? `${colorName[move.color]} ${moveName(move.gtp)}` : "初始"),
                el("td", {}, analysis ? pct(analysis.blackWinrate) : "待分析"),
                el("td", {}, change?.delta || "—"), el("td", {}, change?.label || (move ? "待分析" : "—")));
            nodes.push(row);
            body.append(row);
        }
        table.append(body);
        body.addEventListener("click", e => {
            const row = e.target.closest("tr");
            if (row) go(Number(row.dataset.ply));
        });
        return nodes;
    }
    function boardImage(g, i) {
        const n = g.size, move = g.moves[i - 1], rows = move?.board || g.initialBoard;
        const side = (n + 1) * 24, pixel = v => (v + 1) * 24, edge = pixel(n - 1);
        const pic = svg("svg", { viewBox: `0 0 ${side} ${side}`, role: "img", class: n >= 13 ? "g-board g-full-board" : "g-board",
            "aria-label": `棋盘，${n} 路，${move ? `第 ${i} 手 ${colorName[move.color]} ${moveName(move.gtp)}` : "初始局面"}` });
        let grid = "";
        for (let k = 0; k < n; ++k) {
            const a = pixel(k);
            grid += `M${a} 24V${edge}M24 ${a}H${edge}`;
            for (const b of [10, side - 10]) {
                pic.append(svg("text", { x: a, y: b, class: "coord" }, letters[k]),
                    svg("text", { x: b, y: a, class: "coord" }, String(n - k)));
            }
        }
        pic.append(svg("path", { d: grid, class: "grid" }));
        if ([9, 13, 19].includes(n)) {
            const near = n === 9 ? 2 : 3, far = n - 1 - near, mid = (n - 1) / 2;
            for (const x of [near, mid, far]) for (const y of [near, mid, far]) {
                if (n !== 9 || (x === mid) === (y === mid)) pic.append(svg("circle", { cx: pixel(x), cy: pixel(y), r: 2.5, class: "star" }));
            }
        }
        const stones = { B: [], W: [] };
        rows.forEach((row, y) => [...row].forEach((stone, x) => {
            if (stone === ".") return;
            const coord = letters[x] + (n - y);
            stones[stone].push(coord);
            pic.append(svg("circle", { cx: pixel(x), cy: pixel(y), r: 10.65, class: `stone ${stone}`, "data-stone": coord }));
        }));
        if (move?.point) {
            const [x, y] = move.point;
            pic.append(svg("circle", { cx: pixel(x), cy: pixel(y), r: 4, class: `last ${move.color}`, "data-last": move.gtp }));
        }
        for (const [j, c] of (g.positions?.[i]?.candidates.slice(0, 3) || []).entries()) {
            const m = /^([A-Z])(\d+)$/i.exec(c.move);
            if (!m) continue;
            const x = letters.indexOf(m[1].toUpperCase()), y = n - Number(m[2]);
            if (x < 0 || x >= n || y < 0 || y >= n) continue;
            pic.append(svg("g", { class: "candidate", "data-candidate": c.move },
                svg("circle", { cx: pixel(x), cy: pixel(y), r: 9 }), svg("text", { x: pixel(x), y: pixel(y) }, String(j + 1))));
        }
        pic.append(svg("desc", {}, `黑子：${stones.B.join("、") || "无"}。白子：${stones.W.join("、") || "无"}。`));
        return pic;
    }
    function currentText(g, i) {
        if (!i) return "初始局面";
        const m = g.moves[i - 1], prior = g.moves[i - 2]?.board || g.initialBoard;
        const opp = m.color === "B" ? "W" : "B";
        let taken = 0;
        prior.forEach((row, y) => [...row].forEach((stone, x) => {
            if (stone === opp && m.board[y][x] !== opp) taken++;
        }));
        return `第 ${i} 手　${colorName[m.color]} ${moveName(m.gtp)}${taken ? ` · 提 ${taken} 子` : ""}`;
    }
    function candidateList(pos) {
        if (!pos) return el("p", { class: "g-note" }, "候选点与变化待分析。");
        if (!pos.candidates.length) return el("p", { class: "g-note" }, "此局面未记录候选点。");
        const list = el("ol", { class: "g-candidates" });
        for (const [j, c] of pos.candidates.slice(0, 3).entries()) {
            list.append(el("li", {}, el("div", { class: "g-choice" }, el("span", { class: "g-rank" }, String(j + 1)),
                el("strong", {}, moveName(c.move)), el("span", { class: "g-small" }, `黑胜 ${pct(c.blackWinrate)} · ${c.visits} 访问`)),
                el("p", { class: "g-pv" }, c.pv.length ? `变化　${c.pv.map(moveName).join(" → ")}` : "未记录变化")));
        }
        return list;
    }
    function stepKeys(e, i, n, go) {
        if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
        const keys = { ArrowLeft: i - 1, ArrowDown: i - 1, ArrowRight: i + 1, ArrowUp: i + 1,
            Home: 0, End: n, PageDown: i + 10, PageUp: i - 10 };
        if (!(e.key in keys)) return;
        e.preventDefault();
        go(clamp(keys[e.key], n));
    }
    function curve(g, go, current) {
        const holder = byId("curve"), note = byId("chart-note");
        const n = g.moves.length, hasData = g.positions?.some(Boolean);
        if (!hasData) {
            holder.replaceChildren(el("p", { class: "g-empty" }, "胜率曲线待分析。"));
            note.textContent = "可继续用棋盘下方的手数控件回放。";
            return () => {};
        }
        const graph = svg("svg", { role: "slider", tabindex: 0, "aria-label": "黑方胜率曲线", "aria-valuemin": 0,
            "aria-valuemax": n, "aria-describedby": "games-chart-note" });
        holder.replaceChildren(graph);
        const height = 145, left = 38, right = 12, top = 14, bottom = 115;
        let width, cursor, guide, dot, hover = null;
        const x = i => left + i / (n || 1) * (width - left - right);
        const y = r => bottom - r * (bottom - top);
        function readout(i) {
            const pos = g.positions[i];
            return `${i === 0 ? "初始局面" : `第 ${i} 手`} · ${pos ? `黑方胜率 ${pct(pos.blackWinrate)}` : "胜率待分析"}`;
        }
        function update() {
            if (!cursor) return;
            const i = current(), pos = g.positions[i];
            cursor.setAttribute("d", `M${x(i)} ${top}V${bottom}`);
            dot.setAttribute("visibility", pos ? "visible" : "hidden");
            if (pos) {
                dot.setAttribute("cx", x(i));
                dot.setAttribute("cy", y(pos.blackWinrate));
            }
            guide.setAttribute("d", hover === null ? "" : `M${x(hover)} ${top}V${bottom}`);
            graph.setAttribute("aria-valuenow", i);
            graph.setAttribute("aria-valuetext", readout(i));
            note.textContent = hover === null ? `已选：${readout(i)}` : `指向：${readout(hover)}`;
        }
        function draw() {
            width = Math.max(175, holder.clientWidth);
            graph.setAttribute("viewBox", `0 0 ${width} ${height}`);
            const marks = fragment();
            for (const r of [0, .5, 1]) {
                marks.append(svg("path", { class: "axis", d: `M${left} ${y(r)}H${width - right}` }),
                    svg("text", { x: left - 6, y: y(r) + 4, "text-anchor": "end" }, `${r * 100}%`));
            }
            const ticks = new Set([0, Math.floor(n / 2), n]);
            for (const t of ticks) marks.append(svg("text", { x: x(t), y: height - 8,
                "text-anchor": t === n && n ? "end" : t === 0 ? "start" : "middle" }, `${t} 手`));
            let segment = [];
            function finish() {
                if (segment.length === 1) marks.append(svg("circle", { cx: segment[0][0], cy: segment[0][1], r: 4, class: "sample" }));
                else if (segment.length) marks.append(svg("path", { class: "series", d: "M" + segment.map(pt => pt.join(" ")).join("L") }));
                segment = [];
            }
            g.positions.forEach((p, i) => { if (p) segment.push([x(i), y(p.blackWinrate)]); else finish(); });
            finish();
            cursor = svg("path", { class: "cursor" });
            guide = svg("path", { class: "guide" });
            dot = svg("circle", { r: 5, class: "selected" });
            graph.replaceChildren(marks, cursor, guide, dot);
            update();
        }
        function nearest(e) {
            const bounds = graph.getBoundingClientRect();
            return clamp(Math.round(((e.clientX - bounds.left) * width / bounds.width - left) / (width - left - right) * n), n);
        }
        graph.addEventListener("pointermove", e => { if (e.pointerType !== "touch") { hover = nearest(e); update(); } });
        graph.addEventListener("pointerleave", () => { hover = null; update(); });
        graph.addEventListener("click", e => { hover = null; go(nearest(e)); });
        graph.addEventListener("keydown", e => { hover = null; stepKeys(e, current(), n, go); });
        draw();
        resize = new ResizeObserver(draw);
        resize.observe(holder);
        return update;
    }
    function renderReview(meta, g, start) {
        const n = g.moves.length;
        let i = -1;
        // 模板仅含本地固定标记。对局及分析内容通过文本节点插入。
        root.innerHTML = `
            <div class="g-review-head"><div id="games-back"></div><div class="g-kicker">逐手复盘　/　GAME REVIEW</div>
                <h1 id="games-title" tabindex="-1"></h1><div id="games-meta" class="g-meta"></div></div>
            <div class="g-spread"><div class="g-diagram"><div class="g-section-head"><h2>棋盘</h2><span id="games-count"></span></div>
                <div id="games-board" role="group" tabindex="0" aria-label="棋盘回放，可用左右方向键选手数"></div>
                <div id="games-current" role="status" aria-live="polite" aria-atomic="true"></div>
                <input id="games-scrub" type="range" min="0" step="1" aria-label="手数">
                <div id="games-controls" class="g-controls" role="group" aria-label="回放控制"></div>
                <p class="g-note">小圈标出上一手；数字对应候选点。用 ← → 逐手回放，用 Page Up / Down 跳转十手。</p></div>
            <div class="g-margin"><div class="g-section-head"><h2>黑方胜率</h2><span>形势</span></div>
                <div id="games-eval"></div><div id="games-curve"></div><p id="games-chart-note" class="g-note"></p>
                <div class="g-section-head g-candidate-head"><h2>候选着法</h2><span>前三选点</span></div>
                <div id="games-candidates"></div></div></div>
            <div class="g-section-head g-table-head"><h2>逐手记录</h2><span>选行跳转</span></div>
            <p class="g-note">胜率看黑方，变化看落子方。变化单位为百分点；待分析的手数不连线、不分级。</p>
            <details class="g-grades"><summary>如何分级？</summary><p>用落子后减落子前的黑方胜率，白手取相反数。下降至少 10 个百分点为严重失误，至少 5 但不足 10 为失误，至少 2 但不足 5 为缓手；上升至少 2 为改善，其余为平稳。分级先于显示舍入。</p></details>
            <div class="g-scroll" role="region" tabindex="0" aria-label="逐手记录"><table id="games-moves" aria-label="逐手记录">
                <thead><tr><th scope="col">手数</th><th scope="col">着法</th><th scope="col">黑胜率</th><th scope="col">变化</th><th scope="col">分级</th></tr></thead></table></div>`;
        byId("back").append(back());
        byId("title").append(player("B", meta.black), el("span", { class: "g-vs" }, "对"), player("W", meta.white));
        byId("meta").append(el("time", { datetime: meta.ended }, new Date(meta.ended).toISOString().slice(0, 10)),
            el("span", {}, `${g.size} 路`), el("span", {}, result(meta.result)),
            el("a", { href: dataDir + meta.sgf, download: meta.sgf }, "下载 SGF ↓"));
        document.title = `${meta.black} 对 ${meta.white} · 棋谱`;
        const board = byId("board"), scrub = byId("scrub"), scroll = root.querySelector(".g-scroll");
        scrub.max = n;
        scrub.disabled = !n;
        const rows = moveTable(g, ply => {
            go(ply);
            board.focus({ preventScroll: true });
            board.scrollIntoView({ block: "nearest", behavior: "instant" });
        });
        const controls = [["初始局面", "初始", () => 0], ["上一手", "← 上一手", () => i - 1],
            ["下一手", "下一手 →", () => i + 1], ["终局", "终局", () => n]].map(([label, text, target]) => {
            const btn = el("button", { type: "button", "aria-label": label }, text);
            btn.addEventListener("click", () => go(target()));
            byId("controls").append(btn);
            return btn;
        });
        scrub.addEventListener("input", () => go(Number(scrub.value)));
        root.addEventListener("keydown", e => {
            if (e.defaultPrevented || !e.target.closest("#games-title, #games-board, #games-controls")) return;
            stepKeys(e, i, n, go);
        }, { signal: request.signal });
        let updateCurve;
        function go(target) {
            const next = clamp(target, n);
            if (i !== next) {
                if (i >= 0) rows[i].firstChild.firstChild.removeAttribute("aria-current");
                i = next;
                const pos = g.positions?.[i], row = rows[i];
                const desc = currentText(g, i);
                row.firstChild.firstChild.setAttribute("aria-current", "step");
                const offset = row.offsetTop, headerHeight = byId("moves").tHead.offsetHeight;
                if (offset < scroll.scrollTop + headerHeight) scroll.scrollTop = offset - headerHeight;
                else if (offset + row.offsetHeight > scroll.scrollTop + scroll.clientHeight) scroll.scrollTop = offset + row.offsetHeight - scroll.clientHeight;
                board.replaceChildren(boardImage(g, i));
                byId("current").textContent = desc;
                byId("count").textContent = `${i} / ${n} 手`;
                scrub.value = i;
                scrub.setAttribute("aria-valuetext", desc);
                controls.forEach((btn, j) => { btn.disabled = j < 2 ? !i : i === n; });
                byId("eval").replaceChildren(el("strong", {}, pos ? pct(pos.blackWinrate) : "待分析"),
                    el("span", { class: "g-small" }, pos ? pos.blackScoreLead === 0 ? "估计点差 0" :
                        `${pos.blackScoreLead > 0 ? "黑" : "白"}方预计领先 ${Math.abs(pos.blackScoreLead).toFixed(1)} 点` : "尚无此局面的评估"));
                byId("candidates").replaceChildren(candidateList(pos));
                const hash = `#game/${meta.id}/${i}`;
                if (location.hash !== hash) history.replaceState(history.state, "", hash);
            }
            updateCurve?.();
        }
        go(start);
        updateCurve = curve(g, go, () => i);
        byId("title").focus({ preventScroll: true });
    }
    async function route() {
        request?.abort();
        resize?.disconnect();
        const signal = (request = new AbortController()).signal;
        const hash = location.hash;
        const list = ["", "#games"].includes(hash);
        const match = /^#game\/(\d+)(?:\/(\d+))?$/.exec(hash);
        let stage = "棋谱目录";
        try {
            if (!index) {
                root.replaceChildren(el("p", { role: "status" }, "正在读取棋谱目录……"));
                const data = validIndex(await read("index.json", signal));
                if (signal.aborted) return;
                index = data;
            }
            if (list) { renderList(); return; }
            const meta = match && index.games.find(g => g.id === Number(match[1]));
            if (!meta) { state("未找到对局", "此链接没有对应的棋谱，请返回目录重新选择。", false, true); return; }
            lastId = meta.id;
            stage = "棋谱数据";
            root.replaceChildren(back(), el("p", { role: "status" }, "正在读取棋谱……"));
            const game = validReview(await read(meta.review, signal), meta.size);
            if (signal.aborted) return;
            renderReview(meta, game, Number(match[2] || 0));
        } catch (error) {
            if (signal.aborted) return;
            state("读取失败", `未能读取${stage}。请稍后重试。`, true, !list);
        }
    }
    window.addEventListener("hashchange", route);
    route();
})();
