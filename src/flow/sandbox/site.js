// What is wrong with a page, as far as the page itself can tell. Used by check_site().
(phone) => {
  const words = (el) => (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 60);
  const seen = (el) => { const box = el.getBoundingClientRect(); return box.width > 1 && box.height > 1 && getComputedStyle(el).visibility !== "hidden"; };
  const name = (el) => `<${el.localName}${el.id ? ` id="${el.id}"` : el.classList[0] ? ` class="${el.classList[0]}"` : ""}>`;
  if (phone) {
    const width = document.documentElement.clientWidth; // innerWidth grows with what is too wide
    const wide = document.documentElement.scrollWidth - width;
    let cause = "";
    if (wide > 4) {
      const out = [...document.body.querySelectorAll("*")].filter((el) => seen(el) && el.getBoundingClientRect().right > width + 4);
      const inner = out.filter((el) => !out.some((other) => other !== el && el.contains(other)));
      cause = inner[0] ? `${name(inner[0])}${words(inner[0]) ? ` “${words(inner[0])}”` : ""}` : "";
    }
    const texts = [...document.body.querySelectorAll("p, li, td, a, span")].filter((el) => seen(el) && words(el).length > 15 && !el.children.length);
    const tiny = texts.filter((el) => parseFloat(getComputedStyle(el).fontSize) < 11);
    return { wide: Math.max(0, wide), cause, tiny: texts.length && tiny.length > texts.length / 4 ? words(tiny[0]) : "" };
  }
  const meta = (name) => document.querySelector(`meta[name="${name}" i]`)?.content?.trim() || "";
  const label = (el) => el.getAttribute("aria-label") || el.getAttribute("aria-labelledby") || el.title || el.labels?.length || el.placeholder || words(el) || el.querySelector?.("img[alt]:not([alt='']), svg title") || el.value;
  const images = [...document.images];
  const timing = performance.getEntriesByType("navigation")[0];
  const secure = location.protocol === "https:";
  return {
    title: document.title.trim(), description: meta("description"), viewport: meta("viewport"), lang: document.documentElement.lang,
    robots: meta("robots"), headings: [...document.querySelectorAll("h1")].filter(seen).map(words),
    broken: images.filter((img) => img.complete && !img.naturalWidth && (img.currentSrc || img.src)).map((img) => img.currentSrc || img.src),
    unnamed: images.filter((img) => seen(img) && !img.hasAttribute("alt") && img.width > 24).map((img) => img.currentSrc || img.src),
    fields: [...document.querySelectorAll("input:not([type=hidden], [type=submit], [type=button]), select, textarea")].filter((el) => seen(el) && !label(el)).map(name),
    buttons: [...document.querySelectorAll("button, a[href]")].filter((el) => seen(el) && !label(el)).map((el) => `${name(el)}${el.href ? ` to ${el.href}` : ""}`),
    links: [...document.querySelectorAll("a[href]")].map((a) => [a.href, words(a)]).filter(([href]) => /^https?:/.test(href)),
    anchors: [...document.querySelectorAll('a[href^="#"]')].filter((a) => a.hash.length > 1 && !document.getElementById(decodeURIComponent(a.hash.slice(1))) && !document.getElementsByName(a.hash.slice(1)).length).map((a) => a.hash),
    open: secure ? [...document.querySelectorAll('img[src^="http:"], script[src^="http:"], link[rel=stylesheet][href^="http:"], form[action^="http:"]')].map((el) => el.src || el.href || el.action) : [],
    first: timing ? Math.round(timing.responseStart) : 0, whole: timing ? Math.round(timing.loadEventEnd || timing.domContentLoadedEventEnd) : 0,
    heavy: performance.getEntriesByType("resource").filter((one) => one.transferSize > 1_000_000).map((one) => [one.name, one.transferSize]),
    weight: performance.getEntriesByType("resource").reduce((sum, one) => sum + (one.transferSize || 0), timing?.transferSize || 0),
  };
}
