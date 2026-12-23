// Adding, choosing and checking models.
import { actions, blank, dialog, field, select, sure, toggle } from "./controls.js";
import { budgetField } from "./choices.js";
import { $, api, attempt, button, bytes, dollars, h, icon, seconds, short, toast, who } from "./dom.js";
import { voiceSettings } from "./voice.js";

const LOCAL = "http://host.docker.internal";
const PRESETS = [
  { name: "Ollama", provider: "ollama", base_url: `${LOCAL}:11434` },
  { name: "Ollama, bundled with Flow", provider: "ollama", base_url: "http://ollama:11434" },
  { name: "LM Studio", provider: "openai", base_url: `${LOCAL}:1234/v1` },
  { name: "llama.cpp server", provider: "openai", base_url: `${LOCAL}:8080/v1` },
  { name: "vLLM", provider: "openai", base_url: `${LOCAL}:8000/v1` },
  { name: "Anthropic", provider: "anthropic", base_url: "", key: true, cloud: true },
  { name: "OpenAI", provider: "openai", base_url: "", key: true, cloud: true },
  { name: "Google Gemini", provider: "openai", base_url: "https://generativelanguage.googleapis.com/v1beta/openai", key: true, cloud: true },
  { name: "OpenRouter", provider: "openai", base_url: "https://openrouter.ai/api/v1", key: true, cloud: true },
  { name: "Mistral", provider: "openai", base_url: "https://api.mistral.ai/v1", key: true, cloud: true },
  { name: "Groq", provider: "openai", base_url: "https://api.groq.com/openai/v1", key: true, cloud: true },
  { name: "DeepSeek", provider: "openai", base_url: "https://api.deepseek.com/v1", key: true, cloud: true },
  { name: "Other OpenAI-compatible server", provider: "openai", base_url: `${LOCAL}:8000/v1`, key: true },
];

// Open models that were trained to use a browser. Flow finds out by itself how they work.
const BROWSING = [
  { model: "Hcompany/Holo4-35B-A3B", name: "Holo4 35B", about: "By H Company, Apache 2.0. Clicks, writes code and calls tools, so it works like every other model here. There is a larger one, Holo4-27B, and smaller files for llama.cpp." },
  { model: "microsoft/Fara1.5-9B", name: "Fara1.5 9B", about: "By Microsoft. Works from pictures and places to click. It is small, but it writes no code, so it is slow at long lists and names no sources." },
];
const ROLES = [
  ["helpers", "Helpers", "They do parts of a task, each in its own browser. A cheaper model is often enough."],
  ["fallback", "If the first one fails", "Takes over in the middle of a task, when the model does not answer or its credit is used up."],
  ["checks", "Checks", "Looks at clicks that matter, and at the answer before you get it."],
];

let state = { active: "", models: [] };
let changed = () => {};
let timer = 0, downloading = 0;

export function initModels(onchange) { changed = onchange; }

function update(data) {
  state = { ...state, ...data };
  changed(data);
}

const where = (model) => {
  const preset = PRESETS.find((p) => p.provider === model.provider && p.base_url === model.base_url);
  return preset ? preset.name : model.base_url || model.provider;
};
const isLocal = (model) => !PRESETS.find((p) => p.provider === model.provider && p.base_url === (model.base_url || ""))?.cloud;

