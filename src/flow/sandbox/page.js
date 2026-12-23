// Turns a live document into compact text for a language model.
//
// Runs in every frame. Interactive elements get a stable numeric id for as long as the
// document lives; ids are kept in a registry on `window`, so the page's DOM is not modified.
//
// opts.mode: "view" - what is inside the viewport, with ids
//            "full" - the whole document, with ids
//            "read" - the whole document as markdown-like prose, with links and no ids
// opts.next: first id this frame may hand out
(opts) => {
  const KEY = Symbol.for("flow.registry");
  if (!window[KEY]) {
    Object.defineProperty(window, KEY, { value: { ids: new WeakMap(), els: new Map() } });
  }
  const registry = window[KEY];
  const read = opts.mode === "read";
  const viewportOnly = opts.mode === "view";
  let next = opts.next;

  const SKIP = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "HEAD", "META", "LINK", "OBJECT", "EMBED"]);
  const INTERACTIVE_ROLES = new Set([
    "button", "link", "checkbox", "radio", "tab", "menuitem", "menuitemcheckbox", "menuitemradio",
    "option", "switch", "combobox", "textbox", "searchbox", "slider", "spinbutton", "treeitem",
  ]);
  const INTERACTIVE_SELECTOR =
    "a[href],button,input,select,textarea,summary,[contenteditable=''],[contenteditable=true]," +
    [...INTERACTIVE_ROLES].map((r) => `[role=${r}]`).join(",");

  const lines = [];
  const ids = [];
  let line = "";
  let covered = 0;

  const squash = (s) => (s || "").replace(/\s+/g, " ").trim();
  const clip = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);
  const quote = (s) => JSON.stringify(s);

  function flush() {
    const text = line.replace(/[ \t]+/g, " ").trim();
    if (text && text !== "-" && !/^#+$/.test(text) && !/^[|\s]+$/.test(text)) lines.push(text);
    line = "";
  }

  function inViewport(rect) {
    return rect.bottom > 0 && rect.right > 0 && rect.top < innerHeight && rect.left < innerWidth;
  }

  function hasBox(rect) {
    return rect.width > 1 && rect.height > 1;
  }

  // The element that would receive a click at a point, looking through open shadow roots.
  function hitTest(x, y) {
    let hit = document.elementFromPoint(x, y);
    while (hit && hit.shadowRoot) {
      const inner = hit.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === hit) break;
      hit = inner;
    }
    return hit;
  }

  function composedContains(ancestor, node) {
    for (let n = node; n; n = n.parentNode || n.host) if (n === ancestor) return true;
    return false;
  }

  function isCovered(el, rect) {
    const left = Math.max(rect.left, 0), right = Math.min(rect.right, innerWidth);
    const top = Math.max(rect.top, 0), bottom = Math.min(rect.bottom, innerHeight);
    const labels = el.labels ? [...el.labels] : [];
    for (const [fx, fy] of [[0.5, 0.5], [0.15, 0.5], [0.85, 0.5]]) {
      const hit = hitTest(left + (right - left) * fx, top + (bottom - top) * fy);
      if (!hit || composedContains(el, hit) || composedContains(hit, el)) return false;
      if (labels.some((label) => composedContains(label, hit))) return false;
    }
    return true;
  }

  function byIds(el, attr) {
    const root = el.getRootNode();
    return squash((el.getAttribute(attr) || "").split(/\s+/)
      .map((id) => (id && root.getElementById ? root.getElementById(id) : null))
      .map((n) => (n ? n.textContent : "")).join(" "));
  }

  function nameOf(el) {
    const candidates = [
      () => byIds(el, "aria-labelledby"),
      () => el.getAttribute("aria-label"),
      () => (el.labels && el.labels.length ? [...el.labels].map((l) => l.innerText).join(" ") : ""),
      () => (el.tagName === "INPUT" && ["submit", "button", "reset"].includes(el.type) ? el.value : ""),
      () => (el.tagName === "SELECT" || el.tagName === "TEXTAREA" ? "" : el.innerText),
      () => el.getAttribute("placeholder"),
      () => el.getAttribute("title"),
      () => el.getAttribute("alt"),
      () => { const img = el.querySelector("img[alt],svg[aria-label],svg title");
              return img ? img.getAttribute("alt") || img.getAttribute("aria-label") || img.textContent : ""; },
      () => el.getAttribute("name"),
      () => el.id,
    ];
    for (const candidate of candidates) {
      const text = squash(candidate());
      if (text) return text;
    }
    return "";
  }

  function kindOf(el) {
    const role = el.getAttribute("role");
    if (role && INTERACTIVE_ROLES.has(role)) return role;
    switch (el.tagName) {
      case "A": return "link";
      case "BUTTON": case "SUMMARY": return "button";
      case "SELECT": return "select";
      case "TEXTAREA": return "textbox";
      case "INPUT":
        if (["submit", "button", "reset", "image"].includes(el.type)) return "button";
        if (["checkbox", "radio", "file", "range", "color"].includes(el.type)) return el.type;
        return ["text", "search"].includes(el.type) ? "textbox" : `textbox(${el.type})`;
    }
    return el.isContentEditable ? "textbox" : "clickable";
  }

  function describe(el) {
    const kind = kindOf(el);
    const parts = [kind];
    const name = nameOf(el);
    if (name) parts.push(quote(clip(name, 120)));
    if (kind.startsWith("textbox") || kind === "combobox" || kind === "searchbox") {
      const value = "value" in el ? el.value : el.isContentEditable ? squash(el.innerText) : "";
      const secret = el.type === "password", own = registry.filled?.get(el);
      if (value) parts.push(own ? `value=(the user's ${own})` : `value=${secret ? '"•••"' : quote(clip(squash(value), 120))}`);
      else if (el.placeholder && el.placeholder !== name) parts.push(`placeholder=${quote(clip(el.placeholder, 80))}`);
    } else if (el.tagName === "SELECT") {
      const options = [...el.options].map((o) => squash(o.label || o.text));
      const chosen = [...el.selectedOptions].map((o) => squash(o.label || o.text));
      const own = registry.filled?.get(el);
      parts.push(own ? `value=(the user's ${own})` : `value=${quote(chosen.join(", "))}`);
      parts.push(`options=[${options.slice(0, 12).map((o) => quote(clip(o, 40))).join(", ")}${options.length > 12 ? `, +${options.length - 12} more` : ""}]`);
    } else if (el.type === "range") {
      parts.push(`value=${quote(el.value)}`);
    }
    const aria = (name) => el.getAttribute(`aria-${name}`);
    if (el.checked === true || aria("checked") === "true") parts.push("checked");
    if (aria("selected") === "true") parts.push("selected");
    if (aria("expanded")) parts.push(aria("expanded") === "true" ? "expanded" : "collapsed");
    if (el.disabled || aria("disabled") === "true") parts.push("disabled");
    if (el.required) parts.push("required");
    if (aria("invalid") === "true") parts.push("invalid");
    return parts.join(" ");
  }

  function idFor(el) {
    let id = registry.ids.get(el);
    if (id === undefined) {
      id = next++;
      registry.ids.set(el, id);
      registry.els.set(id, new WeakRef(el));
    }
    ids.push(id);
    return id;
  }

  function isInteractive(el, style, parentPointer) {
    if (el.matches(INTERACTIVE_SELECTOR)) return !(el.tagName === "INPUT" && el.type === "hidden");
    if (el.isContentEditable && !(el.parentElement && el.parentElement.isContentEditable)) return true;
    // Many apps attach click handlers to plain elements; `cursor: pointer` is the best hint.
    return style.cursor === "pointer" && !parentPointer && el.tagName !== "LABEL" &&
      el.tagName !== "HTML" && el.tagName !== "BODY" && !el.querySelector(INTERACTIVE_SELECTOR);
  }

  function textRectVisible(node) {
    const range = document.createRange();
    range.selectNodeContents(node);
    for (const rect of range.getClientRects()) if (inViewport(rect)) return true;
    return false;
  }

  function children(el) {
    if (el.shadowRoot) return el.shadowRoot.childNodes;
    if (el.tagName === "SLOT") {
      const assigned = el.assignedNodes();
      if (assigned.length) return assigned;
    }
    return el.childNodes;
  }

  // ctx.silent: inside an element whose name was already printed, so skip its text.
  function walk(node, ctx) {
    if (node.nodeType === Node.TEXT_NODE) {
      if (ctx.silent || ctx.hidden || !node.data.trim()) { if (/\s/.test(node.data)) line += " "; return; }
      if (viewportOnly && !textRectVisible(node)) return;
      line += ctx.pre ? node.data : node.data.replace(/\s+/g, " ");
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE || SKIP.has(node.tagName)) return;
    const el = node;
    const style = getComputedStyle(el);
    if (style.display === "none" || el.getAttribute("aria-hidden") === "true" && !el.querySelector(INTERACTIVE_SELECTOR)) return;
    const hidden = style.visibility !== "visible";
    const isToggle = el.tagName === "INPUT" && ["checkbox", "radio", "file"].includes(el.type);
    // Custom checkboxes are usually an invisible input under a styled label: keep those.
    if (style.opacity === "0" && !isToggle && !el.querySelector("input")) return;

    if (el.tagName === "BR") { flush(); return; }
    if (el.tagName === "HR") { flush(); return; }
    if (el.tagName === "IMG") {
      const alt = squash(el.alt);
      const rect = el.getBoundingClientRect();
      if (!ctx.silent && !hidden && alt && rect.width > 40 && rect.height > 40 && (!viewportOnly || inViewport(rect))) {
        line += ` (image: ${clip(alt, 100)}) `;
      }
      return;
    }
    if (el.tagName === "SVG" || el.tagName === "svg" || el.tagName === "CANVAS" || el.tagName === "VIDEO" || el.tagName === "IFRAME") {
      if (!ctx.silent && !read && (el.tagName === "CANVAS" || el.tagName === "VIDEO")) {
        const rect = el.getBoundingClientRect();
        if (hasBox(rect) && rect.width > 80 && inViewport(rect)) {
          line += ` (${el.tagName.toLowerCase()} at x=${Math.round(rect.left)}..${Math.round(rect.right)}, y=${Math.round(rect.top)}..${Math.round(rect.bottom)}) `;
        }
      }
      return;
    }

    const inline = style.display.startsWith("inline") || style.display === "contents";
    const pointer = style.cursor === "pointer";
    const block = !inline && !ctx.silent && !(ctx.row && style.display === "table-cell");
    if (block) flush();

    let silent = ctx.silent;
    let suffix = "";
    if (!hidden && isInteractive(el, style, ctx.pointer)) {
      const rect = el.getBoundingClientRect();
      if (read) {
        const text = squash(el.innerText);
        if (!ctx.silent && el.tagName === "A" && text) {
          line += /^https?:/.test(el.href) ? ` [${clip(text, 200)}](${el.href}) ` : ` ${text} `;
          silent = true;
        } else if (["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName)) {
          return;
        }
      } else if (isToggle || hasBox(rect) || (el.tagName === "A" && el.querySelector("*"))) {
        const shown = !viewportOnly || inViewport(rect);
        if (shown && viewportOnly && isCovered(el, rect)) {
          covered++;
        } else if (shown) {
          line += ` [${idFor(el)}] ${describe(el)} `;
        }
        silent = true;
        if (["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName) || el.isContentEditable) return;
      }
    } else if (!read && el.tagName === "LABEL" && el.control) {
      silent = true; // the control's own description carries the label's text
    } else if (!silent && !hidden) {
      const heading = /^H([1-6])$/.exec(el.tagName);
      if (heading) line += "#".repeat(+heading[1]) + " ";
      else if (el.tagName === "LI" && block) line += "- ";
      else if (style.display === "table-cell") suffix = " | ";
    }

    const childCtx = {
      silent,
      hidden,
      pointer,
      pre: ctx.pre || style.whiteSpace.startsWith("pre"),
      row: style.display === "table-row" || (ctx.row && inline) || (ctx.row && style.display === "table-cell"),
    };
    for (const child of children(el)) walk(child, childCtx);
    line += suffix;
    if (block) flush();
  }

  if (document.body) walk(document.body, { silent: false, hidden: false, pointer: false, pre: false, row: false });
  flush();

  // Consecutive duplicates are almost always responsive-layout leftovers.
  const out = lines.filter((text, i) => text !== lines[i - 1]);
  const scroller = document.scrollingElement || document.documentElement;
  return {
    lines: out,
    ids,
    next,
    covered,
    title: document.title,
    width: innerWidth,
    height: innerHeight,
    scrollY: Math.round(scrollY),
    scrollHeight: scroller ? scroller.scrollHeight : 0,
  };
}
