// A part of a page that the user has clicked: how to find it again, and what is in it.
// describe(element) gives what can be chosen around a click, find(clues) gives the part on another day.
(() => {
  const PASSING = /^(active|hover|focus|selected|open|current|visible|hidden|show|in|is-|has-|js-|css-|sc-|jsx-|emotion|_)/i;
  const lasting = (name) => name.length > 1 && name.length < 50 && /^[a-z][\w-]*$/i.test(name) && !/\d{2}|[a-z]\d[a-z]|\d[a-z]\d/i.test(name) && !/^[a-z]{1,2}[A-Z0-9]\w{2,6}$/.test(name) && !PASSING.test(name);
  const NAMED = ["data-testid", "data-test", "data-qa", "itemprop", "name", "aria-label", "role", "alt"];
  const tidy = (text, most = 4000) => (text || "").replace(/[ \t\u00a0\u202f]+/g, " ").replace(/ ?\n[\s]*/g, "\n").trim().slice(0, most);
  const words = (el, most) => tidy(el.matches?.("input, textarea, select") ? el.selectedOptions?.[0]?.text || el.value : el.innerText ?? el.textContent, most);
  const seen = (el) => { const box = el.getBoundingClientRect(); return box.width > 1 && box.height > 1; };
  const shape = (text) => text.slice(0, 60).replace(/\d+/g, "0").replace(/(0[.,\s]?)+/g, "0").replace(/\p{L}+/gu, "a");

  const roots = (root = document, found = []) => {
    found.push(root);
    if (found.length < 60) for (const el of root.querySelectorAll("*")) if (el.shadowRoot) roots(el.shadowRoot, found);
    return found;
  };
  const all = (selector, most = 400) => {
    const found = [];
    for (const root of roots()) {
      try { found.push(...root.querySelectorAll(selector)); } catch { return []; }
      if (found.length > most) return [];
    }
    return found;
  };

  /** The heading or label that a reader would connect with it. */
  const label = (el) => {
    const own = el.getAttribute("aria-label") || (el.labels?.[0] && words(el.labels[0], 60));
    if (own) return tidy(own, 60);
    const row = el.closest("tr, dl, li");
    if (row && row !== el && !row.contains(el.closest("table, ul, ol") === el ? el : null)) {
      const first = row.querySelector("th, dt, td, strong, b");
      if (first && !first.contains(el) && words(first, 60)) return words(first, 60);
    }
    for (let at = el; at && at !== document.body; at = at.parentElement) {
      for (let before = at.previousElementSibling, n = 0; before && n < 6; before = before.previousElementSibling, n++) {
        const heading = before.matches("h1, h2, h3, h4, h5, h6, label, dt, th, legend, caption") ? before : [...before.querySelectorAll("h1, h2, h3, h4, h5, h6")].at(-1);
        if (heading && words(heading, 60)) return words(heading, 60);
      }
    }
    return "";
  };
  const step = (el) => {
    const names = [...el.classList].filter(lasting).slice(0, 2);
    return el.localName + names.map((name) => `.${CSS.escape(name)}`).join("");
  };
  const path = (el, exact) => {
    const steps = [];
    for (let at = el; at && at.localName !== "html" && steps.length < (exact ? 40 : 5); at = at.parentElement) {
      if (at.id && lasting(at.id)) { steps.unshift(`#${CSS.escape(at.id)}`); break; }
      const place = exact && at.parentElement ? `:nth-of-type(${[...at.parentElement.children].filter((one) => one.localName === at.localName).indexOf(at) + 1})` : "";
      steps.unshift(exact ? at.localName + place : step(at));
    }
    return steps.join(" > ");
  };
  const clues = (el, kind) => ({
    kind, tag: el.localName, css: path(el, false), path: path(el, true), label: label(el), sample: words(el, 80),
    names: Object.fromEntries(NAMED.filter((name) => el.getAttribute(name) && el.getAttribute(name).length < 80).map((name) => [name, el.getAttribute(name)])),
  });

  const link = (el) => { const a = el.matches("a[href]") ? el : el.querySelector("a[href]"); return a && /^https?:/.test(a.href) ? a.href : null; };
  const table = (el) => {
    const rows = [...el.rows].filter(seen).slice(0, 300);
    const head = rows.find((row) => row.querySelector("th") && row.cells.length > 1) || null;
    const headed = head && [...head.cells].every((cell) => cell.localName === "th") ? head : null;
    const names = [];
    for (const [i, cell] of [...(headed || rows[0] || { cells: [] }).cells].entries()) {
      const name = (headed && words(cell, 40).replace(/\n/g, " ")) || `column ${i + 1}`;
      names.push(names.includes(name) ? `${name} ${i + 1}` : name);
    }
    return rows.filter((row) => row !== headed && row.cells.length).map((row) => Object.fromEntries([...row.cells].slice(0, 20).map((cell, i) => [names[i] || `column ${i + 1}`, words(cell, 300).replace(/\n/g, " ")])));
  };
  const items = (el) => {
    const kinds = {};
    for (const child of el.children) if (seen(child)) (kinds[child.localName] ||= []).push(child);
    return Object.values(kinds).sort((a, b) => b.length - a.length)[0] || [];
  };
  const list = (el) => items(el).slice(0, 300).map((item) => {
    const title = words(item, 300).replace(/\n/g, ", "), href = link(item);
    return href ? { title, link: href } : { title };
  }).filter((item) => item.title);
  const value = (el, kind) => ({ table, list, picture: () => null }[kind] || ((one) => words(one)))(el);

  /** A list is what has several children that look alike. */
  const isList = (el) => {
    const same = items(el);
    return same.length >= 3 && same.length >= el.children.length / 2 && (/^[uod]l$/.test(el.localName) || same.every((one) => one.className === same[0].className || one.localName === "article" || one.localName === "li"));
  };
  const isPicture = (el) => el.matches("img, svg, canvas, picture, video") || (/url\(/.test(getComputedStyle(el).backgroundImage) && !words(el, 5));

  const choice = (el, kind, name) => {
    const box = el.getBoundingClientRect();
    return { name, clues: clues(el, kind), value: value(el, kind), box: [box.x + scrollX, box.y + scrollY, box.width, box.height] };
  };
  const describe = (clicked) => {
    let el = clicked.nodeType === 1 ? clicked : clicked.parentElement;
    if (el.closest("svg")) el = el.closest("svg");
    const found = [];
    if (isPicture(el)) found.push(choice(el, "picture", "This picture"));
    // "420" in "€420.00" is not what somebody means who clicks on a price.
    const inline = (one) => [...one.children].every((child) => /^inline/.test(getComputedStyle(child).display));
    while (el.parentElement && !el.matches("td, th, li, button, a[href]") && words(el.parentElement, 50).length < 40 && inline(el.parentElement)) el = el.parentElement;
    if (!isPicture(el) && words(el, 5) && !el.matches("table, tbody, tr, ul, ol")) found.push(choice(el, "text", "This text"));
    const around = el.closest("table");
    if (around && around.rows.length > 1) found.push(choice(around, "table", "The whole table"));
    let at = el;
    while (at && at !== document.body && !isList(at)) at = at.parentElement;
    if (at && at !== document.body && !at.closest("table") && !at.matches("nav, header, footer, tr")) found.push(choice(at, "list", "The whole list"));
    let area = el.parentElement;
    while (area && area !== document.body && words(area, 400).length < Math.max(24, words(el, 400).length * 1.5)) area = area.parentElement;
    if (area && area !== document.body && !around && words(area, 3000).length < 2500) found.push(choice(area, "text", "The area around it"));
    if (!found.length) found.push(choice(el, "picture", "This picture"));
    return { url: location.href, title: document.title, choices: found };
  };

  const find = (wanted) => {
    const points = new Map();
    const add = (elements, worth) => { for (const el of elements) if (el.localName === wanted.tag && seen(el)) points.set(el, (points.get(el) || 0) + worth / Math.sqrt(elements.length)); };
    add(all(wanted.css), 3);
    add(all(wanted.path), 2);
    for (const [name, text] of Object.entries(wanted.names)) add(all(`${wanted.tag}[${name}="${CSS.escape(text)}"]`), 3);
    if (wanted.label) add(all(wanted.tag, 4000).filter((el) => label(el) === wanted.label), 3);
    let best = null, most = 0, tied = false;
    for (const [el, base] of points) {
      const text = words(el, 80);
      const total = base + (wanted.label && label(el) === wanted.label ? 1.5 : 0) + (wanted.sample && shape(text) === shape(wanted.sample) ? 1.5 : 0) + (text && text === wanted.sample ? 0.5 : 0);
      if (total > most + 0.01) { best = el; most = total; tied = false; } else if (total > most - 0.01) tied = true;
    }
    // Two that are equally good: whichever it is, it may be the wrong one.
    if (!best || most < 3 || (tied && most < 5)) return null;
    if (wanted.kind !== "picture") return { value: value(best, wanted.kind) };
    best.scrollIntoView({ block: "center" });
    return { element: best };
  };
  return { describe, find };
})()