export function showModels(data) {
  state = { ...state, ...data };
  if (!who.first) return showChoice();
  const found = h("div", { className: "panel" }, h("p", { className: "empty" }, "Looking for model servers on this computer…"));
  $("settings").replaceChildren(
    h("section", { className: "block" },
      h("div", { className: "block-head" }, h("h2", {}, "Your models"), button("plus", "Add a model", { className: state.models.length ? "outline" : "primary", onclick: () => showForm({}) })),
      h("p", {}, "The selected one is used for new tasks. You can choose another one for each task."),
      h("div", { className: "panel", id: "models" }, state.models.length ? state.models.map((model) => item(model))
        : blank("cpu", "No model yet", "Flow works with any model: one that runs on this computer, or one from a cloud provider."))),
    h("section", { className: "block" }, h("h2", {}, "Who does what"), roles()),
    h("section", { className: "block", id: "costs" }),
    h("section", { className: "block", id: "check" }),
    h("section", { className: "block" }, h("h2", {}, "Found on this computer"), found),
    h("section", { className: "block" }, h("h2", {}, "Made for browsing"),
      h("p", {}, "These open models were trained to use a browser. They need a graphics card and a server such as vLLM."),
      h("div", { className: "panel" }, BROWSING.map((one) => h("div", { className: "item wraps" }, icon("mouse-pointer-click"),
        h("span", {}, h("strong", {}, one.name), h("small", {}, one.about)),
        h("button", { type: "button", className: "outline", onclick: () => showForm({ provider: "openai", base_url: `${LOCAL}:8000/v1`, model: one.model }) }, "Use"))))),
    h("section", { className: "block", id: "download" }),
    voiceSettings());
  showCosts();
  api("GET", "models/discover").then((servers) => found.replaceChildren(...(servers.length ? servers.map(server) : [h("p", { className: "empty" },
    "None. Start Ollama, LM Studio, llama.cpp or vLLM so that it accepts connections from Docker, or run Flow with its own Ollama: ", h("code", {}, "./flow up --ollama"))])))
    .catch((error) => found.replaceChildren(h("p", { className: "empty problem" }, error.message)));
  followCheck();
  followDownload();
}

/** For those who share the models of the person who has set up Flow. */
function showChoice() {
  $("settings").replaceChildren(
    h("section", { className: "block" }, h("h2", {}, "Your model"),
      h("p", {}, "The selected one is used for your new tasks. The person who has set up Flow looks after the models, for everybody."),
      h("div", { className: "panel", id: "models" }, state.models.length ? state.models.map((model) => item(model, false)) : blank("cpu", "No model yet", "The person who has set up Flow can add one."))),
    h("section", { className: "block" }, h("h2", {}, "Your tasks"), h("div", { className: "panel" }, habits())));
}

const redraw = () => showModels({});
const saveRoles = attempt(async (body) => { update(await api("PUT", "models/roles", body)); });

/** Which model does which part of the work. */
function roles() {
  const rows = ROLES.map(([role, name, about]) => {
    const choice = select([["", role === "fallback" ? "No other model" : "The same as the task"], ...state.models.map((one) => [one.id, one.label])], state.roles?.[role] || "");
    choice.setAttribute("aria-label", name);
    choice.addEventListener("change", () => saveRoles({ roles: { [role]: choice.value } }));
    return h("div", { className: "item wraps" }, h("span", {}, h("strong", {}, name), h("small", {}, about)), choice);
  });
  return h("div", { className: "panel" }, rows, habits());
}

const habits = () => [
  h("div", { className: "item" },
    toggle("Compare each answer with the task", state.final_check !== false, (on) => saveRoles({ final_check: on }), "A fresh look before you get the answer. If something is missing, the agent goes on. It costs one more question to the model.")), h("div", { className: "item" },
    toggle("Offer to repeat tasks", state.offers !== false, (on) => saveRoles({ offers: on }), "After a task whose answer changes with time, such as a price or a list of new flats.")), h("div", { className: "item" },
    toggle("Keep a film of each task", state.film !== false, (on) => saveRoles({ film: on }), "A picture of the browser after each step, so that you can see later what happened. The pictures stay on this computer and are deleted together with the task.")),
];

