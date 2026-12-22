// Markdown to DOM nodes.
//
// What the model writes can be influenced by the web pages it reads. So this never goes
// through innerHTML, loads no images, and only links to http(s) and mailto addresses.
import { h } from "./dom.js";

const INLINE = /(`+)([\s\S]*?[^`])\1(?!`)|\*\*([\s\S]+?)\*\*|(?<![\w*])\*(?!\s)([^*\n]+?)\*(?![\w*])|(?<![\w_])_(?!\s)([^_\n]+?)_(?![\w_])|!?\[([^\]\n]*)\]\(\s*<?((?:[^\s()<>]|\([^\s()]*\))+)>?(?:\s+"[^"]*")?\s*\)|(https?:\/\/[^\s<>()"'`]*[^\s<>()"'`.,;:!?\]])/g;

function link(url, children) {
  if (!/^(https?:|mailto:)/i.test(url)) return h("span", {}, children);
  return h("a", { href: url, target: "_blank", rel: "noopener noreferrer", title: url }, children);
}

function inline(text) {
  const nodes = [];
  let last = 0;
  for (const m of text.matchAll(INLINE)) {
    if (m.index > last) nodes.push(text.slice(last, m.index));
    if (m[2] !== undefined) nodes.push(h("code", {}, m[2].trim()));
    else if (m[3] !== undefined) nodes.push(h("strong", {}, inline(m[3])));
    else if (m[4] !== undefined) nodes.push(h("em", {}, inline(m[4])));
    else if (m[5] !== undefined) nodes.push(h("em", {}, inline(m[5])));
    else if (m[7] !== undefined) nodes.push(link(m[7], m[6] ? inline(m[6]) : [m[7]]));
    else nodes.push(link(m[8], [m[8]]));
    last = m.index + m[0].length;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}

const lines = (text) => text.split("\n").flatMap((line, i) => (i ? [h("br"), ...inline(line)] : inline(line)));
const cells = (row) => row.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, "|"));
const ITEM = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const BLOCK_START = /^(\s*([-*+]|\d+[.)])\s+|#{1,6}\s|```|~~~|>|\s*([-*_])(\s*\3){2,}\s*$)/;

function list(source) {
  // source: lines of one list, nested lists included
  const base = ITEM.exec(source[0]);
  const root = h(/\d/.test(base[2]) ? "ol" : "ul", /\d/.test(base[2]) ? { start: parseInt(base[2]) } : {});
  let i = 0;
  while (i < source.length) {
    const [, , , first] = ITEM.exec(source[i++]);
    const body = [];
    while (i < source.length) {
      const m = ITEM.exec(source[i]);
      if (m && m[1].length <= base[1].length) break;
      body.push(source[i++]);
    }
    const nested = body.findIndex((line) => ITEM.test(line));
    const text = [first, ...(nested < 0 ? body : body.slice(0, nested)).map((l) => l.trim())].filter(Boolean).join("\n");
    root.append(h("li", {}, lines(text), nested < 0 ? null : list(body.slice(nested))));
  }
  return root;
}

function blocks(source) {
  const out = [];
  let i = 0;
  while (i < source.length) {
    const line = source[i];
    let m;
    if (!line.trim()) { i++; continue; }
    if ((m = /^\s*(```+|~~~+)/.exec(line))) {
      const code = [];
      for (i++; i < source.length && !source[i].trim().startsWith(m[1]); i++) code.push(source[i]);
      i++;
      out.push(h("pre", {}, h("code", {}, code.join("\n"))));
    } else if ((m = /^(#{1,6})\s+(.*?)\s*#*$/.exec(line))) {
      out.push(h(`h${Math.min(m[1].length, 4)}`, {}, inline(m[2])));
      i++;
    } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
      out.push(h("hr"));
      i++;
    } else if (/^\s*>/.test(line)) {
      const quoted = [];
      for (; i < source.length && /^\s*>/.test(source[i]); i++) quoted.push(source[i].replace(/^\s*>\s?/, ""));
      out.push(h("blockquote", {}, blocks(quoted)));
    } else if (ITEM.test(line)) {
      const items = [];
      for (; i < source.length; i++) {
        const blank = !source[i].trim();
        if (blank && !(source[i + 1] && (ITEM.test(source[i + 1]) || /^\s{2,}\S/.test(source[i + 1])))) break;
        if (!blank && !ITEM.test(source[i]) && !/^\s+\S/.test(source[i]) && BLOCK_START.test(source[i])) break;
        if (!blank) items.push(source[i]);
      }
      out.push(list(items));
    } else if (line.includes("|") && /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/.test(source[i + 1] || "") && source[i + 1].includes("-")) {
      const head = cells(line);
      const rows = [];
      for (i += 2; i < source.length && source[i].includes("|"); i++) rows.push(cells(source[i]));
      out.push(h("div", { className: "scroll" }, h("table", {},
        h("thead", {}, h("tr", {}, head.map((c) => h("th", {}, inline(c))))),
        h("tbody", {}, rows.map((row) => h("tr", {}, head.map((_, n) => h("td", {}, inline(row[n] || "")))))))));
    } else {
      const text = [line];
      for (i++; i < source.length && source[i].trim() && !BLOCK_START.test(source[i]); i++) text.push(source[i]);
      out.push(h("p", {}, lines(text.join("\n"))));
    }
  }
  return out;
}

export function markdown(text) {
  return h("div", { className: "md" }, blocks(String(text).replace(/\r\n?/g, "\n").split("\n")));
}
