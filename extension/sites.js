// Which cookies belong to which site, and which of them look like a login.

// Endings under which everybody can register a name, such as bbc.co.uk.
const SECOND = new Set(["ac", "asn", "co", "com", "edu", "gob", "gouv", "gov", "govt", "ltd", "mil", "ne", "net", "nom", "or", "org", "plc", "sch"]);

/** example.com for www.example.com, and bbc.co.uk for www.bbc.co.uk. */
export function siteOf(host) {
  host = host.replace(/^\./, "");
  if (/^[\d.]+$/.test(host) || host.includes(":")) return host; // an address
  const parts = host.split(".");
  const two = parts.length > 2 && parts.at(-1).length === 2 && SECOND.has(parts.at(-2));
  return parts.slice(two ? -3 : -2).join(".");
}

/** Something that only the server can read, and long enough for a secret. */
const isLogin = (cookie) => cookie.httpOnly && cookie.value.length >= 16;

/** [{site, cookies, login}], those with a login first. */
export function sitesOf(cookies) {
  const sites = new Map();
  for (const cookie of cookies) {
    // What another site keeps while you are on this one belongs to this one.
    const top = cookie.partitionKey?.topLevelSite;
    const name = top ? siteOf(new URL(top).hostname) : siteOf(cookie.domain);
    if (!sites.has(name)) sites.set(name, { site: name, cookies: [], login: false });
    const site = sites.get(name);
    site.cookies.push(cookie);
    site.login ||= !top && isLogin(cookie);
  }
  return [...sites.values()].sort((a, b) => b.login - a.login || a.site.localeCompare(b.site));
}

/** Bookmarks as Flow takes them: names, addresses and folders, without anything else. */
export function bookmarksOf(tree) {
  const clean = (nodes) => (nodes || []).flatMap((node) => {
    if (node.url) return /^(https?|ftp|file):/.test(node.url) ? [{ title: node.title, url: node.url }] : [];
    const children = clean(node.children);
    return children.length ? [{ title: node.title, children }] : [];
  });
  const [bar, ...rest] = tree[0]?.children || [];
  return { bar: clean(bar?.children), other: rest.flatMap((folder) => clean(folder.children)) };
}

export const count = (nodes) => nodes.reduce((sum, node) => sum + (node.url ? 1 : count(node.children)), 0);

/** The address and the key in a connection code, or nothing. */
export function readCode(text) {
  try {
    const url = new URL(text.trim());
    const token = url.hash.slice(1);
    if (/^https?:$/.test(url.protocol) && /^[\w-]{20,}$/.test(token)) return { address: url.origin, token };
  } catch { /* not an address */ }
  return null;
}
