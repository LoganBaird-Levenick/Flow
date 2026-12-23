// Finds and fills sign-in forms. Runs in a world of its own inside the page, so that the page
// cannot replace what is used here. Each call checks where it is before it types anything.
(action, site, value) => {
  const LINK = /^(sign[ -]?in|log[ -]?in|sign in \/ .*|log in \/ .*|anmelden|einloggen|login|mein konto|connexion|se connecter|s'identifier|iniciar sesi[oó]n|acceder|entrar|ingresar|accedi|inloggen|logga in|log ind|logg inn|zaloguj( się)?|ログイン|로그인|登录|登入)$/iu;
  const OUT = /^(sign[ -]?out|log[ -]?out|logout|abmelden|ausloggen|se déconnecter|déconnexion|cerrar sesi[oó]n|salir|sair|esci|disconnetti|uitloggen|logga ut|log ud|logg ut|wyloguj( się)?|ログアウト|로그아웃|登出|退出(登录)?)$/iu;
  const NEXT = /^(sign[ -]?in|log[ -]?in|login|continue|next|submit|verify|confirm|anmelden|einloggen|weiter|bestätigen|connexion|se connecter|continuer|suivant|valider|iniciar sesi[oó]n|continuar|siguiente|entrar|acceder|accedi|avanti|continua|inloggen|volgende|verder|logga in|nästa|zaloguj( się)?|dalej|ログイン|次へ|로그인|다음|登录|登入|下一步)$/iu;

  const PASSKEY = /pass-?key|security key|sicherheitsschl[uü]ssel|hauptschl[uü]ssel|cl[eé] d'acc[eè]s|cl[eé] de s[eé]curit[eé]|(clave|llave) de (acceso|seguridad)|chave de (acesso|segurança)|chiave di (accesso|sicurezza)|toegangssleutel|lösennyckel|adgangsn[øo]g|passn[øo]kk?el|klucz (dostępu|bezpieczeństwa)|パスキー|패스키|通行密钥/iu;
  // Not those that make a new one
  const MAKES = /create|add|set up|new|register|learn|what|erstell|hinzuf|einricht|cr[eé]er|ajouter|crear|a[nñ]adir|criar|crea |aggiungi|maak|skapa|opret|utw[oó]rz/iu;

  const all = (selector, root = document, found = []) => {
    found.push(...root.querySelectorAll(selector));
    for (const element of root.querySelectorAll("*")) if (element.shadowRoot) all(selector, element.shadowRoot, found);
    return found;
  };
  const seen = (el) => {
    const box = el.getBoundingClientRect(), style = getComputedStyle(el);
    return box.width > 8 && box.height > 8 && style.visibility !== "hidden" && style.opacity !== "0" && !el.disabled && !el.closest("[inert], [aria-hidden=true]");
  };
  const text = (el) => (el.innerText || el.value || el.getAttribute("aria-label") || el.title || "").replace(/\s+/g, " ").trim();
  const about = (el) => [el.name, el.id, el.autocomplete, el.placeholder, el.getAttribute("aria-label"), ...[...(el.labels || [])].map((label) => label.innerText)].join(" ").toLowerCase();

  const inputs = all("input").filter((el) => seen(el) && !el.readOnly);
  const passwords = inputs.filter((el) => el.type === "password" && el.autocomplete !== "new-password");
  const plain = inputs.filter((el) => ["text", "email", "tel", "number", ""].includes(el.type) || el.autocomplete === "one-time-code");
  const isCode = (el) => el.autocomplete === "one-time-code" || (/\b(otp|totp|2fa|mfa|tfa)\b|one.?time|verification.?code|security.?code|authenticat|auth.?code|einmal|bestätigungscode|code de v/.test(about(el)) && !/zip|postal|promo|coupon/.test(about(el)));
  const single = plain.filter((el) => el.maxLength === 1);
  const codes = plain.filter(isCode).length ? plain.filter(isCode) : single.length >= 4 && single.length <= 8 ? single : [];
  const isUser = (el) => !codes.includes(el) && !/search|suche|query|newsletter|subscribe/.test(`${about(el)} ${el.type} ${el.form?.role || ""} ${el.form?.id || ""} ${el.form?.className || ""}`)
    && (/username|email|webauthn/.test(el.autocomplete) || el.type === "email" || /user|e-?mail|login|account|identifi|benutzer|kennung|kundennummer|usuario|correo|utilisateur|phone|mobile/.test(about(el)));
  const before = passwords[0] && plain.filter((el) => el.form === passwords[0].form && el.compareDocumentPosition(passwords[0]) & Node.DOCUMENT_POSITION_FOLLOWING && !codes.includes(el)).at(-1);
  const user = before || (passwords.length ? undefined : plain.find(isUser));
  const host = location.hostname.toLowerCase().replace(/\.$/, "");
  const secure = location.protocol === "https:" || ["localhost", "127.0.0.1"].includes(host);
  const here = secure && (host === site || host.endsWith(`.${site}`));

  const type = (el, content) => {
    el.focus();
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(el, content);
    el.dispatchEvent(new InputEvent("input", { bubbles: true, composed: true, inputType: "insertText", data: content }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  };

  const passkey = all("a, button, [role=button], [role=link], input[type=button], input[type=submit]").find((el) => seen(el) && PASSKEY.test(text(el)) && !MAKES.test(text(el)));

  if (action === "look") {
    const open = user || passwords[0] || codes[0];
    return {
      url: location.href, host, secure, here, ready: document.readyState !== "loading",
      user: Boolean(user), filled: Boolean(user?.value), password: passwords.length > 0, code: codes.length > 0,
      passkey: Boolean(passkey), offers: inputs.some((el) => /\bwebauthn\b/.test(el.autocomplete || el.getAttribute("autocomplete"))),
      link: !open && all("a, button, [role=button], [role=link]").some((el) => seen(el) && LINK.test(text(el))),
      // Usually in a menu that is closed, so it need not be visible
      out: !open && all("a, button, [role=menuitem]").some((el) => OUT.test(text(el) || el.textContent.trim()) || /\b(log|sign)[-_]?out\b/i.test(el.getAttribute("href") || "")),
      trouble: all("[role=alert], [aria-invalid=true], .error, .alert-danger, .flash-error").filter(seen).map(text).find((t) => t && t.length < 200) || "",
    };
  }
  if (!here) return false;
  if (action === "open") {
    all("a, button, [role=button], [role=link]").find((el) => seen(el) && LINK.test(text(el)))?.click();
  } else if (action === "passkey" && passkey) {
    passkey.click();
  } else if (action === "user" && user) {
    type(user, value);
  } else if (action === "password" && passwords[0]) {
    type(passwords[0], value);
  } else if (action === "code" && codes[0]) {
    if (codes.length >= 4) codes.forEach((el, i) => type(el, value[i] || "")); else type(codes[0], value);
  } else if (action === "submit") {
    const field = codes[0] || passwords[0] || user, form = field?.form;
    const buttons = all("button, input[type=submit], [role=button]", form || document).filter(seen);
    const button = buttons.find((el) => NEXT.test(text(el))) || (form && buttons.find((el) => el.type === "submit"));
    if (button) button.click(); else if (form) form.requestSubmit(); else return false;
  } else if (action === "clear") {
    for (const el of all("input[type=password]")) type(el, "");
  } else return false;
  return true;
}
