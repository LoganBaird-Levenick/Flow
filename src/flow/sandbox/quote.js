// Finds words in a document, marks them, and says where they are.
//
// Letters, digits and what belongs to numbers are compared. Spaces, quotation marks and the like
// differ between a page and what a model writes down, so they do not count.
//
// The words are marked with the CSS highlight API, which leaves the page's DOM alone.
(wanted) => {
  const NAME = "flow-quote";
  if (wanted === null) {
    CSS.highlights?.delete(NAME);
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter((sheet) => !sheet.flow);
    return null;
  }
  const SKIP = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "HEAD", "TEXTAREA"]);
  const word = /[\p{L}\p{N}\p{Sc}%°]/u, digit = /\p{N}/u;

  // Which characters of a text count, and where they are.
  function essence(text) {
    let out = "";
    const at = [];
    for (let i = 0; i < text.length; i++) {
      let c = text[i];
      const before = text[i - 1] || "", after = text[i + 1] || "";
      if ((c === "." || c === ",") && digit.test(before) && digit.test(after)) c = ".";
      else if (/[-−–]/.test(c) && digit.test(after) && !word.test(before)) c = "-";
      else if (!word.test(c)) continue;
      for (const one of c.toLowerCase()) { out += one; at.push(i); }
    }
    return [out, at];
  }

  let text = "";
  const pieces = []; // [start in text, node]
  let block = null;
  function walk(node) {
    if (node.nodeType === Node.TEXT_NODE) {
      const own = node.parentElement?.closest("p,div,li,td,th,h1,h2,h3,h4,h5,h6,section,article,dt,dd,tr,main,body");
      if (own !== block) text += "\n";
      block = own;
      pieces.push([text.length, node]);
      text += node.data;
    } else if (node.nodeType === Node.ELEMENT_NODE || node.nodeType === Node.DOCUMENT_FRAGMENT_NODE) {
      if (SKIP.has(node.tagName) || (node.checkVisibility && !node.checkVisibility({ visibilityProperty: true }))) {
        if (getComputedStyle(node).display !== "contents") return;
      }
      if (node.tagName === "BR") text += "\n";
      for (const child of (node.shadowRoot || node).childNodes) walk(child);
      if (node.tagName === "SLOT") for (const child of node.assignedNodes()) walk(child);
    }
  }
  walk(document.body || document.documentElement);

  const [all, at] = essence(text);
  const [needle] = essence(wanted);
  const found = needle.length > 1 ? all.indexOf(needle) : -1;
  if (found < 0) return null;
  const from = at[found], to = at[found + needle.length - 1] + 1;
  const place = (index, end) => {
    let i = pieces.findLastIndex(([start]) => (end ? start < index : start <= index));
    return [pieces[i][1], Math.min(index - pieces[i][0], pieces[i][1].length)];
  };
  const range = new Range();
  range.setStart(...place(from, false));
  range.setEnd(...place(to, true));
  const holder = range.startContainer.parentElement;
  holder.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
  try {
    const sheet = new CSSStyleSheet();
    sheet.flow = true;
    sheet.replaceSync(`::highlight(${NAME}) { background-color: #ffe08a; color: #1a1a1a; }`);
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
    CSS.highlights.set(NAME, new Highlight(range));
  } catch { /* the picture shows the place all the same */ }
  const box = range.getBoundingClientRect();
  return {
    quote: text.slice(from, to + (/[.!?]/.test(text[to] || "") ? 1 : 0)).replace(/\s+/g, " ").trim(),
    box: [box.x, box.y, box.width, box.height],
    view: [innerWidth, innerHeight],
  };
}
