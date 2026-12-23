# Development

## The code

```
src/flow/
  server/          the control plane, runs in the `server` container
    app.py         web server: API, event streams, VNC relay
    access.py      the door: who gets in; devices.py: their keys, and codes for new ones
    agent.py       the agent loop
    team.py        splits a task: helpers for its parts, and their reports
    fleet.py       which task works in which browser
    walls.py       what to do when a site wants a pause or a person; search.py: a service for searches
    routines.py    tasks that repeat: schedule, scripts, what is new since the last time
    people.py      several people: one server each, with own folders, that share models and limits
    history.py     all results of routines, for charts and files; daily.py: the page of the day
    watch.py       makes a routine from a part of a page that the user has clicked
    show.py        makes a routine from what the user has done once in the live window
    alerts.py      tells the user, by ntfy, email or webhook; push.py: on their devices
    telegram.py    tasks and answers by a bot in Telegram; chat_text.py: Markdown for it
    voice.py       speech instead of typing; ears.py: the process that understands it
    vault.py       saved passwords and passkeys
    handed.py      the page that the extension hands over
    details.py     name, address and the like, for forms
    mailbox.py     one-time codes from the user's mail; managers.py: logins from Bitwarden
    cipher.py      encrypts passwords and keys before they are written to the disk
    choices.py     what can be chosen for a task, and how each choice is checked
    installation.py  backup.py, downloads.py: backups, clean-up, fetching models
    importer.py    reads what browsers and password managers export
    mcp.py         Flow as an MCP server, for the version of July 2026 and for older ones
    services.py    other programs whose tools the agent may use; mcp_client.py, oauth.py: how to reach them
    check.py       small tasks that show what a model can do
    attacks.py     those whose pages try to trick it
    review.py      the second look at a step, money.py what it costs, safety.py what you allowed
    finish.py      the look at an answer before the user gets it; sources.py: where its facts are from
    costs.py       tokens and prices of models, and the limits; bench.py: lists of tasks from outside
    plan.py        what the agent wants to do, for the user to agree to before the start
    film.py        pictures of each step; page.py: a result as one file; examples.py: tasks to start from
    everyday.py    the API for these, and for looking into files
    rows.py        one task for every row of a table; scripts.py: runs and tries scripts, also of routines
    notes.py       what works on which site
    personal.py, automation.py   the API for logins and settings, and for routines and alerts
    prompts.py     everything the model is told
    sessions.py    conversations and how they are stored
    sandbox.py     client for the sandbox's socket
    models/        one adapter per protocol: ollama, openai_compat, anthropic
      text_tools.py  tool calls as plain text, for models that do not support them
      clicks.py      pictures and places to click, for models that work only like that
    languages.py   the same texts in another language, for alerts and Telegram
    static/        the interface: plain JavaScript modules, no build step
      words.js       the languages of the interface; languages/*.json: the texts
      app.js         pages and what they share; home.js, routines.js, logins.js, …: one each
      controls.js    menus, dialogs, fields; icons.js: made by scripts/icons.mjs
      chat.js        a conversation, from its stream of events
      windows.js     live pictures of browsers; watch.js: click a part of a page to watch it
      show.js        the list of steps beside the live window, while the user shows a task
      chart.js       values over time; script.js: the editor for scripts of routines
      answer.js      what can be done with an answer; film.js, viewer.js: watch a task, look into files
      people.js      who shares this Flow, and going to another place of one's own
      rows.js        the table that Flow works through; notes.js: notes on sites; services.js: calendars
                     and other programs
      sw.js          shows alerts when Flow is not open
  sandbox/         runs next to Chrome, in the `sandbox` container
    daemon.py      control API on a Unix socket
    desktop.py     the browsers: starts, supervises and removes Xvnc, Openbox and Chrome
    people.py      a place for each person after the first: own browsers, users and folders
    kernels.py     starts, interrupts and replaces REPL processes
    kernel.py      the REPL process itself
    lockdown.py    system call filter for the REPL
    tools.py       goto(), click(), read() and the other functions in the REPL
    chrome.py      gets regular Chrome from Google, and looks for a newer one
    manners.py     one pace for each site, and pauses that sites ask for; courtesy.py: the same for
                   requests without a browser; wall.js: tells a block, a check or a CAPTCHA from a page
    passes.py      which sites have seen that there is a person
    page.js        turns a page into text with numbered controls
    quotes.py, quote.js    cite(): finds words on a page and takes a picture; traffic.py: data()
    guard.py, guard.js     hold back clicks until the user agrees; sensitive.py: banks and the like
    fence.py       sites that a task may only read; pages.py: what these build on
    worlds.py      where Flow's scripts run in a page, so that the page does not notice them
    details.py     fills in forms with what the user has saved about themselves
    parts.py, part.js      finds a part of a page again, by clues from when it was clicked
    recorder.py, recorder.js   writes down what the user does, as locators that find the same again
    site_check.py, site.js   goes through a website and writes a report about its faults
    signin.py, signin.js   sign in with a saved password while no code of the agent runs
    frozen.py              closes tabs that no longer respond, as they would keep the agent out
    passkeys.py    Chrome's virtual security key, with the passkeys that Flow keeps
    preview.py     looks into PDFs, pictures and tables; viewer.py: runs it, and prints pages as PDF
    settings.py    the user's browser settings, as policies and preferences of Chrome
    lighter/       an extension without code: the networks for ads that the browsers leave out
    bridge.py      makes Playwright's async API synchronous and interruptible. It is Patchright's here
  cli.py           the `flow` command
docker/            Dockerfile, entrypoint and firewall of the sandbox, seccomp profile;
                   machine.sh and guest.sh for the sandbox in a virtual machine;
                   extension.py packs the ad blocker, as regular Chrome installs it by policy only
extension/         hands over the open page, and copies logins, bookmarks and settings from the user's browser into Flow;
                   fresh.js sends picked logins again when they change
scripts/words.py   lists the texts of the interface, and what a language is missing
scripts/icons.mjs  picks the icons that the interface uses from Lucide
scripts/app_icons.py   draws the icons for the home screen
flow               starts and stops everything, on the user's computer
install.sh         fetches what is needed for that, without the source
server.json        the entry for the public list of MCP servers
stores/, flow-browser/, umbrel-app-store.yml   for home servers, see below
.github/workflows/ tests, and the ready-made images
```

