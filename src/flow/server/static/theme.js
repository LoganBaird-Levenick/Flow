// Runs before the page is drawn, so that it does not flash in the other theme.
try {
  const theme = localStorage.getItem("flow-theme");
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  // The page is in English until app.js has translated it: do not show that. See words.js.
  const language = localStorage.getItem("flow-language") || navigator.languages.find((code) => /^(en|de|es|fr|it|pt)\b/i.test(code)) || "en";
  if (!/^en\b/i.test(language)) {
    document.documentElement.dataset.wait = "";
    setTimeout(() => delete document.documentElement.dataset.wait, 3000);
  }
  if (localStorage.getItem("flow-sidebar") === "narrow") document.documentElement.dataset.sidebar = "narrow";
} catch { /* private mode */ }
