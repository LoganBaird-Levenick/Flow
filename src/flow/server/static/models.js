// The page for adding and choosing models.
import { $, api, attempt, h } from "./dom.js";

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

let state = { active: "", models: [], sandbox: null };
let changed = () => {};

export function initModels(onchange) { changed = onchange; }

function update(data) {
  state = { ...state, ...data };
  changed(data);
}

export function showModels(data) {
  state = { ...state, ...data };
  showList();
}

function render(title, ...body) {
  $("models").replaceChildren(h("header", { className: "page-head" }, h("h1", { id: "models-title" }, title)), ...body.flat().filter(Boolean));
}

/** What this installation consists of. */
function machine() {
  const { sandbox } = state;
  if (!sandbox) return h("p", { className: "problem" }, "The sandbox is not running. See ./flow logs.");
  const on = (value) => (value === "on" ? "On" : "Off");
  const facts = [
    ["Browser", sandbox.chrome.replace("Chrome/", "Chromium ")],
    ["Browsers at the same time", `Up to ${sandbox.max_browsers}`, "Depends on the memory of the sandbox. Set FLOW_SANDBOX_MEMORY or FLOW_MAX_BROWSERS to change it."],
    ["Browser's own sandbox", sandbox.chrome_sandbox ? "On" : "Not available", sandbox.chrome_sandbox ? "" : "This host does not allow it, so only the container separates web pages from the system. See docs/security.md."],
    ["Your local network", sandbox.firewall === "on" ? "Out of reach for browsers and Python" : "Reachable"],
    ["Internet access of Python", on(sandbox.repl_network)],
  ];
  return h("dl", { className: "facts-list" }, facts.map(([name, value, hint]) => h("div", {}, h("dt", {}, name), h("dd", {}, value, hint ? h("small", {}, hint) : null))));
}

function where(model) {
  const preset = PRESETS.find((p) => p.provider === model.provider && p.base_url === model.base_url);
  return preset ? preset.name : model.base_url || model.provider;
}

function showList() {
  const found = h("div", {}, h("p", { className: "hint" }, "Looking for model servers on this machine…"));
  render("Models",
    h("section", {},
      state.models.length ? null : h("p", {}, "Flow works with any model. Choose one that runs on this machine, or one from a cloud provider."),
      state.models.map((model) => h("div", { className: "model" },
        h("label", {},
          h("input", { type: "radio", name: "active", checked: model.id === state.active, onchange: attempt(async () => update(await api("POST", `models/${model.id}/activate`))) }),
          h("span", {}, model.label, h("small", {}, `${where(model)}${model.id === "environment" ? ", set by the environment" : ""}`))),
        model.id === "environment" ? null : h("button", { className: "quiet", onclick: () => showForm(model) }, "Edit"))),
      h("button", { className: state.models.length ? "outline" : "primary", onclick: () => showForm({}) }, "Add a model")),
    h("section", {}, h("h2", {}, "Found on this computer"), found),
    h("section", {}, h("h2", {}, "This installation"), machine()));
  api("GET", "models/discover").then((servers) => {
    found.replaceChildren(...(servers.length ? servers.map((server) => h("div", { className: "model" },
      h("span", {}, server.name, h("small", {}, server.models.length ? `${server.models.length} model${server.models.length > 1 ? "s" : ""}: ${server.models.slice(0, 4).join(", ")}${server.models.length > 4 ? "…" : ""}` : "no models installed yet")),
      h("button", { className: "outline", disabled: !server.models.length, onclick: () => showForm({ provider: server.provider, base_url: server.base_url, model: server.models[0] }) }, "Use")))
      : [h("p", { className: "hint" }, "None found. Start Ollama, LM Studio, llama.cpp or vLLM so that it accepts connections from Docker, or run Flow with its own Ollama: ./flow up --ollama")]));
  }).catch((error) => found.replaceChildren(h("p", { className: "problem" }, error.message)));
}

