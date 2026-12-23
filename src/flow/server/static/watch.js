// Watch a part of a page: click it in the live window, and a routine reads it again and again.
import { NOTIFY } from "./choices.js";
import { dialog, field, segments, select } from "./controls.js";
import { api, attempt, button, h, icon, toast } from "./dom.js";
import { scheduleFields, zone } from "./schedule.js";
import { table } from "./tables.js";

/** A button for a live window. `root` is where the hint appears. */
export function watchButton(browser, root) {
  const node = button("scan-search", "Watch a part of this page", { bare: true, onclick: attempt(async () => {
    if (node.stop) return node.stop();
    const hint = h("div", { className: "picking", role: "status" }, icon("mouse-pointer-click"), h("span", {}, "Click the price, table or picture that you want to watch."), h("button", { type: "button", className: "outline", onclick: () => node.stop() }, "Cancel"));
    const over = () => { node.stop = null; hint.remove(); node.classList.remove("on"); removeEventListener("keydown", escape); };
    const escape = (event) => { if (event.key === "Escape") node.stop(); };
    node.stop = () => { over(); api("DELETE", `browsers/${browser}/pick`).catch(() => {}); };
    node.classList.add("on");
    addEventListener("keydown", escape);
    root.append(hint);
    try {
      const found = await api("POST", `browsers/${browser}/pick`);
      if (node.stop && !found.stopped) choose(browser, found);
    } finally { if (node.isConnected || hint.isConnected) over(); }
  }) });
  return node;
}

function choose(browser, found) {
  dialog("Watch this", (close) => {
    let chosen = found.choices[0];
    const host = new URL(found.url).hostname.replace(/^www\./, "");
    const view = h("div", { className: "picked" });
    const title = h("input", { required: true, maxLength: 120 });
    const schedule = scheduleFields({ every: 60 });
    const tell = select([], "changes"), limit = h("input", { type: "number", step: "any", placeholder: "Amount", "aria-label": "Amount", required: true });
    const arrange = () => { limit.hidden = !/below|above/.test(tell.value); limit.disabled = limit.hidden; };
    tell.addEventListener("change", arrange);
    const show = () => {
      const { clues, value, picture, number } = chosen;
      view.replaceChildren(picture ? h("img", { src: `data:image/jpeg;base64,${picture}`, alt: "The part of the page" }) : "",
        clues.kind === "picture" || !value ? h("p", { className: "hint" }, "Flow tells you when it looks different.") : clues.kind === "text" ? h("p", {}, value) : h("div", { className: "scroll" }, table(value.slice(0, 5)), value.length > 5 ? h("p", { className: "hint" }, `and ${value.length - 5} more`) : null));
      title.value = `${(clues.label || (clues.kind === "text" ? value : "") || "Picture").split("\n")[0].slice(0, 50)} on ${host}`;
      tell.replaceChildren(...[...NOTIFY.slice(0, 1), ...(number ? [["below", "When it is below…"], ["above", "When it is above…"]] : []), ...NOTIFY.slice(1)].map(([value, name]) => h("option", { value }, name)));
      arrange();
    };
    const which = segments("What to watch", found.choices.map((one, i) => [String(i), one.name]), "0", (key) => { chosen = found.choices[Number(key)]; show(); });
    show();
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const limited = !limit.hidden;
      const routine = await api("POST", `browsers/${browser}/watch`, {
        url: found.url, clues: chosen.clues, title: title.value, schedule: schedule.value, zone: zone(),
        notify: limited ? "changes" : tell.value, alert: limited ? { when: tell.value, limit: limit.value } : null,
      });
      close();
      toast(`Flow watches “${routine.title}”`, "scan-search");
      location.hash = `#/routines/${routine.id}`;
    }) },
      found.choices.length > 1 ? h("div", { className: "wide" }, which) : null,
      h("div", { className: "wide" }, view),
      field("Name", title, null, "wide"), field("Look", schedule, null, "wide"),
      field("Tell me", h("div", { className: "row" }, tell, limit), null, "wide"),
      h("p", { className: "hint wide" }, "A small script does this, without a model. It opens the page anew each time, so it sees what the address shows, not what you have typed or filtered. If the part moves, Flow looks for it, and if it is gone, the agent does."),
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, "Cancel"), h("button", { className: "primary" }, "Watch")));
  });
}
