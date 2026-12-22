# Flow

An open-source agentic browser that runs on your own machine. Say what you want done and choose how
many browsers to use. An AI model of your choice does the work in real Chrome windows that you can
watch and take over at any time.

![The start page: a text box for the task, and a row of small windows to choose the number of browsers](docs/home.png)

![A task with three browsers side by side, and the plan next to them](docs/screenshot.png)

- **One browser or a whole team.** With several browsers, the agent splits the task into parts,
  helpers work on them at the same time, and the results are put together into one answer. You can
  also run several tasks next to each other.
- **Real Chrome, in a container.** Chromium, to be exact, the open-source build. It is not headless:
  you see what the agent sees, live, and can click and type in the same window.
- **Your logins, if you want.** Sign in to a site once under **Browser**, and choose for each task
  whether it may use your logins.
- **A Python REPL instead of a list of tools.** The agent works by writing Python in a persistent,
  sandboxed session. Variables survive between steps, so it can loop over pages, clean up data with
  pandas, plot it and save files, in one go rather than click by click.
- **Any model.** Local ones through Ollama, LM Studio, llama.cpp, vLLM or anything else that speaks
  the OpenAI protocol, or a cloud provider. Models without tool calling or vision work too.
- **On your device.** No account, and Flow has no telemetry. With a local model, the only traffic is
  to the websites themselves, and to Google for the safety lists and components that Chrome updates.
- **You stay in charge.** Take over the mouse, correct the agent while it works, have it ask before
  every step, or run your own code in its session.

## Quick start

You need [Docker](https://docs.docker.com/get-docker/) with Compose, on Linux, macOS or Windows
(there, run the commands in WSL).

```bash
git clone https://github.com/LoganBaird-Levenick/Flow.git && cd Flow
```

```bash
./flow up
```

The first start builds the images, which takes a few minutes. Then open the link it prints and
choose a model. The link contains an access token; `./flow url` prints it again.

## Models

Flow finds model servers that run on your machine and offers them under **Models**. Cloud providers
need an API key there, or in `.env`. Each task can use a different model.

| Where | How |
|---|---|
| Ollama, bundled | `./flow up --ollama`, then `./flow pull qwen3-vl:8b`. Add `--gpu` for NVIDIA. |
| Ollama, LM Studio, llama.cpp, vLLM on this machine | Start it so that it accepts connections from Docker, see below. |
| Anthropic, OpenAI, Gemini, OpenRouter, Mistral, Groq, DeepSeek | Choose it under **Models** and enter a key. |
| Anything else with an OpenAI-compatible API | "Other OpenAI-compatible server" and its address. |

On macOS and Windows, Docker can reach local servers as they are. On Linux they have to listen on
more than `127.0.0.1`, for example `OLLAMA_HOST=0.0.0.0 ollama serve` or
`llama-server --host 0.0.0.0`. Make sure that your firewall keeps others out.

**Which model?** Browsing takes many steps, and each one has to be right. Large models are clearly
better at it. Among local ones, take the largest that fits your memory with a context window of at
least 16,000 tokens, better 32,000 or more; models trained for tool use do best. Seeing images
helps but is not required, because Flow describes pages as text.

## Several browsers

The agent hands out parts of a task that do not depend on each other: one per product, site or
question. If there are more parts than browsers, the rest waits for its turn. A task that cannot be
split runs in one browser, however many you allow.

- **Memory.** A browser needs about 600 MB. The start page offers as many as fit, 16 at most.
  `./flow up` gives the sandbox 60 % of Docker's memory, or what `FLOW_SANDBOX_MEMORY` says.
- **Local models.** Most model servers answer one request at a time unless told otherwise, and then
  the browsers take turns. Allow more with `OLLAMA_NUM_PARALLEL=4`, or `--parallel 4` for llama.cpp,
  if you have the memory. vLLM does it by itself.
- **Separate from each other.** Each browser has a profile, a Python session and a system user of
  its own, and its data is deleted when it closes. Files in the workspace are shared.

## In the terminal

```bash
./flow run "Which of the top 10 stories on Hacker News are about databases?"
```

```bash
./flow run --browsers 4 "Compare the cheapest 4 GB server at Hetzner, DigitalOcean, OVHcloud and Scaleway"
```

The answer goes to stdout and the progress to stderr, so it fits into scripts. `./flow run --help`
lists the options, and `./flow status` checks the browser, the firewall and the model.

## How it works

```
your browser ──► server ──────────────► the model you chose
  127.0.0.1      UI, agent loop, keys
                    │
                    │ two Unix sockets, no network
                    ▼
                 sandbox ─────────────► the internet (not your local network)
                 Chrome ◄── CDP ── Python REPL
                 Chrome ◄── CDP ── Python REPL
                 …one pair for each browser
```

The **server** container holds the user interface, the conversation and your API keys. It never runs
code that a model wrote. The **sandbox** container runs each Chrome and each REPL as a different
unprivileged user. It knows no keys and cannot open connections to your computer or home network.

In each step the model gets the visible text of the page, with every control as `[id] kind "name"`,
and answers with Python:

```python
goto("https://news.ycombinator.com")
stories = [(text, url) for text, url in links() if url.startswith("http")]
len(stories)
```

There are helpers for the common things (`click`, `fill`, `read`, `links`, `screenshot`, …), and
`page` is a [Playwright](https://playwright.dev/python/) page for everything else. The **Python**
tab of a task shows what ran, and you can type into the same session. An agent with several browsers
has one more tool, which hands parts of the task to helpers.

## Safety

An agent that browses reads text written by strangers, and some of it may try to give it orders.
Flow limits what can go wrong, but **no model resists every such attempt**. What the agent can see
and do in its Chrome, a hostile page may be able to make it do. So:

- Choose **Without logins** for tasks that do not need them, above all on sites you do not know.
- Log in only to the accounts that your tasks need, and prefer separate ones.
- Turn on **Approve each step** for anything delicate.
- With a cloud model, the content of the pages goes to that provider.

[docs/security.md](docs/security.md) explains what is protected, how, and what is not.

## Settings

Everything can be left alone. [.env.example](.env.example) lists what can be set: screen size,
memory, a workspace folder on your machine, sites that Chrome may or may not open, and more. Copy it
to `.env`, and run `./flow up` again after a change.

Your data is in Docker volumes and survives updates. To update, `git pull` and run `./flow up`
again. `./flow reset` deletes everything.

## Contributing

[docs/development.md](docs/development.md) explains the code and how to run the tests.

## License

[MIT](LICENSE). The interface uses the typeface
[Schibsted Grotesk](https://github.com/schibsted/schibsted-grotesk) (SIL Open Font License). The
images also contain Chromium, noVNC (MPL-2.0), TigerVNC, Openbox and other software under their own
licenses.
