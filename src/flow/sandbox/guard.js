// Holds back clicks and key presses that send, buy, publish or delete something, until it is
// decided. Runs in a world of its own inside every page while a cell of the agent runs.
(() => {
  const rules = { /* filled in by guard.py */ };
  if (globalThis.flowGuard) { Object.assign(flowGuard, { armed: true, rules }); return; }

  // On a button, one of these words is enough.
  const words = (...lists) => new RegExp(String.raw`(?<![\p{L}\p{N}])(${lists.flat().join("|")})(?![\p{L}\p{N}])`, "iu");
  const PAYS = [
    "buy", "purchase", "place (your |the |my )?order", "order( now| and pay)?", "pay", "pay now", "donate", "bid", "place bid", "checkout and pay", "complete (order|purchase|payment|checkout)", "transfer( .*)?", "withdraw", "wire",
    "(jetzt )?kaufen", "(jetzt |kostenpflichtig |zahlungspflichtig )?bestellen", "bestellung (abschicken|aufgeben)", "(jetzt )?(be)?zahlen", "spenden", "überweisen",
    "acheter", "commander", "payer", "faire un don", "comprar( ahora| agora)?", "pagar", "realizar pedido", "finalizar (compra|pedido)", "donar",
    "acquista", "compra", "paga", "ordina", "kopen", "betalen", "kup( teraz)?", "zamów( .*)?", "zapłać", "köp", "betala",
    "購入( .*)?", "注文( .*)?", "구매", "주문", "결제", "购买", "立即购买", "提交订单", "付款", "支付", "購買",
  ];
  // These cost something on some sites. Whether there is a price next to them tells.
  const MAY_PAY = [
    "subscribe", "start (my |your )?(free )?(trial|membership)", "upgrade( now)?", "book( now| it)?", "reserve", "complete booking", "confirm( .*)?", "submit( (order|payment|bid))?",
    "(jetzt )?buchen", "reservieren", "abonnieren", "bestätigen", "réserver", "s'abonner", "valider( .*)?", "confirmer( .*)?", "reservar", "suscribirse", "confirmar( .*)?", "assinar", "prenota", "conferma( .*)?", "abbonati",
    "boeken", "zarezerwuj", "potwierdź", "boka", "bekräfta", "予約", "예약", "预订", "預訂", "提交",
  ];
  const BUTTON = words(PAYS, MAY_PAY, [
    "send( .*)?", "submit( (application|request|review|form))?", "publish( .*)?", "post( (now|comment|reply|review|it))?", "tweet", "repost", "retweet", "reply( all)?", "comment", "share now", "apply now", "easy apply", "invite", "schedule send", "merge pull request", "create (pull request|account)", "sign up", "register", "join now",
    "delete( .*)?", "erase", "remove (account|user|member|item|card|address)", "cancel (order|subscription|booking|membership|plan|reservation)", "unsubscribe", "close account", "deactivate( .*)?", "empty trash",
    "(ab)?senden", "abschicken", "veröffentlichen", "posten", "antworten", "löschen", "kündigen", "stornieren", "registrieren", "bewerben",
    "envoyer", "publier", "répondre", "supprimer", "résilier", "annuler (la|ma) .*", "postuler",
    "enviar", "publicar", "responder", "eliminar", "borrar", "excluir", "apagar", "inscribirse",
    "invia", "pubblica", "rispondi", "elimina", "cancella",
    "versturen", "verzenden", "plaatsen", "verwijderen", "opzeggen",
    "wyślij", "opublikuj", "usuń", "skicka", "publicera", "radera",
    "送信", "投稿", "削除", "보내기", "삭제", "게시", "发送", "发布", "删除", "發送", "刪除",
  ]);
  const PAY = words(PAYS), PAY_PERHAPS = words(MAY_PAY);
  // A link normally only opens a page. These are the exceptions.
  const LINK = /\b(buy now|place (your )?order|order now|pay now|1-click|delete (my )?account|unsubscribe|jetzt kaufen|zahlungspflichtig bestellen|acheter maintenant|comprar ahora)\b/iu;
  const HARMLESS = /^(sort|order) by|sort order|filter|(^|\s)(copy|preview|view|show|track|find|search|history|details|help)(\s|$)|post(ed|s| code)|no,? thanks|not now|cookies?/iu;
  // What forms are left with that send nothing yet, or nothing new.
  const STEPS = words([
    "search", "find", "go", "next", "continue", "back", "previous", "log ?in", "sign ?in", "ok", "close", "cancel", "add to (cart|basket|bag)", "calculate", "translate", "check", "show", "apply", "reset", "clear",
    "suchen?", "finden", "weiter", "zurück", "anmelden", "einloggen", "schließen", "abbrechen", "in den (warenkorb|einkaufswagen)", "berechnen", "übersetzen", "prüfen", "anwenden",
    "(re)?chercher", "suivant", "continuer", "retour", "connexion", "se connecter", "fermer", "annuler", "ajouter au panier", "buscar", "siguiente", "continuar", "volver", "iniciar sesión", "cerrar", "cancelar", "añadir (al carrito|a la cesta)",
    "cerca", "avanti", "continua", "indietro", "accedi", "chiudi", "annulla", "aggiungi al carrello", "zoeken", "volgende", "doorgaan", "terug", "inloggen", "sluiten", "annuleren", "in winkelwagen",
    "szukaj", "dalej", "wstecz", "zaloguj", "zamknij", "anuluj", "sök", "nästa", "fortsätt", "tillbaka", "logga in", "stäng", "avbryt", "検索", "次へ", "戻る", "ログイン", "검색", "다음", "로그인", "搜索", "下一步", "登录",
  ]);
  const AMOUNT = /[€$£¥₹₩₺₽₴₪฿]|(?<!\p{L})(EUR|USD|GBP|CHF|JPY|CAD|AUD|NZD|SEK|NOK|DKK|PLN|CZK|HUF|RON|BRL|INR|TRY|ZAR|MXN|CNY|HKD|SGD|KRW)(?!\p{L})|\d\s?(kr|zł|Kč|Ft|lei|Fr)(?!\p{L})/u;

  const held = new Map();
  let last = 0, pass = null, passUntil = 0;
  const guard = globalThis.flowGuard = { armed: true, rules };

  const tidy = (text) => String(text || "").replace(/\s+/g, " ").trim();
  const label = (el) => tidy(el.innerText || el.value || el.getAttribute?.("aria-label") || el.title || el.querySelector?.("img[alt]")?.alt);
  const names = (el) => [...new Set([label(el), el.getAttribute?.("aria-label") || "", el.getAttribute?.("data-tooltip") || "", el.title || ""])].filter((name) => name && name.length <= 60);
  const matters = (el) => {
    if (!el) return "";
    const rule = el.matches("a:not([role=button])") ? LINK : BUTTON;
    const costs = (name) => PAY.test(name) || PAY_PERHAPS.test(name);
    return names(el).find((name) => rule.test(name) && !HARMLESS.test(name) && (!guard.rules.paying || costs(name))) || "";
  };
  const seen = (el) => el.getClientRects().length > 0;

  // -- what would be sent, and what it costs --

  const EDITABLE = "input, textarea, select, [contenteditable=''], [contenteditable=true], [role=textbox]";
  const SECRET = /pass|card|cvc|cvv|iban|secret|token|\bpin\b/i;

  const content = (el) => {
    if (el.type === "checkbox" || el.type === "radio") return el.checked ? "yes" : "";
    if (["hidden", "button", "submit", "image", "reset", "search"].includes(el.type)) return "";
    if (el.type === "file") return [...el.files].map((file) => file.name).join(", ");
    if (el.localName === "select") return tidy(el.selectedOptions[0]?.text);
    const text = tidy("value" in el ? el.value : el.innerText);
    return text && (el.type === "password" || SECRET.test(`${el.name} ${el.autocomplete} ${el.id}`)) ? "••••" : text;
  };
  const title = (el) => tidy(el.labels?.[0]?.innerText || el.getAttribute("aria-label") || el.placeholder || el.getAttribute("data-placeholder") || el.name || el.title) || "Text";
  const filled = (root) => [...root.querySelectorAll(EDITABLE)].filter((el) => seen(el) && content(el)).filter((el, _, all) => !all.some((other) => other !== el && other.contains(el)));

  /** The form around an element, or whatever else holds what the user would send. */
  const around = (el) => {
    const form = el.localName === "form" ? el : el.form || el.closest("form, dialog, [role=dialog]");
    if (form) return form;
    let area = el;
    for (let level = 0; area && level < 8; level++, area = area.parentElement) if (filled(area).length) return area;
    return null;
  };

  /** Lines with an amount of money, from the closest surroundings outwards. */
  const prices = (el) => {
    const levels = [];
    for (let area = el, count = 0; area && levels.length < 6; area = area.parentElement) {
      const lines = String(area.innerText || "").split("\n").map(tidy).filter(Boolean);
      const at = lines.flatMap((line, index) => (/\d/.test(line) && AMOUNT.test(line) ? [index] : []));
      if (at.length <= count) continue;
      count = at.length;
      levels.push(at.slice(0, 20).map((index) => [lines[index - 1] || "", lines[index]]));
    }
    return levels;
  };

  // -- holding back --

  const key = (name) => `${location.hostname} ${name.toLowerCase()}`;

  const hold = (event, kind, el, name, extra = {}, known = true) => {
    if (!event.cancelable) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    for (const other of held.values()) if (other.el === el && other.kind === kind) return; // it tries again
    const id = ++last, area = around(el);
    held.set(id, { kind, el, name, ...extra });
    globalThis.flowHold(JSON.stringify({
      id, kind, label: name, url: location.href, known, key: key(name),
      money: PAY.test(name) ? "yes" : PAY_PERHAPS.test(name) ? "maybe" : "",
      fields: area ? filled(area).slice(0, 8).map((one) => [title(one).slice(0, 60), content(one).slice(0, 300)]) : [],
      prices: prices(el),
    }));
  };
  const free = (el) => !guard.armed || typeof globalThis.flowHold !== "function" || (pass && performance.now() < passUntil && (pass === el || pass === el?.form || pass.form === el || pass.contains?.(el)));

  /** Whether a form may well send something, although no word on its button says so. */
  const doubtful = (form, name) => {
    if (!guard.rules.unknown || guard.rules.harmless.includes(key(name))) return false;
    if (STEPS.test(name) || HARMLESS.test(name)) return false;
    if (form.getAttribute("method")?.toLowerCase() === "get" || form.closest("[role=search]") || form.querySelector("[role=search], [type=search], [name=q]")) return false;
    if (form.querySelector("[type=password]")) return false; // somebody signs in
    return filled(form).length > 0;
  };

  addEventListener("click", (event) => {
    const path = event.composedPath().filter((node) => node instanceof Element);
    const el = path.find((node) => node.matches("button, input[type=submit], input[type=button], input[type=image], [role=button], [role=menuitem], a"));
    if (!el || free(el)) return;
    const name = matters(el);
    if (name) return hold(event, "click", el, name);
    // A button that does the work of a form by script. The page's own forms are seen below.
    const text = tidy(el.innerText), form = el.closest("form, dialog, [role=dialog]");
    if (text && form && el.matches("button[type=button], [role=button]") && !el.closest("[role=toolbar]") && !el.matches("[aria-haspopup], [aria-expanded], [aria-pressed]") && doubtful(form, text)) hold(event, "click", el, text, {}, false);
  }, true);

  addEventListener("submit", (event) => {
    const form = event.target;
    if (free(form)) return;
    const button = event.submitter || [...form.elements].find((el) => el.type === "submit" && seen(el));
    const name = matters(button);
    if (name) return hold(event, "submit", form, name, { button: event.submitter });
    const other = button ? names(button)[0] || "" : "";
    if (doubtful(form, other)) hold(event, "submit", form, other, { button: event.submitter }, false);
  }, true);

  // Enter in a message box, where a button to send it is close by.
  addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    const el = event.composedPath()[0];
    if (!(el instanceof HTMLElement) || !(el.isContentEditable || el.localName === "textarea") || free(el)) return;
    let area = el, name = "";
    for (let level = 0; area && level < 7 && !name; level++, area = area.parentElement) {
      for (const button of area.querySelectorAll("button, [role=button], input[type=submit]")) {
        if (seen(button) && (name = matters(button))) break;
      }
    }
    if (name) hold(event, "key", el, name, { combo: event.ctrlKey || event.metaKey });
  }, true);

  /** Let one of them happen, or forget it. */
  guard.resolve = (id, allowed) => {
    const item = held.get(id);
    held.delete(id);
    if (!item || !allowed) return Boolean(item);
    if (!item.el.isConnected) return false;
    pass = item.el;
    passUntil = performance.now() + 2500;
    if (item.kind === "click") item.el.click();
    else if (item.kind === "submit") item.el.requestSubmit(item.button?.isConnected ? item.button : undefined);
    else { item.el.focus(); return item.combo ? "combo" : "enter"; }
    return true;
  };
})();