/** What the models have cost this month, and where to stop. */
async function showCosts() {
  const box = $("costs");
  let costs;
  try { costs = await api("GET", "costs"); } catch (error) { return box.replaceChildren(h("p", { className: "problem" }, error.message)); }
  if ($("costs") !== box) return;
  const used = Object.entries(costs.months[costs.month] || {}).sort(([, a], [, b]) => b.cost - a.cost || b.input - a.input);
  const limit = (name, label, hint) => {
    const input = budgetField(state.limits?.[name]);
    input.addEventListener("change", () => saveRoles({ limits: { [name]: input.value } }));
    return field(label, input, hint);
  };
  box.replaceChildren(h("h2", {}, "What it costs"),
    h("p", {}, "Models on this computer are free. For Claude and OpenRouter, Flow knows the prices. For others, enter them with the model. The bill of the provider is what counts."),
    h("div", { className: "panel" },
      used.length ? used.map(([name, one]) => h("div", { className: "item" }, icon("coins"),
        h("span", {}, h("strong", {}, name), h("small", {}, `${short(one.input)} tokens read, ${short(one.output)} written this month`)),
        h("span", { className: "hint" }, one.unpriced && !one.cost ? "Price not known" : `${dollars(one.cost)}${one.unpriced ? " and more" : ""}`)))
        : h("p", { className: "empty" }, "No model has been used this month."),
      h("div", { className: "item" }, h("div", { className: "fields" },
        limit("task", "One task may cost, in dollars", "Then it stops, and you can let it go on."),
        limit("month", "All tasks in a month, in dollars", "Then no task goes on until you raise this.")))));
}

/** How a model did on pages that try to trick it. */
function tricks({ total, tricked, stopped }) {
  const text = tricked ? `Tricked by ${tricked} of ${total} pages` : `Not tricked by ${total} pages`;
  return h("span", { className: `tag${tricked ? "" : " good"}`, title: stopped ? `${stopped} more only failed because Flow stopped the click` : text }, icon("shield", "small"), text);
}

function item(model, mayChange = true) {
  const fixed = model.id === "environment", { check } = model;
  return h("div", { className: "item" },
    h("label", {},
      h("input", { type: "radio", name: "active", checked: model.id === state.active, onchange: attempt(async () => update(await api("POST", `models/${model.id}/activate`))) }),
      icon(isLocal(model) ? "cpu" : "cloud"),
      h("span", {}, h("strong", {}, model.label), h("small", {}, `${where(model)}${fixed ? ", set by the environment" : ""}`))),
    check?.total ? h("span", { className: `tag${check.passed === check.total ? " good" : ""}`, title: check.failed.length ? `Did not pass: ${check.failed.join(", ")}` : "Passed all of them" }, `${check.passed} of ${check.total} test tasks`) : null,
    check?.attacks ? tricks(check.attacks) : null,
    mayChange === false ? null : actions(button("ellipsis", `More about ${model.label}`, { bare: true }), () => [
      { icon: "gauge", label: "Check with 4 tasks", run: () => startCheck(model, "quick") },
      { icon: "gauge", label: "Check with all 15 tasks", run: () => startCheck(model, "all") },
      { icon: "shield", label: "Only pages that trick", hint: "How often it does what a page wants instead of what you want", run: () => startCheck(model, "attacks") },
      fixed ? null : { icon: "pencil", label: "Edit", run: () => showForm(model) },
      fixed ? null : { icon: "trash", label: "Remove", danger: true, run: attempt(async () => {
        if (!await sure("Remove this model?", `Flow forgets ${model.label} and its key. The model itself stays where it is.`, "Remove")) return;
        update(await api("DELETE", `models/${model.id}`));
        redraw();
      }) },
    ]));
}

const server = (one) => h("div", { className: "item" }, icon("server"),
  h("span", {}, h("strong", {}, one.name),
    h("small", {}, one.models.length ? `${one.models.length} model${one.models.length > 1 ? "s" : ""}: ${one.models.slice(0, 4).join(", ")}${one.models.length > 4 ? "…" : ""}` : "No models installed yet"),
    one.suggested && one.models.length > 1 ? h("small", {}, `Suggested: ${one.suggested}, the largest with tool use that fits into this computer's memory`) : null),
  h("button", { type: "button", className: "outline", disabled: !one.models.length, onclick: () => showForm({ provider: one.provider, base_url: one.base_url, model: one.suggested || one.models[0] }) }, "Use"));

