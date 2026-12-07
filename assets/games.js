(() => {
    "use strict";

    const root = document.getElementById("games-app");
    if (!root) return;

    const dataDir = "/Games/data/";
    const letters = "ABCDEFGHJKLMNOPQRSTUVWXYZ";
    const ns = "http://www.w3.org/2000/svg";
    const CELL = 24;
    const MARGIN = CELL * 1.25;
    const boardPixel = v => MARGIN + v * CELL;
    const EMPTY = 0, BLACK = 1, WHITE = 2;
    const colorName = { B: "黑", W: "白" };
    const pct = v => `${(v * 100).toFixed(1)}%`;
    const moveName = gtp => /^pass$/i.test(gtp) ? "停一手" : gtp;
    const lead = v => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(1)}`;
    const clamp = (x, max) => Math.max(0, Math.min(x, max));
    const clampTo = (x, low, high) => Math.max(low, Math.min(x, high));
    const fragment = () => document.createDocumentFragment();
    const byId = id => document.getElementById(`games-${id}`);
    const back = () => el("a", { href: "#games", class: "g-back", "aria-label": "返回棋谱目录" }, "← 棋谱目录");
    const GRADES = [
        { key: "brilliant", label: "妙手" },
        { key: "calm", label: "平稳" },
        { key: "inaccuracy", label: "缓手" },
        { key: "mistake", label: "失误" },
        { key: "blunder", label: "严重失误" },
    ];
    const FILTER_OPTIONS = [
        { key: null, label: "全部" },
        { key: "mistake", label: "失误" },
        { key: "blunder", label: "严重失误" },
        { key: "inaccuracy", label: "缓手" },
        { key: "brilliant", label: "妙手" },
    ];
    const GRADE_HELP = "用落子后减落子前的黑方胜率，白手取相反数。下降至少 10 个百分点为严重失误，至少 5 但不足 10 为失误，至少 2 但不足 5 为缓手；上升至少 2 为妙手，其余为平稳。分级先于显示舍入。";
    const KEY_HELP = "末手用三角（开启手数时为光圈）标出；数字对应候选点，悬停候选可预览变化。用 ← → 逐手回放，用 Page Up / Down 跳转十手，Home / End 跳到首尾。";
    let index, request, resize, lastId;
    const rawReviews = new Map();
    let indexPromise;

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
        // Fox game IDs exceed Number.MAX_SAFE_INTEGER, so IDs are strings.
        const id = v => typeof v === "string" ? /^[1-9]\d*$/.test(v) : Number.isSafeInteger(v) && v > 0;
        check(i?.schemaVersion === 1 && Array.isArray(i.games));
        for (const g of i.games) {
            check(id(g.id) && typeof g.black === "string" && typeof g.white === "string"
                && typeof g.result === "string" && Number.isFinite(Date.parse(g.ended)) && Number.isInteger(g.size)
                && ["ready", "pending"].includes(g.status) && g.review === `${g.id}.json` && g.sgf === `${g.id}.sgf`);
        }
        return i;
    }
    function validReview(g, size) {
        const board = b => Array.isArray(b) && b.length === size && b.every(row =>
            typeof row === "string" && row.length === size && /^[.BW]+$/.test(row));
        const rate = r => Number.isFinite(r) && r >= 0 && r <= 1;
        // Schema v2 drops per-move boards; the client replays them.
        check(g?.schemaVersion === 2 && g.size === size && size >= 2 && size <= letters.length && board(g.initialBoard));
        const point = p => p === null || (Array.isArray(p) && p.length === 2
            && p.every(v => Number.isInteger(v) && v >= 0 && v < size));
        check(Array.isArray(g.moves) && g.moves.every(m => m && ["B", "W"].includes(m.color) && point(m.point)
            && typeof m.gtp === "string"));
        const candidate = c => c && typeof c.move === "string" && rate(c.blackWinrate)
            && Number.isSafeInteger(c.visits) && c.visits >= 0
            && Array.isArray(c.pv) && c.pv.every(s => typeof s === "string");
        const position = p => p === null || (p && rate(p.blackWinrate) && Number.isFinite(p.blackScoreLead)
            && Array.isArray(p.candidates) && p.candidates.every(candidate)
            && (p.ownership === undefined || (Array.isArray(p.ownership) && p.ownership.length === size * size
                && p.ownership.every(v => Number.isFinite(v) && v >= -1 && v <= 1))));
        check(g.positions === null || (Array.isArray(g.positions) && g.positions.length === g.moves.length + 1
            && g.positions.every(position)));
        return g;
    }
    async function read(name) {
        const r = await fetch(dataDir + name);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
    }
    // Cacheable loads ignore navigation aborts; route() discards stale renders.
    function loadIndex() {
        if (index) return Promise.resolve(index);
        if (!indexPromise) {
            indexPromise = read("index.json").then(validIndex).then(data => (index = data))
                .catch(error => { indexPromise = undefined; throw error; });
        }
        return indexPromise;
    }
    function reviewRaw(id) {
        if (!rawReviews.has(id)) {
            const promise = read(`${id}.json`);
            rawReviews.set(id, promise);
            promise.catch(() => { if (rawReviews.get(id) === promise) rawReviews.delete(id); });
        }
        return rawReviews.get(id);
    }
    function forgetReview(id) {
        rawReviews.delete(id);
    }
    function state(title, message, retry = false, isGame = false) {
        root.removeAttribute("data-view");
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
    function gradeOf(delta) {
        return delta >= 2 ? GRADES[0] : delta > -2 ? GRADES[1] : delta > -5 ? GRADES[2]
            : delta > -10 ? GRADES[3] : GRADES[4];
    }
    const tone = key => key === "brilliant" ? "good" : key === "calm" ? "calm"
        : key === "inaccuracy" ? "warn" : key === "mistake" ? "bad" : "severe";

    // ---- Go rules: replay and variation simulation -------------------------

    function parseGTP(gtp, n) {
        const m = /^([A-Za-z])(\d+)$/.exec(gtp || "");
        if (!m) return null;
        const x = letters.indexOf(m[1].toUpperCase()), y = n - Number(m[2]);
        return x >= 0 && x < n && y >= 0 && y < n && Number.isInteger(y) ? { x, y } : null;
    }
    function initialBoard(g) {
        const n = g.size, board = new Uint8Array(n * n);
        g.initialBoard.forEach((row, y) => [...row].forEach((ch, x) => {
            if (ch === "B") board[y * n + x] = BLACK;
            else if (ch === "W") board[y * n + x] = WHITE;
        }));
        return board;
    }
    function groupAt(board, n, x, y) {
        const color = board[y * n + x];
        if (!color) return { stones: [], liberties: 0 };
        const seen = new Set([y * n + x]), liberties = new Set(), stones = [], stack = [[x, y]];
        while (stack.length) {
            const [cx, cy] = stack.pop();
            stones.push([cx, cy]);
            for (const [nx, ny] of [[cx - 1, cy], [cx + 1, cy], [cx, cy - 1], [cx, cy + 1]]) {
                if (nx < 0 || ny < 0 || nx >= n || ny >= n) continue;
                const at = ny * n + nx;
                if (!board[at]) liberties.add(at);
                else if (board[at] === color && !seen.has(at)) { seen.add(at); stack.push([nx, ny]); }
            }
        }
        return { stones, liberties: liberties.size };
    }
    function play(board, n, x, y, color) {
        if (x < 0 || y < 0 || x >= n || y >= n || board[y * n + x]) return null;
        const next = Uint8Array.from(board);
        next[y * n + x] = color;
        const stone = color, enemy = color === BLACK ? WHITE : BLACK, captured = [];
        for (const [nx, ny] of [[x - 1, y], [x + 1, y], [x, y - 1], [x, y + 1]]) {
            if (nx < 0 || ny < 0 || nx >= n || ny >= n || next[ny * n + nx] !== enemy) continue;
            const found = groupAt(next, n, nx, ny);
            if (found.liberties) continue;
            for (const [gx, gy] of found.stones) { next[gy * n + gx] = EMPTY; captured.push({ x: gx, y: gy }); }
        }
        if (!groupAt(next, n, x, y).liberties) return null;
        return { board: next, captured, stone };
    }
    function replay(g) {
        const boards = [initialBoard(g)];
        g.moves.forEach((m, k) => {
            const prior = boards[k];
            const at = m.point && play(prior, g.size, m.point[0], m.point[1], m.color === "B" ? BLACK : WHITE);
            boards.push(at ? at.board : prior);
        });
        return boards;
    }

    // Move number of the stone on each point, per position; 0 = none.
    function replayNumbers(g) {
        const n = g.size, layers = [new Uint16Array(n * n)];
        let board = initialBoard(g), numbers = new Uint16Array(n * n);
        g.moves.forEach((m, k) => {
            const at = m.point && play(board, n, m.point[0], m.point[1], m.color === "B" ? BLACK : WHITE);
            if (at) {
                board = at.board;
                numbers = Uint16Array.from(numbers);
                for (const c of at.captured) numbers[c.y * n + c.x] = 0;
                numbers[m.point[1] * n + m.point[0]] = k + 1;
            }
            layers.push(numbers);
        });
        return layers;
    }
    function nextColor(g, i) {
        if (g.moves[i]) return g.moves[i].color;
        if (i > 0) return { B: "W", W: "B" }[g.moves[i - 1].color];
        // No moves yet: a handicap setup gives Black extra stones and White plays first.
        const stones = g.initialBoard.join("").split("");
        const black = stones.filter(ch => ch === "B").length, white = stones.filter(ch => ch === "W").length;
        return black > white ? "W" : "B";
    }
    // Replay a principal variation on top of the current board. Returns the PV
    // stones still on the board and the real stones that the line captures.
    function simulate(board, n, color, pv) {
        let current = board, toPlay = color === "B" ? BLACK : WHITE;
        const placed = new Map(), captured = new Set();
        for (const gtp of pv) {
            if (/^pass$/i.test(gtp)) { toPlay = toPlay === BLACK ? WHITE : BLACK; continue; }
            const at = parseGTP(gtp, n);
            const step = at && play(current, n, at.x, at.y, toPlay);
            if (!step) break;
            const key = `${at.x},${at.y}`;
            placed.set(key, { x: at.x, y: at.y, color: toPlay === BLACK ? "B" : "W" });
            for (const stone of step.captured) {
                const taken = `${stone.x},${stone.y}`;
                // A captured PV stone simply disappears; a captured real stone is hidden.
                if (!placed.delete(taken)) captured.add(taken);
            }
            current = step.board;
            toPlay = toPlay === BLACK ? WHITE : BLACK;
        }
        return { stones: [...placed.values()], captured: [...captured].map(key => {
            const [x, y] = key.split(",").map(Number);
            return { x, y };
        }) };
    }

    // ---- Game-level summary ------------------------------------------------

    function summary(g) {
        const entries = [];
        for (let i = 1; i <= g.moves.length; ++i) {
            const before = g.positions?.[i - 1] || null, after = g.positions?.[i] || null;
            const color = g.moves[i - 1].color, candidates = before?.candidates || [];
            let delta = null;
            if (before && after) {
                const sign = color === "B" ? 1 : -1;
                // Only remove binary rounding at the grade boundaries.
                delta = Number(((after.blackWinrate - before.blackWinrate) * sign * 100).toFixed(10));
            }
            const rank = candidates.findIndex(c => c.move === g.moves[i - 1].gtp);
            // KataGo orders candidates by search utility; index 0 is the AI top choice
            // and matches the "1" badge drawn on the board.
            const best = candidates[0]?.move || null;
            entries.push({ i, color, delta, grade: delta === null ? null : gradeOf(delta),
                best, rank, played: g.moves[i - 1].gtp, analysed: candidates.length > 0 });
        }
        const side = color => {
            const list = entries.filter(e => e.color === color);
            const graded = list.filter(e => e.delta !== null);
            const counts = Object.fromEntries(GRADES.map(grade => [grade.key, 0]));
            graded.forEach(e => counts[e.grade.key] += 1);
            const withBest = list.filter(e => e.analysed && e.delta !== null);
            const average = graded.length
                ? graded.reduce((sum, e) => sum + Math.max(0, -e.delta), 0) / graded.length : null;
            return {
                counts, graded: graded.length, average,
                top1: withBest.filter(e => e.played === e.best).length,
                top2: withBest.filter(e => e.rank >= 0 && e.rank < 2).length,
                matched: withBest.length,
            };
        };
        const keyMoments = entries.filter(e => e.delta !== null && e.delta <= -2)
            .sort((a, b) => a.delta - b.delta).slice(0, 5).map(e => e.i);
        return { entries, B: side("B"), W: side("W"), keyMoments };
    }

    // ---- List --------------------------------------------------------------

    function renderList() {
        root.removeAttribute("data-view");
        document.title = "棋谱";
        const body = fragment();
        const games = [...index.games].sort((a, b) => Date.parse(b.ended) - Date.parse(a.ended)
            || (String(a.id) < String(b.id) ? 1 : -1));
        const source = g => g.provider === "fox" ? "野狐围棋" : "OGS";
        const counts = new Map();
        games.forEach(g => counts.set(source(g), (counts.get(source(g)) || 0) + 1));
        const meta = [...counts].map(([name, n]) => el("span", {}, `${name} ${n}`));
        if (counts.has("OGS") && index.playerId != null) meta.push(el("span", {}, `玩家 ${index.playerId}`));
        body.append(kicker("棋谱档案　/　GAME RECORDS"), el("h1", {}, "对局目录"),
            el("p", { class: "g-intro" }, "按终局日期收录。选择一局，沿手顺回看棋盘与胜率。"),
            el("div", { class: "g-list-meta" }, el("span", {}, `${games.length} 局`),
                el("span", { class: "g-sources" }, ...meta)));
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
            // Warm the review while the reader is deciding; failures are dropped.
            const warm = () => reviewRaw(g.id);
            a.addEventListener("pointerenter", warm, { once: true });
            a.addEventListener("focus", warm, { once: true });
            list.append(el("li", {}, a));
        }
        if (!games.length) body.append(el("p", { role: "status", class: "g-empty" }, "暂无对局。"));
        root.replaceChildren(body);
        root.querySelector(`a[href="#game/${lastId}/0"]`)?.focus();
    }

    // ---- Move table --------------------------------------------------------

    function moveTable(g, go, stats) {
        const table = byId("moves");
        const body = el("tbody");
        const nodes = [];
        for (let i = 0; i <= g.moves.length; ++i) {
            const move = g.moves[i - 1], entry = stats.entries[i - 1];
            const row = el("tr", { "data-ply": i });
            const button = el("button", { type: "button", "aria-label": move
                ? `第 ${i} 手 ${colorName[move.color]} ${moveName(move.gtp)}` : "查看初始局面" }, String(i));
            const change = el("td", { class: "g-change" });
            if (entry?.delta !== null && entry !== undefined) {
                const sign = entry.delta < 0 ? "−" : entry.delta > 0 ? "+" : "";
                change.append(el("span", {}, `${sign}${Math.abs(entry.delta).toFixed(1)}`),
                    el("span", { class: `g-spark g-spark--${tone(entry.grade.key)}` },
                        el("i", { style: `--w:${Math.min(1, Math.abs(entry.delta) / 20).toFixed(3)}` })));
            } else {
                change.textContent = "—";
            }
            const grade = entry?.grade
                ? el("span", { class: `g-badge g-badge--${tone(entry.grade.key)}` }, entry.grade.label)
                : move ? el("span", { class: "g-small" }, "待分析") : "—";
            const bestText = !move ? null : entry?.best
                ? entry.played === entry.best ? "一选" : entry.delta !== null && entry.delta <= -2 ? `推荐 ${moveName(entry.best)}` : null
                : null;
            const gradeCell = el("td", { class: "g-grade-col" },
                el("span", { class: "g-grade-wrap" }, grade, ...(bestText ? [el("span", { class: "g-best" }, bestText)] : [])));
            row.append(el("td", {}, button), el("td", {}, move ? `${colorName[move.color]} ${moveName(move.gtp)}` : "初始"),
                change, gradeCell);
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

    // ---- Board -------------------------------------------------------------

    function boardImage(g, i, boards, showTerritory = false, showCandidates = true, numbers = null, numberMode = "last") {
        const n = g.size, state = boards[i], move = g.moves[i - 1];
        const side = (n - 1) * CELL + 2 * MARGIN, start = boardPixel(0), edge = boardPixel(n - 1);
        const pic = svg("svg", { viewBox: `0 0 ${side} ${side}`, preserveAspectRatio: "xMidYMid meet",
            role: "img", class: n >= 13 ? "g-board g-full-board" : "g-board",
            "aria-label": `棋盘，${n} 路，${move ? `第 ${i} 手 ${colorName[move.color]} ${moveName(move.gtp)}` : "初始局面"}` });
        pic.append(svg("defs", {},
            svg("radialGradient", { id: "g-stone-black", cx: "35%", cy: "30%", r: "78%" },
                svg("stop", { offset: "0%", "stop-color": "#4c4a46" }),
                svg("stop", { offset: "100%", "stop-color": "#131211" })),
            svg("radialGradient", { id: "g-stone-white", cx: "35%", cy: "30%", r: "82%" },
                svg("stop", { offset: "0%", "stop-color": "#F9F8F4" }),
                svg("stop", { offset: "100%", "stop-color": "#DCDAD3" })),
            svg("filter", { id: "g-stone-shadow", filterUnits: "userSpaceOnUse", x: -CELL, y: -CELL,
                width: side + 2 * CELL, height: side + 2 * CELL },
                svg("feDropShadow", { dx: 0, dy: 1.5, stdDeviation: 1.8, "flood-color": "#1a140d", "flood-opacity": 0.24 }))));
        let grid = "";
        const labelOffset = MARGIN / 2;
        for (let k = 0; k < n; ++k) {
            const a = boardPixel(k);
            grid += `M${a} ${start}V${edge}M${start} ${a}H${edge}`;
            for (const b of [labelOffset, side - labelOffset]) {
                pic.append(svg("text", { x: a, y: b, class: "coord" }, letters[k]),
                    svg("text", { x: b, y: a, class: "coord" }, String(n - k)));
            }
        }
        pic.append(svg("path", { d: grid, class: "grid" }));
        const ownership = showTerritory && g.positions?.[i]?.ownership;
        if (ownership) {
            const box = CELL * 0.5, half = box / 2;
            ownership.forEach((value, k) => {
                if (Math.abs(value) < 0.15) return;
                const x = k % n, y = Math.floor(k / n);
                pic.append(svg("rect", { x: boardPixel(x) - half, y: boardPixel(y) - half, width: box, height: box, rx: 2,
                    class: `territory ${value > 0 ? "B" : "W"}`, opacity: Math.min(0.55, Math.abs(value) * 0.6) }));
            });
        }
        if ([9, 13, 19].includes(n)) {
            const near = n === 9 ? 2 : 3, far = n - 1 - near, mid = (n - 1) / 2;
            for (const x of [near, mid, far]) for (const y of [near, mid, far]) {
                if (n !== 9 || (x === mid) === (y === mid)) {
                    pic.append(svg("circle", { cx: boardPixel(x), cy: boardPixel(y), r: CELL * 0.105, class: "star" }));
                }
            }
        }
        const stones = { B: [], W: [] };
        const stonesLayer = svg("g", { class: "stones", filter: "url(#g-stone-shadow)" });
        for (let y = 0; y < n; ++y) for (let x = 0; x < n; ++x) {
            const stone = state[y * n + x];
            if (!stone) continue;
            const color = stone === BLACK ? "B" : "W", coord = letters[x] + (n - y);
            stones[color].push(coord);
            stonesLayer.append(svg("circle", { cx: boardPixel(x), cy: boardPixel(y), r: CELL * 0.475,
                class: `stone ${color}`, "data-stone": coord }));
        }
        pic.append(stonesLayer);
        if (move?.point && state[move.point[1] * n + move.point[0]] === (move.color === "B" ? BLACK : WHITE)) {
            const [x, y] = move.point;
            const cx = boardPixel(x), cy = boardPixel(y);
            // 手数已标在最后一子上时只加一圈光环，避免数字与三角重叠成花。
            const numbered = numberMode !== "none" && numbers?.[i]?.[y * n + x] === i;
            if (numbered) {
                pic.append(svg("circle", { cx, cy, r: CELL * 0.56, class: "last-halo", "data-last": move.gtp }));
            } else {
                const sideLen = CELL * 0.42, r = sideLen / Math.sqrt(3);
                const pts = [
                    `${cx},${(cy - r).toFixed(2)}`,
                    `${(cx + sideLen / 2).toFixed(2)},${(cy + r / 2).toFixed(2)}`,
                    `${(cx - sideLen / 2).toFixed(2)},${(cy + r / 2).toFixed(2)}`,
                ].join(" ");
                pic.append(svg("polygon", { points: pts, class: `last ${move.color}`, "data-last": move.gtp }));
            }
        }
        const layer = numbers?.[i];
        if (layer && numberMode !== "none") {
            const from = numberMode === "last" ? Math.max(1, i) : 1;
            for (let y = 0; y < n; ++y) for (let x = 0; x < n; ++x) {
                const num = layer[y * n + x];
                if (!num || num < from || num > i) continue;
                const tone = state[y * n + x] === WHITE ? "on-w" : "on-b";
                pic.append(svg("text", { x: boardPixel(x), y: boardPixel(y), class: `move-num ${tone}${num === i ? " current" : ""}` }, String(num)));
            }
        }
        if (showCandidates) {
            for (const [j, c] of (g.positions?.[i]?.candidates.slice(0, 3) || []).entries()) {
                const at = parseGTP(c.move, n);
                if (!at) continue;
                pic.append(svg("g", { class: `candidate rank-${j + 1}`, "data-candidate": c.move, "data-rank": String(j) },
                    svg("circle", { cx: boardPixel(at.x), cy: boardPixel(at.y), r: CELL * 0.34 }),
                    svg("text", { x: boardPixel(at.x), y: boardPixel(at.y) }, String(j + 1))));
            }
        }
        pic.append(svg("circle", { r: CELL * 0.42, class: `ghost ${nextColor(g, i)}`, visibility: "hidden" }));
        pic.append(svg("g", { class: "pv-layer" }));
        pic.append(svg("desc", {}, `黑子：${stones.B.join("、") || "无"}。白子：${stones.W.join("、") || "无"}。`));
        return pic;
    }
    function currentText(g, i, boards) {
        if (!i) return "初始局面";
        const move = g.moves[i - 1], prior = boards[i - 1], after = boards[i];
        let taken = 0;
        for (let k = 0; k < after.length; ++k) if (prior[k] && !after[k]) taken++;
        return `第 ${i} 手　${colorName[move.color]} ${moveName(move.gtp)}${taken ? ` · 提 ${taken} 子` : ""}`;
    }

    // ---- Candidate list ----------------------------------------------------

    function candidateList(pos, preview) {
        if (!pos) return el("p", { class: "g-note" }, "候选点与变化待分析。");
        if (!pos.candidates.length) return el("p", { class: "g-note" }, "此局面未记录候选点。");
        const list = el("ol", { class: "g-candidates" });
        for (const [j, c] of pos.candidates.slice(0, 3).entries()) {
            const item = el("li", { tabindex: 0, "data-pv": String(j), "aria-label":
                `候选 ${j + 1}：${moveName(c.move)}，黑胜 ${pct(c.blackWinrate)}，预览变化` },
                el("div", { class: "g-choice" }, el("span", { class: `g-rank rank-${j + 1}` }, String(j + 1)),
                    el("strong", {}, moveName(c.move)), el("span", { class: "g-small" }, `黑胜 ${pct(c.blackWinrate)} · ${c.visits} 访问`)),
                el("p", { class: "g-pv" }, c.pv.length ? `变化　${c.pv.map(moveName).join(" → ")}` : "未记录变化"));
            item.addEventListener("pointerenter", () => preview.hover(c.pv));
            item.addEventListener("pointerleave", () => preview.leave());
            item.addEventListener("focus", () => preview.hover(c.pv));
            item.addEventListener("blur", () => preview.leave());
            item.addEventListener("click", () => preview.toggle(c.pv));
            item.addEventListener("keydown", e => {
                if (e.key === "Enter" || e.key === " ") { e.preventDefault(); preview.toggle(c.pv); }
            });
            list.append(item);
        }
        return list;
    }

    // ---- Overview ----------------------------------------------------------

    function overview(meta, stats, onBadgeClick) {
        const badgeButtons = [];
        const side = (color, number) => {
            const data = stats[color], counts = data.counts;
            const shown = GRADES.filter(grade => counts[grade.key] > 0 || grade.key === "calm");
            const badges = el("div", { class: "g-badges" });
            for (const grade of shown) {
                const count = counts[grade.key];
                const button = el("button", { type: "button", class: `g-badge g-badge--${tone(grade.key)}`,
                    "data-grade": grade.key, "aria-pressed": "false",
                    "aria-label": `${number}方${grade.label} ${count} 次${count ? "，筛选并跳到该方匹配手" : ""}` },
                    `${grade.label} ${count}`);
                // A boolean attribute is on when present, so drop it for enabled badges.
                if (!count) button.disabled = true;
                if (count) {
                    badgeButtons.push({ color, grade: grade.key, button });
                    button.addEventListener("click", () => {
                        const list = stats.entries.filter(e => e.color === color && e.grade?.key === grade.key);
                        if (list.length) onBadgeClick(color, grade.key, list);
                    });
                }
                badges.append(button);
            }
            const match = data.matched ? Math.round(data.top1 / data.matched * 1000) / 10 : null;
            return el("div", { class: `g-ov g-ov--${color}` },
                el("div", { class: "g-ov-head" }, player(color, color === "B" ? meta.black : meta.white)),
                el("div", { class: "g-ov-stats" },
                    el("span", { title: `AI 一选 ${data.top1}/${data.matched}，前二选 ${data.top2}/${data.matched}` },
                        el("b", {}, match === null ? "—" : `${match}%`), el("span", {}, "吻合度")),
                    el("span", { title: "已分析手数中，平均每手损失的胜率百分点" },
                        el("b", {}, data.average === null ? "—" : `${data.average.toFixed(1)}%`), el("span", {}, "平均损失")),
                    el("span", { title: "已分析的手数" },
                        el("b", {}, String(data.graded)), el("span", {}, "已分析"))),
                badges);
        };
        return {
            node: el("div", { class: "g-overview", "aria-label": "对局概览" },
                side("B", "黑"), side("W", "白")),
            badgeButtons,
        };
    }

    // ---- Chart -------------------------------------------------------------

    function curve(g, go, current, stats) {
        const holder = byId("curve"), note = byId("chart-note"), title = byId("chart-title");
        const tip = byId("tip");
        const n = g.moves.length, hasData = g.positions?.some(Boolean);
        if (!hasData) {
            holder.replaceChildren(el("p", { class: "g-empty" }, "胜率曲线待分析。"));
            note.textContent = "可继续用棋盘下方的手数控件回放。";
            byId("modes").hidden = true;
            return () => {};
        }
        const graph = svg("svg", { role: "slider", tabindex: 0, "aria-label": "黑方胜率曲线", "aria-valuemin": 0,
            "aria-valuemax": n, "aria-describedby": "games-chart-note" });
        holder.replaceChildren(graph);
        const height = 164, left = 38, right = 12, top = 22, bottom = 130;
        // Robust range: a handful of endgame outliers (a dead group scored at
        // 150 points) would otherwise flatten the whole curve. Clip the draw to
        // the axis instead of stretching it.
        const leads = g.positions.filter(Boolean).map(p => p.blackScoreLead).sort((a, b) => a - b);
        const quantile = q => leads.length ? leads[Math.min(leads.length - 1, Math.max(0, Math.round((leads.length - 1) * q)))] : 0;
        const lo = Math.min(0, quantile(0.05)), hi = Math.max(0, quantile(0.95)), pad = Math.max(1, (hi - lo) * 0.08);
        const scoreRange = [lo - pad, hi + pad];
        const clipped = leads.length > 0 && (leads[0] < scoreRange[0] || leads[leads.length - 1] > scoreRange[1]);
        let width, cursor, guide, dot, hover = null, mode = "winrate", drawnWidth = 0;
        const x = i => left + i / (n || 1) * (width - left - right);
        const range = () => mode === "winrate" ? [0, 1] : scoreRange;
        const value = p => mode === "winrate" ? p.blackWinrate : p.blackScoreLead;
        const y = v => { const [low, high] = range(); return bottom - (v - low) / (high - low) * (bottom - top); };
        const plotY = v => clampTo(y(v), top, bottom);
        function readout(i) {
            const pos = g.positions[i], where = i === 0 ? "初始局面" : `第 ${i} 手`;
            if (mode === "winrate") return `${where} · ${pos ? `黑方胜率 ${pct(pos.blackWinrate)}` : "胜率待分析"}`;
            return `${where} · ${pos ? `黑方目差 ${lead(pos.blackScoreLead)} 点` : "目差待分析"}`;
        }
        function update() {
            if (!cursor) return;
            const i = current(), pos = g.positions[i];
            cursor.setAttribute("d", `M${x(i)} ${top}V${bottom}`);
            dot.setAttribute("visibility", pos ? "visible" : "hidden");
            if (pos) {
                dot.setAttribute("cx", x(i));
                dot.setAttribute("cy", plotY(value(pos)));
            }
            guide.setAttribute("d", hover === null ? "" : `M${x(hover)} ${top}V${bottom}`);
            graph.setAttribute("aria-valuenow", i);
            graph.setAttribute("aria-valuetext", readout(i));
            note.textContent = (hover === null ? `已选：${readout(i)}` : `指向：${readout(hover)}`)
                + (mode === "score" && clipped ? "；轴范围按 5%–95% 分位截断" : "");
        }
        function draw(force = false) {
            width = Math.max(175, holder.clientWidth);
            // A resize fires on unrelated layout work; rebuild only on real width changes.
            if (!force && width === drawnWidth && graph.childElementCount) return;
            drawnWidth = width;
            graph.setAttribute("viewBox", `0 0 ${width} ${height}`);
            const marks = fragment();
            const ticks = mode === "winrate" ? [1, .5, 0] : [scoreRange[1], (scoreRange[0] + scoreRange[1]) / 2, scoreRange[0]];
            for (const tick of ticks) {
                marks.append(svg("path", { class: "axis", d: `M${left} ${y(tick)}H${width - right}` }),
                    svg("text", { x: left - 6, y: y(tick) + 4, "text-anchor": "end" },
                        mode === "winrate" ? `${Math.round(tick * 100)}%` : lead(tick)));
            }
            if (n > 50) {
                for (const at of [50, 150]) {
                    if (at < n) marks.append(svg("path", { class: "phase", d: `M${x(at)} ${top}V${bottom}` }));
                }
                for (const [start, label] of [[0, "布局"], [50, "中盘"], [150, "官子"]]) {
                    // Skip a label that would be clipped by the right edge.
                    if (start < n && width - right - x(start) >= 28) {
                        marks.append(svg("text", { x: x(start) + 3, y: top - 5, class: "phase-label" }, label));
                    }
                }
            }
            const ticksX = new Set([0, Math.floor(n / 2), n]);
            for (const t of ticksX) marks.append(svg("text", { x: x(t), y: height - 8,
                "text-anchor": t === n && n ? "end" : t === 0 ? "start" : "middle" }, `${t} 手`));
            let segment = [];
            function finish() {
                if (segment.length === 1) marks.append(svg("circle", { cx: segment[0][0], cy: segment[0][1], r: 4, class: "sample" }));
                else if (segment.length) marks.append(svg("path", { class: "series", d: "M" + segment.map(pt => pt.join(" ")).join("L") }));
                segment = [];
            }
            g.positions.forEach((p, i) => { if (p) segment.push([x(i), plotY(value(p))]); else finish(); });
            finish();
            for (const i of stats.keyMoments) {
                const pos = g.positions[i], entry = stats.entries[i - 1];
                if (!pos) continue;
                // Visual marker only: role="slider" is childrenPresentational, so the
                // graph cannot host a focusable button. Keyboard access goes through
                // the grade badges and the move table.
                const marker = svg("circle", { cx: x(i), cy: plotY(value(pos)), r: 4.5, class: "moment",
                    "data-ply": i, "aria-hidden": "true" });
                const jump = e => { e.stopPropagation(); go(i); };
                marker.addEventListener("click", jump);
                marker.addEventListener("pointerenter", e => {
                    if (e.pointerType === "touch") return;
                    tip.replaceChildren(
                        el("b", {}, `第 ${i} 手`),
                        el("span", {}, `${colorName[g.moves[i - 1].color]} ${moveName(g.moves[i - 1].gtp)}`),
                        el("span", {}, mode === "winrate" ? `黑胜率 ${pct(pos.blackWinrate)}` : `黑方目差 ${lead(pos.blackScoreLead)} 点`),
                        el("span", { class: `g-tip--${tone(entry.grade.key)}` },
                            mode === "winrate" ? `变化 ${entry.delta.toFixed(1)}` : `胜率变化 ${entry.delta.toFixed(1)}`));
                    tip.hidden = false;
                    const box = marker.getBoundingClientRect(), host = tip.parentElement.getBoundingClientRect();
                    tip.style.left = `${clampTo(box.left - host.left + box.width / 2 - tip.offsetWidth / 2,
                        0, Math.max(0, host.width - tip.offsetWidth))}px`;
                    tip.style.top = `${Math.max(0, box.top - host.top - tip.offsetHeight - 8)}px`;
                });
                marker.addEventListener("pointerleave", () => { tip.hidden = true; });
                marks.append(marker);
            }
            cursor = svg("path", { class: "cursor" });
            guide = svg("path", { class: "guide" });
            dot = svg("circle", { r: 5, class: "selected" });
            graph.replaceChildren(marks, cursor, guide, dot);
            if (tip) tip.hidden = true;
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
        const winButton = byId("mode-winrate"), scoreButton = byId("mode-score");
        function setMode(next) {
            if (mode === next) return;
            mode = next;
            winButton.setAttribute("aria-pressed", String(next === "winrate"));
            scoreButton.setAttribute("aria-pressed", String(next === "score"));
            graph.setAttribute("aria-label", next === "winrate" ? "黑方胜率曲线" : "黑方目差曲线");
            title.textContent = next === "winrate" ? "黑方胜率" : "黑方目差";
            draw(true);
        }
        winButton.addEventListener("click", () => setMode("winrate"));
        scoreButton.addEventListener("click", () => setMode("score"));
        draw(true);
        resize = new ResizeObserver(() => draw(false));
        resize.observe(holder);
        return update;
    }

    // ---- Keyboard ----------------------------------------------------------

    function stepKeys(e, i, n, go) {
        if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
        const keys = { ArrowLeft: i - 1, ArrowDown: i - 1, ArrowRight: i + 1, ArrowUp: i + 1,
            Home: 0, End: n, PageDown: i + 10, PageUp: i - 10 };
        if (!(e.key in keys)) return;
        // Key events from a key-moment marker belong to that marker.
        if (e.target.closest(".moment")) return;
        e.preventDefault();
        go(clamp(keys[e.key], n));
    }

    // ---- Review ------------------------------------------------------------

    function renderReview(meta, g, start) {
        root.setAttribute("data-view", "review");
        if (window.scrollY > 0) window.scrollTo(0, 0);
        const n = g.moves.length, boards = replay(g), stats = summary(g);
        const numberLayers = replayNumbers(g);
        const territoryAvailable = Boolean(g.positions?.some(p => p?.ownership));
        let i = -1, updateCurve, locked = null, showTerritory = false, showCandidates = true;
        let numberMode = "last";
        let filterColor = null, filterGrade = null;
        // Fixed local markup only; game content arrives through text nodes.
        root.innerHTML = `
            <div class="g-workbench">
                <div class="g-review-head">
                    <div id="games-back"></div>
                    <h1 id="games-title" tabindex="-1"></h1>
                    <div id="games-meta" class="g-meta"></div>
                    <div class="g-kicker">逐手复盘　/　GAME REVIEW</div>
                </div>
                <aside class="g-col-left" aria-label="对局概览与逐手记录">
                    <div id="games-overview"></div>
                    <div class="g-section-head g-table-head">
                        <div class="g-table-title">
                            <h2>逐手记录</h2>
                            <span class="g-help">
                                <button type="button" class="g-help-btn" aria-label="如何分级？" aria-describedby="games-grade-help">?</button>
                                <span id="games-grade-help" role="tooltip" class="g-help-tip"></span>
                            </span>
                        </div>
                        <span>选行跳转</span>
                    </div>
                    <div id="games-filters" class="g-filters" role="group" aria-label="筛选着法"></div>
                    <div class="g-scroll" role="region" tabindex="0" aria-label="逐手记录">
                        <table id="games-moves" aria-label="逐手记录">
                            <thead><tr><th scope="col">手数</th><th scope="col">着法</th><th scope="col">变化</th><th scope="col">分级</th></tr></thead>
                        </table>
                        <p id="games-filter-empty" class="g-note g-filter-empty" hidden>当前筛选下无匹配着法。</p>
                    </div>
                </aside>
                <div class="g-diagram">
                    <div id="games-board" role="group" tabindex="0" aria-label="棋盘回放，可用左右方向键选手数"></div>
                    <div class="g-dock">
                        <div class="g-dock-meta">
                            <div id="games-current" role="status" aria-live="polite" aria-atomic="true"></div>
                            <div class="g-dock-right">
                                <span id="games-count"></span>
                                <span class="g-help g-help--dock">
                                    <button type="button" id="games-key-help" class="g-key-btn" aria-label="快捷键与图例说明" aria-describedby="games-key-tip">⌨</button>
                                    <span id="games-key-tip" role="tooltip" class="g-help-tip g-key-tip"></span>
                                </span>
                            </div>
                        </div>
                        <input id="games-scrub" type="range" min="0" step="1" aria-label="手数">
                        <div id="games-controls" class="g-controls" role="group" aria-label="回放控制"></div>
                    </div>
                </div>
                <div class="g-margin">
                    <div class="g-section-head">
                        <h2 id="games-chart-title">黑方胜率</h2>
                        <div class="g-modes" id="games-modes" role="group" aria-label="形势指标">
                            <button type="button" id="games-mode-winrate" aria-pressed="true">胜率</button>
                            <button type="button" id="games-mode-score" aria-pressed="false">目差</button>
                        </div>
                    </div>
                    <div id="games-eval"></div>
                    <div class="g-chart"><div id="games-curve"></div><div id="games-tip" class="g-tip" hidden></div></div>
                    <p id="games-chart-note" class="g-note"></p>
                    <div class="g-section-head g-candidate-head"><h2>候选着法</h2><span>前三选点</span></div>
                    <div id="games-candidates"></div>
                    <div class="g-board-toggles" role="group" aria-label="棋盘叠加显示">
                        <button type="button" id="games-numbers" class="g-toggle" aria-pressed="true" title="切换手数标注：全部 → 仅末手 → 无">手数 · <b id="games-numbers-label">仅末手</b></button>
                        <button type="button" id="games-territory" class="g-toggle" aria-pressed="false" hidden>领地预测</button>
                        <button type="button" id="games-show-candidates" class="g-toggle" aria-pressed="true">AI 推荐标记</button>
                    </div>
                </div>
            </div>`;
        byId("grade-help").textContent = GRADE_HELP;
        byId("key-tip").textContent = KEY_HELP;
        byId("back").append(back());
        byId("title").append(player("B", meta.black), el("span", { class: "g-vs" }, "对"), player("W", meta.white));
        byId("meta").append(el("time", { datetime: meta.ended }, new Date(meta.ended).toISOString().slice(0, 10)),
            el("span", {}, `${g.size} 路`), el("span", {}, result(meta.result)),
            el("span", {}, meta.provider === "fox" ? "野狐围棋" : "OGS"),
            el("a", { href: dataDir + meta.sgf, download: meta.sgf }, "下载 SGF ↓"));
        document.title = `${meta.black} 对 ${meta.white} · 棋谱`;
        const board = byId("board"), scrub = byId("scrub"), scroll = root.querySelector(".g-scroll");
        scrub.max = n;
        scrub.disabled = !n;
        const current = () => i;
        const rows = moveTable(g, ply => jumpTo(ply), stats);
        const controls = [["初始局面", "初始", () => 0], ["上一手", "← 上一手", () => i - 1],
            ["下一手", "下一手 →", () => i + 1], ["终局", "终局", () => n]].map(([label, text, target]) => {
            const btn = el("button", { type: "button", "aria-label": label }, text);
            btn.addEventListener("click", () => jumpTo(target()));
            byId("controls").append(btn);
            return btn;
        });
        function jumpTo(ply) {
            go(ply);
            board.focus({ preventScroll: true });
            board.scrollIntoView({ block: "nearest", behavior: "instant" });
        }
        const territory = byId("territory");
        territory.hidden = !territoryAvailable;
        territory.addEventListener("click", () => {
            showTerritory = !showTerritory;
            territory.setAttribute("aria-pressed", String(showTerritory));
            board.replaceChildren(boardImage(g, i, boards, showTerritory, showCandidates, numberLayers, numberMode));
            paint(locked || preview.hoverPv);
        });
        const numberToggle = byId("numbers"), numberLabel = byId("numbers-label");
        const NUMBER_MODES = [["last", "仅末手"], ["all", "全部"], ["none", "无"]];
        const drawNumbers = () => {
            numberToggle.setAttribute("aria-pressed", String(numberMode !== "none"));
            numberLabel.textContent = NUMBER_MODES.find(([key]) => key === numberMode)[1];
            board.replaceChildren(boardImage(g, i, boards, showTerritory, showCandidates, numberLayers, numberMode));
            paint(locked || preview.hoverPv);
        };
        numberToggle.addEventListener("click", () => {
            const at = NUMBER_MODES.findIndex(([key]) => key === numberMode);
            numberMode = NUMBER_MODES[(at + 1) % NUMBER_MODES.length][0];
            drawNumbers();
        });
        const candToggle = byId("show-candidates");
        candToggle.addEventListener("click", () => {
            showCandidates = !showCandidates;
            candToggle.setAttribute("aria-pressed", String(showCandidates));
            board.replaceChildren(boardImage(g, i, boards, showTerritory, showCandidates, numberLayers, numberMode));
            paint(locked || preview.hoverPv);
        });
        const filtersHost = byId("filters"), filterButtons = new Map();
        for (const opt of FILTER_OPTIONS) {
            const btn = el("button", { type: "button", class: "g-filter-pill",
                "aria-pressed": String(opt.key === null) }, opt.label);
            btn.addEventListener("click", () => applyFilter(null, opt.key));
            filterButtons.set(opt.key, btn);
            filtersHost.append(btn);
        }
        const sideTag = el("span", { class: "g-filter-side", hidden: "" });
        filtersHost.append(sideTag);
        const ov = overview(meta, stats, (color, gradeKey, list) => {
            const already = filterColor === color && filterGrade === gradeKey;
            applyFilter(color, gradeKey);
            const target = already ? (list.find(e => e.i > current()) || list[0]) : list[0];
            if (target) jumpTo(target.i);
        });
        byId("overview").append(ov.node);
        function applyFilter(nextColor, nextGrade) {
            filterColor = nextColor;
            filterGrade = nextGrade;
            let shown = 0;
            for (let ply = 0; ply <= n; ++ply) {
                const row = rows[ply];
                if (!filterGrade && !filterColor) {
                    row.hidden = false;
                    shown++;
                    continue;
                }
                const entry = stats.entries[ply - 1];
                const ok = Boolean(entry)
                    && (!filterColor || entry.color === filterColor)
                    && (!filterGrade || entry.grade?.key === filterGrade);
                row.hidden = !ok;
                if (ok) shown++;
            }
            const empty = byId("filter-empty");
            if (empty) empty.hidden = shown > 0;
            for (const [key, btn] of filterButtons) {
                const active = key === null ? !filterColor && !filterGrade : !filterColor && filterGrade === key;
                btn.setAttribute("aria-pressed", String(active));
            }
            for (const { color, grade, button } of ov.badgeButtons) {
                button.setAttribute("aria-pressed", String(filterColor === color && filterGrade === grade));
            }
            if (filterColor && filterGrade) {
                const label = GRADES.find(item => item.key === filterGrade)?.label || "";
                sideTag.textContent = `${colorName[filterColor]}方 · ${label}`;
                sideTag.hidden = false;
            } else {
                sideTag.hidden = true;
            }
        }
        scrub.addEventListener("input", () => go(Number(scrub.value)));
        root.addEventListener("keydown", e => {
            if (e.defaultPrevented || !e.target.closest("#games-title, #games-board, #games-controls")) return;
            stepKeys(e, i, n, go);
        }, { signal: request.signal });
        function boardPoint(pic, e) {
            const box = pic.getBoundingClientRect(), vb = pic.viewBox.baseVal;
            if (!box.width || !box.height) return null;
            const px = (e.clientX - box.left) * vb.width / box.width;
            const py = (e.clientY - box.top) * vb.height / box.height;
            const gx = Math.round((px - MARGIN) / CELL), gy = Math.round((py - MARGIN) / CELL);
            return gx >= 0 && gy >= 0 && gx < g.size && gy < g.size ? { px, py, gx, gy } : null;
        }
        function candidateAt(pic, e) {
            const hit = e.target.closest(".candidate");
            if (hit) return g.positions?.[i]?.candidates[Number(hit.getAttribute("data-rank") || 0)] || null;
            if (!showCandidates) return null;
            const pt = boardPoint(pic, e);
            if (!pt || Math.hypot(pt.px - boardPixel(pt.gx), pt.py - boardPixel(pt.gy)) > CELL * 0.4) return null;
            const gtp = letters[pt.gx] + (g.size - pt.gy);
            return (g.positions?.[i]?.candidates.slice(0, 3) || []).find(c => c.move === gtp) || null;
        }
        // Variation preview: hover or lock a candidate, draw it on the board.
        function paint(pv) {
            const pic = board.querySelector("svg.g-board");
            const layer = pic?.querySelector(".pv-layer");
            if (!layer) return;
            layer.replaceChildren();
            pic.querySelectorAll(".pv-captured").forEach(node => node.classList.remove("pv-captured"));
            const active = Boolean(pv?.length);
            pic.classList.toggle("is-previewing", active);
            if (!active) return;
            pic.querySelector(".ghost")?.setAttribute("visibility", "hidden");
            const sim = simulate(boards[i], g.size, nextColor(g, i), pv);
            for (const stone of sim.captured) {
                pic.querySelector(`[data-stone="${letters[stone.x]}${g.size - stone.y}"]`)?.classList.add("pv-captured");
            }
            sim.stones.forEach((stone, k) => {
                const cx = boardPixel(stone.x), cy = boardPixel(stone.y);
                if (k === 0) layer.append(svg("circle", { cx, cy, r: CELL * 0.485, class: "pv-start" }));
                layer.append(svg("circle", { cx, cy, r: CELL * 0.44, class: `pv-stone ${stone.color}` }));
                if (k < 12) layer.append(svg("text", { x: cx, y: cy, class: "pv-num" }, String(k + 1)));
            });
        }
        const preview = {
            hoverPv: null,
            hover(pv) { this.hoverPv = pv; if (!locked) paint(pv); },
            leave() { this.hoverPv = null; if (!locked) paint(null); },
            toggle(pv) {
                locked = locked === pv ? null : pv;
                if (!locked) this.hoverPv = null;
                paint(locked);
            },
            reset() { this.hoverPv = locked = null; paint(null); },
        };
        board.addEventListener("click", e => {
            if (e.target.closest(".pv-stone")) return;
            const pic = board.querySelector("svg.g-board");
            const choice = pic && candidateAt(pic, e);
            if (!choice) {
                locked = null;
                preview.hoverPv = null;
                paint(null);
                return;
            }
            preview.toggle(choice.pv);
        });
        board.addEventListener("pointermove", e => {
            if (e.pointerType === "touch") return;
            const pic = board.querySelector("svg.g-board");
            if (!pic) return;
            // 预览时 .candidate 会被 CSS 隐藏，改按棋盘坐标命中同一推荐点以免悬停闪烁或无法锁定。
            if (!locked) {
                const choice = candidateAt(pic, e);
                const pv = choice?.pv || null;
                if (pv !== preview.hoverPv) {
                    if (pv) preview.hover(pv);
                    else preview.leave();
                }
            }
            const ghost = pic.querySelector(".ghost");
            if (locked || preview.hoverPv) {
                ghost?.setAttribute("visibility", "hidden");
                return;
            }
            const pt = boardPoint(pic, e);
            if (!pt || boards[i][pt.gy * g.size + pt.gx]) {
                ghost.setAttribute("visibility", "hidden");
                return;
            }
            ghost.setAttribute("cx", boardPixel(pt.gx));
            ghost.setAttribute("cy", boardPixel(pt.gy));
            ghost.setAttribute("visibility", "visible");
        });
        board.addEventListener("pointerleave", () => {
            board.querySelector(".ghost")?.setAttribute("visibility", "hidden");
            // Leaving the board releases an unlocked candidate preview.
            if (!locked && preview.hoverPv) preview.leave();
        });

        function go(target) {
            const next = clamp(target, n);
            if (i !== next) {
                if (i >= 0) rows[i].firstChild.firstChild.removeAttribute("aria-current");
                i = next;
                preview.reset();
                byId("tip").hidden = true;
                const pos = g.positions?.[i], row = rows[i];
                const desc = currentText(g, i, boards);
                row.firstChild.firstChild.setAttribute("aria-current", "step");
                if (!row.hidden && scroll.clientHeight > 0) {
                    const offset = row.offsetTop, headerHeight = byId("moves").tHead.offsetHeight;
                    // Centre the active row in the scroll box; only nudge at the edges.
                    const scrollTarget = offset - headerHeight - (scroll.clientHeight - headerHeight - row.offsetHeight) / 2;
                    const max = scroll.scrollHeight - scroll.clientHeight;
                    if (Math.abs(scroll.scrollTop - clamp(scrollTarget, max)) > 1) scroll.scrollTop = clamp(scrollTarget, max);
                }
                board.replaceChildren(boardImage(g, i, boards, showTerritory, showCandidates, numberLayers, numberMode));
                byId("current").textContent = desc;
                byId("count").textContent = `${i} / ${n} 手`;
                scrub.value = i;
                scrub.setAttribute("aria-valuetext", desc);
                controls.forEach((btn, j) => { btn.disabled = j < 2 ? !i : i === n; });
                byId("eval").replaceChildren(el("strong", {}, pos ? pct(pos.blackWinrate) : "待分析"),
                    el("span", { class: "g-small" }, pos ? pos.blackScoreLead === 0 ? "估计点差 0" :
                        `${pos.blackScoreLead > 0 ? "黑" : "白"}方预计领先 ${Math.abs(pos.blackScoreLead).toFixed(1)} 点` : "尚无此局面的评估"));
                byId("candidates").replaceChildren(candidateList(pos, preview));
                const hash = `#game/${meta.id}/${i}`;
                if (location.hash !== hash) history.replaceState(history.state, "", hash);
            }
            updateCurve?.();
        }
        go(start);
        updateCurve = curve(g, go, current, stats);
        byId("title").focus({ preventScroll: true });
    }

    async function route() {
        request?.abort();
        resize?.disconnect();
        const signal = (request = new AbortController()).signal;
        const hash = location.hash;
        const list = ["", "#games"].includes(hash);
        const match = /^#game\/([1-9]\d*)(?:\/(\d+))?$/.exec(hash);
        let stage = "棋谱目录";
        try {
            if (list) {
                root.removeAttribute("data-view");
                root.replaceChildren(el("p", { role: "status" }, "正在读取棋谱目录……"));
                const data = await loadIndex();
                if (signal.aborted) return;
                renderList();
                return;
            }
            const id = match && match[1];
            if (!id) { state("未找到对局", "此链接没有对应的棋谱，请返回目录重新选择。", false, true); return; }
            // Fetch the review in parallel with the index; a direct link needs both.
            const rawPromise = reviewRaw(id);
            root.replaceChildren(back(), el("p", { role: "status" }, "正在读取棋谱……"));
            await loadIndex();
            if (signal.aborted) return;
            const meta = index.games.find(g => String(g.id) === id);
            if (!meta) { state("未找到对局", "此链接没有对应的棋谱，请返回目录重新选择。", false, true); return; }
            lastId = meta.id;
            stage = "棋谱数据";
            let game;
            try {
                game = validReview(await rawPromise, meta.size);
            } catch (error) {
                // Drop a cached payload that failed validation so 重试 refetches it.
                forgetReview(id);
                throw error;
            }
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
