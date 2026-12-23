// Notices what the user does on a page, and says it in the words of Playwright.
// `engine` is Playwright's own code for finding elements. It gives the shortest name that fits only one.
// All of this runs in a world of its own, which the page cannot see.
((engine, tell) => {
  const FIELD = "input:not([type=button], [type=submit], [type=reset], [type=image], [type=checkbox], [type=radio], [type=file], [type=range], [type=color]), textarea";
  const TICK = "input[type=checkbox], input[type=radio]";
  const LOGIN = /user|login|e-?mail|account/i;
  const DOUBLE_MS = 800; // Enter in a field also clicks the button of its form
  const known = new WeakMap();
  const tidy = (text, most) => (text || "").replace(/\s+/g, " ").trim().slice(0, most);

  const locator = (el, view = engine) => view.utils.asLocator("python", view.generateSelectorSimple(el));
  const named = (el) => {
    if (known.has(el)) return known.get(el);
    let label = "";
    try { label = engine.utils.getElementAccessibleNameText(el, false); } catch { /* it has none */ }
    const found = { locator: locator(el), label: tidy(label || el.getAttribute("placeholder") || el.getAttribute("title") || (el.matches(FIELD) ? el.name : el.innerText), 80), tag: el.localName };
    known.set(el, found);
    return found;
  };
  /** Where this frame is in the page, from the outside in. */
  const frame = () => {
    if (window === top) return null;
    let own = "";
    try { if (window.frameElement && window.parent === top) own = locator(window.frameElement); } catch { /* it is of another site */ }
    let depth = 0;
    for (let at = window; at !== top; at = at.parent) depth++;
    return { own, name: window.name, url: location.href, depth };
  };
  const say = (kind, el, more = {}) => {
    try { tell(JSON.stringify({ kind, ...(el ? named(el) : {}), ...more, url: location.href, frame: frame() })); } catch { /* the page is going away */ }
  };

  const target = (event) => { const el = event.composedPath()[0]; return el?.nodeType === 1 ? el : el?.parentElement; };
  const editable = (el) => { while (el?.parentElement?.isContentEditable) el = el.parentElement; return el?.isContentEditable ? el : null; };
  const secret = (el) => el.type === "password" || el.dataset.flowSecret || /password|one-time-code|^cc-/.test(el.autocomplete || "");
  const listen = (type, react) => window.addEventListener(type, (event) => { if (event.isTrusted && target(event)) react(event, target(event)); }, { capture: true, passive: true });
  let entered = 0;

  listen("click", (event, clicked) => {
    if (event.button !== 0 || editable(clicked)) return;
    const el = clicked.closest("a[href], button, [role=button], [role=link], [role=tab], [role=option], [role^=menuitem], summary, input, select, textarea, label") || clicked;
    if (event.detail === 0 && Date.now() - entered < DOUBLE_MS) return;
    if (el.matches(TICK) || el.matches("select, input[type=file]") || (el.matches(FIELD) && !el.readOnly)) return; // what comes of it is told below
    if (el.matches("label") && el.control) return;
    say(event.detail === 2 ? "double" : "click", el === clicked || el.matches("a, button, summary, label, [role]") ? el : clicked);
  });
  // A page may turn a password into plain text to show it. It stays a secret.
  listen("focusin", (event, el) => { if (el.type === "password") el.dataset.flowSecret = "1"; });
  listen("input", (event, el) => {
    const text = editable(el);
    if (text) return say("fill", text, { value: text.innerText });
    if (!el.matches(FIELD)) return;
    if (secret(el)) return say("secret", el, { card: /^cc-/.test(el.autocomplete || "") });
    say("fill", el, { value: el.value, login: el.type === "email" || /username|email/.test(el.autocomplete || "") || LOGIN.test(`${el.name} ${el.id}`) });
  });
  listen("change", (event, el) => {
    if (el.matches(TICK)) say(el.checked ? "tick" : "untick", el);
    else if (el.matches("select")) say("choose", el, { values: [...el.selectedOptions].map((option) => tidy(option.label, 200)) });
    else if (el.matches("input[type=file]")) say("file", el, { values: [...el.files].map((file) => file.name) });
    else if (el.matches("input[type=range], input[type=color]")) say("fill", el, { value: el.value });
  });
  let waiting = null; // Enter was pressed: it either sends the text or starts a new line
  listen("keydown", (event, el) => {
    if (event.key !== "Enter" || event.isComposing || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return;
    const text = editable(el);
    if (!text && !el.matches(FIELD)) return; // a button gets a click
    entered = Date.now();
    if (!text && el.localName === "input") return say("enter", el);
    waiting = text || el;
    setTimeout(() => { if (waiting) say("enter", waiting); waiting = null; });
  });
  listen("beforeinput", (event) => { if (/^insert(LineBreak|Paragraph)$/.test(event.inputType)) waiting = null; });
})