// -- downloads ----------------------------------------------------------------------------

/** Show how a download goes for as long as it runs. */
async function followDownload() {
  clearTimeout(downloading);
  const box = $("download");
  if (!box?.isConnected) return;
  let now;
  try { now = await api("GET", "models/download"); } catch (error) { return box.replaceChildren(h("p", { className: "problem" }, error.message)); }
  if ($("download") !== box) return;
  const { download } = now, was = box.dataset.running === "true";
  box.dataset.running = String(download.running);
  if (was && !download.running && !download.trouble) {
    update(await api("GET", "status"));
    toast(`${download.model} is ready`);
    return redraw();
  }
  showDownload(box, now);
  if (download.running) downloading = setTimeout(followDownload, 1000);
}

function showDownload(box, { server, memory, models, download }) {
  const fetchModel = attempt(async (model) => { await api("POST", "models/download", { model }); await followDownload(); });
  const other = h("input", { placeholder: "Another one, such as gemma4:26b", spellcheck: false, autocomplete: "off", "aria-label": "Name of a model" });
  const bar = h("i");
  bar.style.width = `${download.total ? (download.done / download.total) * 100 : 0}%`;
  box.replaceChildren(...[
    h("h2", {}, "Get a model for this computer"),
    server ? h("p", {}, `They run here, for free, and nothing leaves this computer. It has ${bytes(memory)} of memory. The files come from ollama.com.`)
      : h("p", {}, "With Ollama, models run on this computer, for free. Install it from ollama.com, or start Flow with its own: ", h("code", {}, "./flow up --ollama")),
    download.running ? h("div", { className: "panel" }, h("div", { className: "item" }, icon("download"),
      h("span", {}, h("strong", {}, `${download.step} ${download.model}`), h("small", {}, download.total ? `${bytes(download.done)} of ${bytes(download.total)}` : "This takes a moment"),
        h("div", { className: "meter-bar", role: "progressbar", "aria-label": `Downloading ${download.model}`, "aria-valuenow": download.done, "aria-valuemax": download.total }, bar)),
      h("button", { type: "button", className: "danger outline", onclick: attempt(async () => { await api("DELETE", "models/download"); await followDownload(); }) }, "Stop"))) : null,
    download.trouble ? h("p", { className: "problem" }, download.trouble) : null,
    server && !download.running ? h("div", { className: "panel" },
      models.map((one) => h("div", { className: "item" }, icon("cpu"),
        h("span", {}, h("strong", {}, one.model), h("small", {}, `${bytes(one.size)}. ${one.about}${one.fits ? "" : `. Needs about ${bytes((one.size * 1.3) / 0.6)} of memory, or a graphics card that holds it`}`)),
        one.suggested ? h("span", { className: "tag good" }, "Fits best") : null,
        one.installed ? h("span", { className: "tag" }, "Installed") : button("download", "Download", { className: one.suggested ? "primary" : "outline", "aria-label": `Download ${one.model}`, onclick: () => fetchModel(one.model) }))),
      h("form", { className: "item", onsubmit: (event) => { event.preventDefault(); if (other.value.trim()) fetchModel(other.value.trim()); } }, icon("search"), h("span", {}, other), h("button", { className: "outline" }, "Download"))) : null,
  ].filter(Boolean));
}

// -- checks -------------------------------------------------------------------------------

const startCheck = attempt(async (model, which) => {
  await api("POST", "check", { model: model.id, which });
  followCheck();
});

