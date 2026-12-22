// Holds back clicks and key presses that send, buy, publish or delete something, until the user
// has agreed. Runs in a world of its own inside every page while a cell of the agent runs.
(() => {
  if (globalThis.flowGuard) { flowGuard.armed = true; return; }

  // On a button, one of these words is enough.
  const BUTTON = new RegExp(String.raw`(?<![\p{L}\p{N}])(${[
    "buy", "purchase", "place (your |the |my )?order", "order( now| and pay)?", "pay", "pay now", "donate", "subscribe", "start (my |your )?(free )?(trial|membership)", "upgrade( now)?", "bid", "place bid", "book( now| it)?", "reserve", "checkout and pay", "complete (order|purchase|booking|payment|checkout)", "confirm( .*)?",
    "send( .*)?", "submit( (application|request|review|order|form|payment|bid))?", "publish( .*)?", "post( (now|comment|reply|review|it))?", "tweet", "repost", "retweet", "reply( all)?", "comment", "share now", "apply now", "easy apply", "invite", "schedule send", "merge pull request", "create (pull request|account)", "sign up", "register", "join now",
    "delete( .*)?", "erase", "remove (account|user|member|item|card|address)", "cancel (order|subscription|booking|membership|plan|reservation)", "unsubscribe", "close account", "deactivate( .*)?", "transfer( .*)?", "withdraw", "wire", "empty trash",
    "(jetzt )?kaufen", "(jetzt |kostenpflichtig |zahlungspflichtig )?bestellen", "bestellung (abschicken|aufgeben)", "(jetzt )?(be)?zahlen", "(jetzt )?buchen", "reservieren", "spenden", "abonnieren", "überweisen", "(ab)?senden", "abschicken", "veröffentlichen", "posten", "antworten", "löschen", "kündigen", "stornieren", "bestätigen", "registrieren", "bewerben",
    "acheter", "commander", "payer", "envoyer", "publier", "répondre", "supprimer", "réserver", "s'abonner", "valider( .*)?", "confirmer( .*)?", "résilier", "annuler (la|ma) .*", "postuler",
    "comprar( ahora| agora)?", "pagar", "realizar pedido", "enviar", "publicar", "responder", "eliminar", "borrar", "reservar", "suscribirse", "confirmar( .*)?", "excluir", "apagar", "finalizar (compra|pedido)", "assinar", "inscribirse",
    "acquista", "compra", "paga", "ordina", "invia", "pubblica", "rispondi", "elimina", "cancella", "prenota", "conferma( .*)?", "abbonati",
    "kopen", "bestellen", "betalen", "versturen", "verzenden", "plaatsen", "verwijderen", "boeken", "opzeggen",
    "kup( teraz)?", "zamów( .*)?", "zapłać", "wyślij", "opublikuj", "usuń", "zarezerwuj", "potwierdź",
    "köp", "betala", "skicka", "publicera", "radera", "boka", "bekräfta",
    "購入( .*)?", "注文( .*)?", "送信", "投稿", "削除", "予約", "구매", "주문", "결제", "보내기", "삭제", "게시", "예약", "购买", "立即购买", "提交订单", "付款", "支付", "发送", "发布", "删除", "提交", "预订", "預訂", "購買", "發送", "刪除",
  ].join("|")})(?![\p{L}\p{N}])`, "iu");
  // A link normally only opens a page. These are the exceptions.
  const LINK = /\b(buy now|place (your )?order|order now|pay now|1-click|delete (my )?account|unsubscribe|jetzt kaufen|zahlungspflichtig bestellen|acheter maintenant|comprar ahora)\b/iu;
  const HARMLESS = /^(sort|order) by|sort order|filter|(^|\s)(copy|preview|view|show|track|find|search|history|details|help)(\s|$)|post(ed|s| code)|no,? thanks|not now|cookies?/iu;

  const held = new Map();
  let last = 0, pass = null, passUntil = 0;
  const guard = globalThis.flowGuard = { armed: true };

  const label = (el) => (el.innerText || el.value || el.getAttribute?.("aria-label") || el.title || el.querySelector?.("img[alt]")?.alt || "").replace(/\s+/g, " ").trim();
  const names = (el) => [...new Set([label(el), el.getAttribute?.("aria-label") || "", el.getAttribute?.("data-tooltip") || "", el.title || ""])].filter((name) => name && name.length <= 60);
  const matters = (el) => {
    if (!el) return "";
    const rule = el.matches("a:not([role=button])") ? LINK : BUTTON;
    return names(el).find((name) => rule.test(name) && !HARMLESS.test(name)) || "";
  };
  const seen = (el) => el.getClientRects().length > 0;

  const hold = (event, kind, el, name, extra = {}) => {
    if (!event.cancelable) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    for (const other of held.values()) if (other.el === el && other.kind === kind) return; // it tries again
    const id = ++last;
    held.set(id, { kind, el, name, ...extra });
    globalThis.flowHold(JSON.stringify({ id, kind, label: name, url: location.href }));
  };
  const free = (el) => !guard.armed || typeof globalThis.flowHold !== "function" || (pass && performance.now() < passUntil && (pass === el || pass === el?.form || pass.form === el || pass.contains?.(el)));

  addEventListener("click", (event) => {
    const path = event.composedPath().filter((node) => node instanceof Element);
    const el = path.find((node) => node.matches("button, input[type=submit], input[type=button], input[type=image], [role=button], [role=menuitem], a"));
    if (!el || free(el)) return;
    const name = matters(el);
    if (name) hold(event, "click", el, name);
  }, true);

  addEventListener("submit", (event) => {
    const form = event.target;
    if (free(form)) return;
    const button = event.submitter || [...form.elements].find((el) => el.type === "submit" && seen(el));
    const name = matters(button);
    if (name) hold(event, "submit", form, name, { button: event.submitter });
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