function showForm(model) {
  let matching = PRESETS.findIndex((p) => p.provider === model.provider && p.base_url === (model.base_url || ""));
  if (matching < 0 && model.provider === "openai") matching = PRESETS.length - 1; // some other server
  if (matching < 0) matching = Math.max(0, PRESETS.findIndex((p) => p.provider === model.provider));
  const field = (label, input, hint, wide) => h("label", { className: wide ? "wide" : "" }, label, input, hint ? h("span", { className: "hint" }, hint) : null);
  const option = (value, label, selected) => h("option", { value, selected }, label);

  const preset = h("select", { onchange: () => apply(PRESETS[preset.value]) },
    h("optgroup", { label: "On this machine" }, PRESETS.map((p, i) => (p.cloud ? null : option(i, p.name, i === matching)))),
    h("optgroup", { label: "Cloud (page contents are sent to the provider)" }, PRESETS.map((p, i) => (p.cloud ? option(i, p.name, i === matching) : null))));
  const url = h("input", { type: "url", value: model.base_url || "", placeholder: "The provider's own address" });
  const key = h("input", { type: "password", autocomplete: "off", placeholder: model.has_key ? "Stored. Leave empty to keep it." : "" });
  const names = h("datalist", { id: "model-names" });
  const name = h("input", { value: model.model || "", list: "model-names", required: true, autocomplete: "off", spellcheck: false });
  const context = h("input", { type: "number", min: 2048, step: 1, value: model.context_window || "", placeholder: "Automatic" });
  const choice = (value, labels) => h("select", {}, Object.entries(labels).map(([v, label]) => option(v, label, v === String(value ?? ""))));
  const vision = choice(model.vision, { "": "Automatic", true: "Yes", false: "No" });
  const tools = choice(model.tools === "auto" ? "" : model.tools, { "": "Automatic", native: "Native tool calls", text: "Plain text (works with every model)" });
  const effort = h("input", { value: model.effort || "", placeholder: "Default", list: "efforts" });
  const status = h("p", { className: "hint", role: "status" });
  const done = h("a", { className: "button outline", href: "#/", hidden: true }, "Start a task");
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
    status.className = "hint";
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
    status.className = "hint";
    status.textContent = "Trying the model. A local one may need a minute to load…";
    try {
      const data = await api("POST", "models", {
        id: model.id, provider: provider(), base_url: url.value, model: name.value, api_key: key.value || null,
        context_window: context.value || null, vision: vision.value === "" ? null : vision.value === "true",
        tools: tools.value || "auto", effort: effort.value,
      });
      model.id = data.id;
      update(data);
      const can = await api("POST", `models/${data.id}/test`);
      update(await api("POST", `models/${data.id}/activate`));
      status.className = "success";
      status.textContent = `Ready: ${can.context_window.toLocaleString()} tokens of context, ${can.vision ? "sees images" : "text only"}, ${can.tools ? "native tool calls" : "plain-text tool use"}.`;
      done.hidden = false;
    } catch (error) {
      status.className = "problem";
      status.textContent = error.message;
    }
  };
  const remove = attempt(async () => { update(await api("DELETE", `models/${model.id}`)); showList(); });

  render(model.id ? "Edit model" : "Add a model", h("form", { onsubmit: save, className: "fields" },
    field("Where it runs", preset, null, true),
    field("Address", url),
    field("API key", key),
    field("Model", name, null, true),
    names, h("datalist", { id: "efforts" }, ["none", "low", "medium", "high"].map((value) => h("option", { value }))),
    h("details", { className: "wide" }, h("summary", { className: "hint" }, "Details"),
      h("div", { className: "fields" },
        field("Context window (tokens)", context, "For Ollama this is also how much memory is reserved."),
        field("Reasoning effort", effort),
        field("Can see images", vision),
        field("Tool use", tools))),
    h("div", { className: "wide row" }, status, done),
    h("div", { className: "wide row" },
      h("button", { className: "primary" }, "Save and use"),
      h("button", { type: "button", className: "quiet", onclick: showList }, "Back"),
      model.id ? h("button", { type: "button", className: "danger", onclick: remove }, "Remove") : null)));
  if (!model.provider) apply(PRESETS[0]); else load();
}