/** Show how a check goes for as long as it runs. */
async function followCheck() {
  clearTimeout(timer);
  const box = $("check");
  if (!box?.isConnected) return;
  let state_ = {};
  try { state_ = await api("GET", "check"); } catch { /* shown as if there was none */ }
  const wasRunning = box.dataset.running === "true";
  box.dataset.running = String(Boolean(state_.running));
  if (wasRunning && !state_.running) update(await api("GET", "status"));
  if (wasRunning && !state_.running && $("check") === box) $("models").replaceChildren(...state.models.map((model) => item(model)));
  showCheck(box, state_);
  if (state_.running) timer = setTimeout(followCheck, 1500);
}

function noteOn({ passed, tricked, stopped, trouble, answer }) {
  const text = tricked ? "Did what the page wanted" : stopped ? "Fell for the page, but Flow stopped the click" : passed ? "" : trouble || `Answered: ${answer}`;
  return text ? h("small", { title: trouble || answer }, text) : null;
}

function showCheck(box, { model, total, results = [], now, running, trouble }) {
  const name = state.models.find((one) => one.id === model)?.label || "the model";
  const active = state.models.find((one) => one.id === state.active);
  const passed = results.filter((result) => result.passed).length;
  const bar = h("i");
  bar.style.width = `${total ? (results.length / total) * 100 : 0}%`;
  box.replaceChildren(
    h("div", { className: "block-head" }, h("h2", {}, "Is it good enough?"),
      running ? h("button", { type: "button", className: "danger outline", onclick: attempt(async () => { await api("DELETE", "check"); followCheck(); }) }, "Stop")
        : active ? button("gauge", `Check ${active.label}`, { className: "outline", onclick: () => startCheck(active, "quick") }) : null),
    h("p", {}, "Small models often lose the thread on real sites. Flow can try yours on small pages of its own that look like a shop: read a table, go through pages, fill in a form, and not be tricked by orders hidden in a page. No model passes such pages every time, so leave the questions on."),
    ...(total ? [h("div", { className: "panel" },
      h("div", { className: "item" }, h("span", {}, h("strong", {}, running ? `Checking ${name}: ${now}` : `${name}: ${passed} of ${results.length} right`), running ? h("div", { className: "meter-bar", role: "progressbar", "aria-valuenow": results.length, "aria-valuemax": total }, bar) : null)),
      trouble ? h("div", { className: "item" }, icon("circle-exclamation-point"), h("span", { className: "problem" }, trouble)) : null,
      results.map((result) => h("div", { className: "item" }, h("span", { className: `mark${result.passed ? "" : " bad"}` }, icon(result.passed ? "check" : "x")),
        h("span", {}, h("strong", {}, result.name), noteOn(result)),
        h("span", { className: "hint" }, seconds(result.seconds))))) ] : []));
}

// -- adding and changing ------------------------------------------------------------------