Some decisions that are not obvious:

- **The history is append-only.** Changing earlier messages would invalidate prompt caches, and some
  reasoning models reject changed histories. When the context window fills up, the whole history is
  replaced by a summary; the REPL keeps its variables.
- **The page state comes by itself.** After a cell that used the browser, the model gets the new
  state without asking. That saves a step each time.
- **A mark is only given for words that are on the page.** `cite()` compares letters, digits and what
  belongs to numbers, so a wrong price is refused, and a different quotation mark is not. The agent
  cannot make up a source, but it can put a mark behind the wrong sentence.
- **The look at the answer does not see the pages.** It finds gaps, not errors. What it finds goes back
  to the agent at most twice, so the two cannot argue for ever.
- **Element ids are stable** as long as an element exists, so a model that uses an id from two
  steps ago usually still hits the right one.
- **The REPL talks to Chrome directly** over the DevTools protocol. The server only says which
  browser a REPL belongs to.
- **A helper is a session like any other**, with a parent. It has the same prompt and tools as a
  single agent, but cannot delegate further. While helpers work, the lead lends them its own browser,
  so a task never uses more browsers than you chose.
- **A finished task keeps its browsers for ten minutes**, for a look or a follow-up. They are closed
  earlier when another task needs the room.
- **Nobody switches on `Runtime.enable`.** A page can tell that somebody listens to its console. So
  the browser is driven by Patchright, and what watches a page (clicks held back, the recorder) lives
  in worlds of its own. `tests/gate.py` is a website that notices such things, counts visits and wants
  to see CAPTCHAs. Try changes on that one, never on somebody's real site.
- **Pauses are waited for in the REPL**, not in the agent loop. Flow answers for the site with a page of
  its own until it may be asked again, so a script needs no code for this and a loop simply takes longer.
- **Chrome is not in the images**, as only Google may pass it on. `chrome.py` unpacks the package
  beside the one that runs, tries it, and switches over when the main browser has nothing open.
- **Browsers are numbered slots.** Number 3 always has the users `browser3` and `agent3`, the display
  `:4` and port 9225. So the firewall rules and users can be fixed when the container starts.

## Tests

