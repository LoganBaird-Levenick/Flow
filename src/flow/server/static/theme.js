// Runs before the page is drawn, so that it does not flash in the other theme.
try {
  const theme = localStorage.getItem("flow-theme");
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  if (localStorage.getItem("flow-sidebar") === "narrow") document.documentElement.dataset.sidebar = "narrow";
} catch { /* private mode */ }