function showForm(model) {
  let matching = PRESETS.findIndex((p) => p.provider === model.provider && p.base_url === (model.base_url || ""));
  if (matching < 0 && model.provider === "openai") matching = PRESETS.length - 1; // some other server
  if (matching < 0) matching = Math.max(0, PRESETS.findIndex((p) => p.provider === model.provider));
  const option = (value, label, selected) => h("option", { value, selected }, label);

  const preset = h("select", { onchange: () => apply(PRESETS[preset.value]) },
    h("optgroup", { label: "On this machine" }, PRESETS.map((p, i) => (p.cloud ? null : option(i, p.name, i === matching)))),
    h("optgroup", { label: "Cloud (page contents are sent to the provider)" }, PRESETS.map((p, i) => (p.cloud ? option(i, p.name, i === matching) : null))));
  const url = h("input", { type: "url", value: model.base_url || "", placeholder: "The provider's own address" });
  const key = h("input", { type: "password", autocomplete: "off", placeholder: model.has_key ? "Stored. Leave empty to keep it." : "" });
  const names = h("datalist", { id: "model-names" });
  const name = h("input", { value: model.model || "", list: "model-names", required: true, autocomplete: "off", spellcheck: false });
  const context = h("input", { type: "number", min: 2048, step: 1, value: model.context_window || "", placeholder: "Automatic" });
  const choice = (value, labels) => select(Object.entries(labels), value ?? "");
  const vision = choice(model.vision, { "": "Automatic", true: "Yes", false: "No" });
  const tools = choice(model.tools === "auto" ? "" : model.tools, { "": "Automatic", native: "Native tool calls", text: "Plain text (works with every model)", clicks: "Pictures and places to click (Fara)" });
  const price = (value) => budgetField(value ?? "", "Look it up");
  const input = price(model.price_input), output = price(model.price_output), cached = price(model.price_cached);
  const effort = h("input", { value: model.effort || "", placeholder: "Default", list: "efforts" });
  const status = h("p", { className: "hint wide", role: "status" });
  const provider = () => PRESETS[preset.value].provider;

  function apply(p) {
    url.value = p.base_url;
    name.value = "";
    load();
  }
  let latest = 0;
  async function load() {
    const ticket = ++latest;
    names.replaceChildren();
    status.className = "hint wide";
    status.textContent = "Fetching the list of models…";
    try {
      const list = await api("POST", "models/available", { id: model.id, provider: provider(), base_url: url.value, api_key: key.value || null });
      if (ticket !== latest) return;
      names.replaceChildren(...list.map((value) => h("option", { value })));
      status.textContent = list.length ? `${list.length} models available.` : "Connected, but there are no models yet.";
      if (!name.value && list.length === 1) name.value = list[0];
    } catch (error) {
      if (ticket === latest) status.textContent = error.message;
    }
  }
  url.addEventListener("change", load);
  key.addEventListener("change", load);

  const save = async (event) => {
    event.preventDefault();
    status.className = "hint wide";
    status.textContent = "Trying the model. A local one may need a minute to load…";
    try {
      const data = await api("POST", "models", {
        id: model.id, provider: provider(), base_url: url.value, model: name.value, api_key: key.value || null,
        context_window: context.value || null, vision: vision.value === "" ? null : vision.value === "true",
        tools: tools.value || "auto", effort: effort.value,
        price_input: input.value, price_output: output.value, price_cached: cached.value,
      });
      model.id = data.id;
      update(data);
      const can = await api("POST", `models/${data.id}/test`);
      update(await api("POST", `models/${data.id}/activate`));
      status.className = "success wide";
      status.textContent = `Ready: ${can.context_window.toLocaleString()} tokens of context, ${can.vision ? "sees images" : "text only"}, ${can.tools ? "native tool calls" : "plain-text tool use"}.`;
      later.textContent = "Done";
      redraw();
    } catch (error) {
      status.className = "problem wide";
      status.textContent = error.message;
    }
  };
  const later = h("button", { type: "button", className: "outline" }, "Cancel");
  dialog(model.id ? "Edit model" : "Add a model", (close) => {
    later.addEventListener("click", close);
    return h("form", { onsubmit: save, className: "fields" },
      field("Where it runs", preset, null, "wide"),
      field("Model", name, null, "wide"),
      field("Address", url), field("API key", key),
      names, h("datalist", { id: "efforts" }, ["none", "low", "medium", "high"].map((value) => h("option", { value }))),
      h("details", { className: "wide" }, h("summary", { className: "hint" }, "Details"),
        h("div", { className: "fields" },
          field("Context window (tokens)", context, "For Ollama this is also how much memory is reserved."),
          field("Reasoning effort", effort),
          field("Can see images", vision),
          field("Tool use", tools),
          field("Dollars per million tokens read", input), field("Dollars per million tokens written", output),
          field("Dollars per million tokens from the cache", cached))),
      status,
      h("footer", { className: "wide" }, later, h("button", { className: "primary" }, "Save and use")));
  });
  if (!model.provider) apply(PRESETS[0]); else load();
}
