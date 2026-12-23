// Where the facts in an answer come from: marks in the text, and a list with quotes and pictures.
import { dialog } from "./controls.js";
import { h, icon } from "./dom.js";
import { plural, t } from "./words.js";

const MARK = /\[(\d{1,4})\]/g;
const hostOf = (url) => { try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return url; } };
const link = (source, ...inside) => (/^https?:/i.test(source.link || source.url)
  ? h("a", { href: source.link || source.url, target: "_blank", rel: "noopener noreferrer" }, inside) : h("span", {}, inside));

function item(source, image) {
  const picture = source.image ? h("button", { type: "button", className: "picture", "aria-label": t`Enlarge the picture of source ${source.n}`, onclick: () => dialog(source.title || hostOf(source.url), () => [
    h("img", { className: "source-picture", src: image(source.image), alt: t`The page, with the words: ${source.quote}` }),
    h("p", {}, link(source, t("Open the page at this place"), icon("external-link", "small")))]) },
    h("img", { src: image(source.image), alt: "", loading: "lazy" })) : null;
  return h("li", { value: source.n },
    h("span", { className: "number" }, source.n),
    h("div", {}, link(source, h("strong", {}, source.title || hostOf(source.url))), h("small", {}, hostOf(source.url)), h("q", {}, source.quote)),
    picture);
}

/** Turn the marks in a rendered answer into links, and add the list of its sources. */
export function citing(node, sources, image, final) {
  if (!sources.size) return node;
  const used = new Map();
  const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT, (text) => (text.parentElement.closest("a, code, pre") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT));
  const texts = [];
  while (walker.nextNode()) texts.push(walker.currentNode);
  let list;
  const show = (n) => {
    if (!list) return;
    list.open = true;
    const row = used.get(n);
    row.scrollIntoView({ block: "nearest", behavior: "smooth" });
    row.classList.remove("flash");
    requestAnimationFrame(() => row.classList.add("flash"));
  };
  for (const text of texts) {
    const parts = [];
    let last = 0;
    for (const match of text.data.matchAll(MARK)) {
      const n = Number(match[1]), source = sources.get(n);
      if (!source) continue;
      if (!used.has(n)) used.set(n, item(source, image));
      parts.push(text.data.slice(last, match.index).replace(/ $/, "\u202f"),
        h("button", { type: "button", className: "cite", title: `“${source.quote}” (${hostOf(source.url)})`, "aria-label": t`Source ${n}`, onclick: () => show(n) }, n));
      last = match.index + match[0].length;
    }
    if (last) text.replaceWith(...parts, text.data.slice(last));
  }
  if (!final || !used.size) return node;
  const rows = [...used.entries()].sort(([a], [b]) => a - b).map(([, row]) => row);
  list = h("details", { className: "sources", open: rows.length <= 3 }, h("summary", {}, icon("text-quote"), plural(rows.length, "1 source", "{0} sources"), icon("chevron-right", "small")), h("ol", {}, rows));
  return h("div", {}, node, list);
}
