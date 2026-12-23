// What the extension's page and its background both need to talk to Flow.
import { t } from "./words.js";

/** Send something to Flow. The key opens nothing there but this. */
export async function post(flow, body) {
  let response;
  try {
    response = await fetch(`${flow.address}/api/import`, {
      method: "POST", credentials: "omit", body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${flow.token}` },
    });
  } catch {
    throw new Error(t`Flow does not answer at ${flow.address}. Is it running?`);
  }
  if (response.status === 401 || response.status === 403) throw new Error(t("Flow does not accept this code. Copy it again."));
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(answer.error || t`Flow answered with an error (${response.status}).`);
  return answer;
}

/** The permission for one site and everything below it. */
export function originsOf(site) {
  const host = /^[\d.]+$/.test(site) || !site.includes(".") ? site : `*.${site}`;
  return [`https://${host}/*`, `http://${host}/*`];
}
