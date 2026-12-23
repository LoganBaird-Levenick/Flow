// Tells what a site shows instead of the page that was asked for, or null.
//
// kind: "wait"    - Flow's own page, until the site may be asked again. See manners.py
//       "check"   - the site looks at the browser. This ends by itself.
//       "captcha" - a question for a person
//       "limit"   - too many pages in a short time
//       "refused" - no, without a way in
// whole: nothing else can be done on the page. Otherwise it is, for example, part of a form.
(status, checked) => {
  const wait = document.querySelector('meta[name="flow-wait"]');
  if (wait) return { kind: "wait", by: "", whole: true, until: Number(wait.content) || 0 };
  if (!/^https?:/.test(location.href) || !document.body) return null;

  const text = (document.body.innerText || "").replace(/\s+/g, " ").trim();
  const all = `${document.title}\n${text.slice(0, 3000)}`;
  const small = text.length < 1200;
  const answer = (kind, by, whole) => ({ kind, by, whole, until: 0 });

  const visible = (element) => {
    const box = element.getBoundingClientRect(), style = getComputedStyle(element);
    if (box.width < 40 || box.height < 30 || box.bottom < 0 || box.right < 0) return false;
    for (let at = element; at; at = at.parentElement) {
      if (Number(getComputedStyle(at).opacity) < 0.1) return false;
    }
    return style.visibility !== "hidden" && style.display !== "none";
  };
  const shown = (selector) => [...document.querySelectorAll(selector)].find(visible);
  const filled = (name) => [...document.getElementsByName(name)].some((field) => field.value);
  // Something that lies over the middle of the window, so that nothing below it can be used.
  const covers = (element) => {
    const middle = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
    return !!middle && (element === middle || element.contains(middle));
  };

  // Who asks, what it looks like, and the field that is filled in once somebody has answered.
  const PUZZLES = [
    ["reCAPTCHA", 'iframe[src*="/recaptcha/"][src*="/bframe"]', ""],
    ["reCAPTCHA", 'iframe[src*="/recaptcha/"]:not([src*="size=invisible"], [src*="/bframe"])',
      "g-recaptcha-response"],
    ["hCaptcha", 'iframe[src*="hcaptcha.com/"]', "h-captcha-response"],
    ["Cloudflare", 'iframe[src*="challenges.cloudflare.com/"], .cf-turnstile', "cf-turnstile-response"],
    ["DataDome", 'iframe[src*="captcha-delivery.com/"]', ""],
    ["HUMAN", "#px-captcha, .px-captcha-container", ""],
    ["Amazon", 'awswaf-captcha, form[action*="validateCaptcha"]', ""],
    ["Arkose Labs", 'iframe[src*="arkoselabs.com/"], iframe[src*="funcaptcha.com/"]', "fc-token"],
    ["GeeTest", ".geetest_popup_box, .geetest_box, .geetest_widget", ""],
    ["DuckDuckGo", ".anomaly-modal__modal", ""],
    ["Google", 'form[action*="/sorry/"], #captcha-form', ""],
    ["", 'img[src*="captcha" i], input[name*="captcha" i]:not([type=hidden])', ""],
  ];
  const looking = /^just a moment|checking (if the site|your browser)|verifying (you are|your browser)|security checkpoint|ddos-guard/i;
  const human = /(verify|confirm|prove|check).{0,30}\b(human|robot)|not a robot|unusual traffic|are you a (human|robot)/i;
  const scripts = 'script[src*="/cdn-cgi/challenge-platform/"], #challenge-form, #challenge-running, #challenge-container';
  const blocked = status === 403 || status === 429 || status === 503 || status === 405;

  for (const [by, selector, field] of PUZZLES) {
    const puzzle = shown(selector);
    if (!puzzle || (field && filled(field))) continue;
    const asked = selector.includes("/bframe") || by === "DuckDuckGo" || by === "Google";
    const whole = asked || checked || (small && (blocked || human.test(all) || looking.test(all))) ||
      (covers(puzzle) && !puzzle.closest("form"));
    return answer("captcha", by, !!whole);
  }
  // Without anything to press yet, so it may still pass by itself.
  if (checked || (small && (looking.test(all) || (blocked && document.querySelector(scripts))))) {
    return answer("check", document.querySelector(scripts) ? "Cloudflare" : "", true);
  }
  if (small && human.test(all)) return answer("captcha", "", true);
  if (!small) return null;
  if (status === 429 || /too many requests|rate[- ]limit|requests? (has|have) been throttled/i.test(all)) {
    return answer("limit", "", true);
  }
  const no = /access (to this (page|site) )?(is |has been )?(denied|forbidden|blocked)|(you|ip)( address)? (have|has) been blocked|automated (access|requests|queries)|\b(ro)?bots? (are|is) not allowed/i;
  if ((status === 403 || status === 451) || (blocked && no.test(all))) return answer("refused", "", true);
  return null;
}
