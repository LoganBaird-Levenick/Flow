# Development

## The code

```
src/flow/
  server/          the control plane, runs in the `server` container
    app.py         web server: API, event streams, access control, VNC relay
    agent.py       the agent loop
    team.py        splits a task: helpers for its parts, and their reports
    fleet.py       which task works in which browser
    prompts.py     everything the model is told
    sessions.py    conversations and how they are stored
    sandbox.py     client for the sandbox's socket
    models/        one adapter per protocol: ollama, openai_compat, anthropic
      text_tools.py  tool calls as plain text, for models that do not support them
    static/        the interface: plain JavaScript modules, no build step
      app.js         pages and what they share; home.js, task.js, models.js, files.js: one each
      chat.js        a conversation, from its stream of events
      windows.js     live pictures of browsers
  sandbox/         runs next to Chrome, in the `sandbox` container
    daemon.py      control API on a Unix socket
    desktop.py     the browsers: starts, supervises and removes Xvnc, Openbox and Chrome
    kernels.py     starts, interrupts and replaces REPL processes
    kernel.py      the REPL process itself
    lockdown.py    system call filter for the REPL
    tools.py       goto(), click(), read() and the other functions in the REPL
    page.js        turns a page into text with numbered controls
    bridge.py      makes Playwright's async API synchronous and interruptible
  cli.py           the `flow` command
docker/            Dockerfile, entrypoint with the firewall, seccomp profile
```

Some decisions that are not obvious:

- **The history is append-only.** Changing earlier messages would invalidate prompt caches, and some
  reasoning models reject changed histories. When the context window fills up, the whole history is
  replaced by a summary; the REPL keeps its variables.
- **The page state comes by itself.** After a cell that used the browser, the model gets the new
  state without asking. That saves a step each time.
- **Element ids are stable** as long as an element exists, so a model that uses an id from two
  steps ago usually still hits the right one.
- **The REPL talks to Chrome directly** over the DevTools protocol. The server only says which
  browser a REPL belongs to.
- **A helper is a session like any other**, with a parent. It has the same prompt and tools as a
  single agent, but cannot delegate further. While helpers work, the lead lends them its own browser,
  so a task never uses more browsers than you chose.
- **A finished task keeps its browsers for ten minutes**, for a look or a follow-up. They are closed
  earlier when another task needs the room.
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

## Adding a model provider

Most need no code: if it has an OpenAI-compatible endpoint, add it to `PRESETS` in
`static/models.js`. For another protocol, write a class like the ones in `models/`. It needs
`capabilities()`, `list_models()`, `stream()` and `close()`, and an entry in `PROVIDERS`.
`tests/test_models.py` shows how to test it against recorded replies.

## The seccomp profile

`docker/seccomp.json` is Docker's
[default profile](https://github.com/moby/profiles/blob/main/seccomp/default.json) with one rule
added at the end. To update it, take the new default and add the rule again.
