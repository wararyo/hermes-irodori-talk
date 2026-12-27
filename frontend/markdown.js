// カード用の小さなMarkdown表示。HTMLは解釈せず、文字はすべて文字のまま置く (外から来た内容を動かさないため)。
const INLINE = /`([^`]+)`|\*\*(.+?)\*\*|__(.+?)__|~~(.+?)~~|!?\[([^\]]*)\]\(\s*<?([^\s)>]+)>?[^)]*\)|(https?:\/\/[^\s<>「」、。）)|]+)|\*([^*\s](?:[^*]*[^*\s])?)\*|<br\s*\/?>|\\([\\`*_{}[\]()#+\-.!|~])/gi;

function el(tag, ...children) { const e = document.createElement(tag); e.append(...children); return e; }
function link(label, href) {
  if (!/^https?:\/\//i.test(href)) return label;
  const a = el("a", label); a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer";
  return a;
}
function inline(text) {
  const out = document.createDocumentFragment(); let at = 0;
  for (const m of text.matchAll(INLINE)) {
    out.append(text.slice(at, m.index)); at = m.index + m[0].length;
    if (m[1]) out.append(el("code", m[1]));
    else if (m[2] || m[3]) out.append(el("strong", inline(m[2] || m[3])));
    else if (m[4]) out.append(el("del", inline(m[4])));
    else if (m[6]) out.append(link(m[5] || m[6], m[6]));
    else if (m[7]) out.append(link(m[7].replace(/^https?:\/\/(www\.)?/, ""), m[7]));
    else if (m[8]) out.append(el("em", inline(m[8])));
    else out.append(m[9] || el("br"));
  }
  out.append(text.slice(at));
  return out;
}

function heading(text, big) { const e = el("h3", inline(text)); if (big) e.className = "big"; return e; }

const RULE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const ITEM = /^(\s*)(?:([-*+•・])|(\d+)[.)])\s+(.*)$/;
const BLOCK = /^\s*(```|#{1,6}\s|>|([-*_])(\s*\2){2,}\s*$)/;
const cells = (row) => row.trim().replace(/^\|/, "").replace(/(?<!\\)\|$/, "").split(/(?<!\\)\|/).map((c) => c.trim());
const isTable = (lines, i) => lines[i].includes("|") && RULE.test(lines[i + 1] ?? "") && lines[i + 1].includes("|");

function table(lines) {
  const align = cells(lines[1]).map((c) => (/^:-+:$/.test(c) ? "center" : /-:$/.test(c) ? "right" : ""));
  const row = (tag, line) => {
    const c = cells(line), tr = el("tr");
    align.forEach((a, i) => { const e = el(tag, inline(c[i] ?? "")); if (a) e.style.textAlign = a; tr.append(e); });
    return tr;
  };
  const wrap = el("div", el("table", el("thead", row("th", lines[0])), el("tbody", ...lines.slice(2).map((l) => row("td", l)))));
  wrap.className = "scroll";
  return wrap;
}
function list(items) { // [{depth, start, text}]
  const root = el(items[0].start ? "ol" : "ul"), first = items[0].depth, numbered = !!items[0].start;
  if (items[0].start > 1) root.start = items[0].start;
  for (let i = 0; i < items.length; ) {
    if (!!items[i].start !== numbered) { const both = document.createDocumentFragment(); both.append(root, list(items.slice(i))); return both; } // 記号と番号が入れ替わった
    const li = el("li"), box = /^\[([ x])\]\s+/i.exec(items[i].text);
    li.append(box ? (box[1] === " " ? "☐ " : "☑ ") : "", inline(items[i].text.slice(box?.[0].length || 0)));
    let j = ++i; while (j < items.length && items[j].depth > first) j++;
    if (j > i) li.append(list(items.slice(i, j)));
    i = j; root.append(li);
  }
  return root;
}

export function markdown(text) {
  const out = document.createDocumentFragment(), lines = text.split(/\r?\n/);
  for (let i = 0; i < lines.length; ) {
    const line = lines[i], start = i; let m;
    if (!line.trim()) i++;
    else if (/^\s*```/.test(line)) {
      while (++i < lines.length && !/^\s*```/.test(lines[i]));
      out.append(el("pre", el("code", lines.slice(start + 1, i++).join("\n"))));
    } else if ((m = /^\s*(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line))) { out.append(heading(m[2], m[1] === "#")); i++; }
    else if (/^\s*={3,}\s*$/.test(lines[i + 1] ?? "")) { out.append(heading(line.trim(), true)); i += 2; }
    else if (isTable(lines, i)) {
      i += 2; while (i < lines.length && lines[i].includes("|")) i++;
      out.append(table(lines.slice(start, i)));
    } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { out.append(el("hr")); i++; }
    else if (/^\s*>/.test(line)) {
      while (i < lines.length && /^\s*>/.test(lines[i])) i++;
      out.append(el("blockquote", markdown(lines.slice(start, i).map((l) => l.replace(/^\s*> ?/, "")).join("\n"))));
    } else if (ITEM.test(line)) {
      const items = [];
      for (; i < lines.length && lines[i].trim(); i++) {
        if ((m = ITEM.exec(lines[i]))) items.push({ depth: m[1].replace(/\t/g, "    ").length, start: m[3] ? +m[3] : 0, text: m[4] });
        else if (/^\s/.test(lines[i])) items.at(-1).text += " " + lines[i].trim(); // 項目の続き
        else break;
      }
      out.append(list(items));
    } else {
      while (++i < lines.length && lines[i].trim() && !/^\s*={3,}\s*$/.test(lines[i + 1] ?? "") && !BLOCK.test(lines[i]) && !ITEM.test(lines[i]) && !isTable(lines, i));
      const p = el("p");
      lines.slice(start, i).forEach((l, n) => p.append(n ? el("br") : "", inline(l.trim())));
      out.append(p);
    }
  }
  return out;
}