You need Python 3.12 or later, [uv](https://docs.astral.sh/uv/), Node 20 or later, and Chrome or
Chromium. Without Chrome, the browser tests are skipped.

```bash
uv sync --all-extras
```

```bash
uv run pytest -n 4
```

```bash
node --test tests/*.mjs
```

```bash
uv run ruff check . && uv run ruff format --check .
```

`tests/test_ui.py` clicks through the interface with a model that plays back a script. The tests in
`tests/test_docker.py` check a running Flow from the inside: the firewall, the users and their
rights, what browsers can see of each other, downloads, the live view. Start it, then:

```bash
FLOW_TEST_DOCKER=1 uv run pytest tests/test_docker.py
```

GitHub runs all of this after each push, on Linux with Intel and ARM processors, and all but the
Docker part on macOS. On Windows it tries the script only.

## The images

`.github/workflows/images.yml` builds the images for both kinds of processors after each change of
`main`, and once a week for the newest Chromium, which works until Chrome is there. It starts and tests them before it publishes them
as `ghcr.io/loganbaird-levenick/flow-server` and `flow-sandbox`. Chromium is the last layer that
apt installs. It is fetched again when the build argument `FLOW_FRESH` changes, which is what
`./flow update` does.

To publish a new version, change it in `pyproject.toml`, `server.json` and the two files for home
servers. A test makes sure that they agree.

## Home servers

- **umbrelOS**: this repository is a community app store. People add its address under *App Store →
  Community App Stores*. The app is in `flow-browser`.
- **CasaOS and ZimaOS**: `stores/casaos/Apps/Flow` has the form that their
  [app store](https://github.com/IceWhaleTech/CasaOS-AppStore) wants. To add Flow there, copy it into
  a fork and open a pull request. Until then, *Install a customized app* takes the file as it is.

Both start the server as root, because they create its data folder as root. It takes the folder over
and gives up root before it does anything else, see `take_over()` in `cli.py`.

### A public benchmark

`flow bench` reads a list of tasks in JSON, has a model do them, and judges the answers. It works on
the open web, takes hours, and costs money with a cloud model, so start small. Tasks need a `task`, and
can have an `id` and an `answer`. Results are kept in the data folder after each task, without the
texts, and the same list goes on where it stopped.

For the [Browser Use benchmark](https://github.com/browser-use/benchmark), clone it, set it up as its
README says, and pass its tasks on. They are encrypted so that no model learns them; this way they are
never written to the disk:

```bash
uv run python -c "import json; from evaluation import load_tasks; print(json.dumps(load_tasks('BU_Bench_V1')))" | ../Flow/flow bench --limit 5 --budget 1
```

The judge is the model that you chose for checks, with a verdict of right or wrong. The published
tables use judges of their own, so compare your models with each other rather than with those tables.
Nothing is ever paid for, and nobody is there to solve CAPTCHAs, so some tasks cannot be passed.

## Working on it

`./flow up` rebuilds what changed. Dependencies are in a layer of their own, so after the first time
this takes seconds. For changes to the interface only, mount the source over the installed copy with
a `docker-compose.override.yml`:

```yaml
services:
  server:
    volumes:
      - ./src/flow/server/static:/usr/local/lib/python3.13/site-packages/flow/server/static:ro
```

noVNC is added when the image is built, so with this mount the live view needs a copy in
`src/flow/server/static/vendor/novnc` (ignored by git). The address and version are in
`docker/Dockerfile`.

## Icons

`static/icons.js` holds only the icons that are used. To add one, write its
[Lucide](https://lucide.dev/icons) name into the list in `scripts/icons.mjs`, unpack the npm package
`lucide-static` somewhere, and run:

```bash
node scripts/icons.mjs path/to/lucide-static
```

## Languages

The code holds the English text, and the translation is looked up by it. In JavaScript, write
`` t`Open ${site}` `` or `plural(count, "one file", "{0} files")`; text in the HTML needs nothing. The
server speaks English, and `said()` translates that where it is shown, so an error can be raised with a
plain sentence. Texts for the model stay English.

The translations are in `static/languages/<code>.json` and, for the extension, in
`extension/languages.js`. This says what is missing or left over in each, and so does a test:

```bash
python scripts/words.py
```

For a new language, copy one of the files, translate the right side of each line, and add the code to
`LANGUAGES` in `words.js` and to the list in `theme.js`. The name in Chrome's list of extensions is in
`extension/_locales`.

## The extension

`extension/` has no build step either. Load it under `chrome://extensions` with **Load unpacked**.
`tests/test_extension.py` runs it in a real Chrome against a real server. Only Chrome's own question
for the permission is left out there, so try that by hand when you change `manifest.json`.

## Adding a model provider

Most need no code: if it has an OpenAI-compatible endpoint, add it to `PRESETS` in
`static/models.js`. For another protocol, write a class like the ones in `models/`. It needs
`capabilities()`, `list_models()`, `stream()` and `close()`, and an entry in `PROVIDERS`.
`tests/test_models.py` shows how to test it against recorded replies.

## The seccomp profile

`docker/seccomp.json` is Docker's
[default profile](https://github.com/moby/profiles/blob/main/seccomp/default.json) with one rule
added at the end. To update it, take the new default and add the rule again.
