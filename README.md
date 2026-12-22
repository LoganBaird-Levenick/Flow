# Flow

An open-source agentic browser that runs on your own machine. You give it a task, and an AI model
of your choice carries it out in a real Chrome window that you can watch and take over at any time.

![Flow at work: the live browser on the left, the conversation on the right](docs/screenshot.png)

- **Real Chrome, in a container.** Chromium, to be exact, the open-source build. It is not headless:
  you and the agent share one window, with tabs, downloads and logins that stay between sessions.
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

Flow finds model servers that run on your machine and offers them in the settings (the sliders at
the top right). Cloud providers need an API key there, or in `.env`.

| Where | How |
|---|---|
| Ollama, bundled | `./flow up --ollama`, then `./flow pull qwen3-vl:8b`. Add `--gpu` for NVIDIA. |
| Ollama, LM Studio, llama.cpp, vLLM on this machine | Start it so that it accepts connections from Docker, see below. |
| Anthropic, OpenAI, Gemini, OpenRouter, Mistral, Groq, DeepSeek | Choose it in the settings and enter a key. |
| Anything else with an OpenAI-compatible API | "Other OpenAI-compatible server" and its address. |

On macOS and Windows, Docker can reach local servers as they are. On Linux they have to listen on
more than `127.0.0.1`, for example `OLLAMA_HOST=0.0.0.0 ollama serve` or
`llama-server --host 0.0.0.0`. Make sure that your firewall keeps others out.

**Which model?** Browsing takes many steps, and each one has to be right. Large models are clearly
better at it. Among local ones, take the largest that fits your memory with a context window of at
least 16,000 tokens, better 32,000 or more; models trained for tool use do best. Seeing images
helps but is not required, because Flow describes pages as text.

## In the terminal

```bash
./flow run "Which of the top 10 stories on Hacker News are about databases?"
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
```

The **server** container holds the user interface, the conversation and your API keys. It never runs
code that a model wrote. The **sandbox** container runs Chrome and the REPL as two different
unprivileged users. It knows no keys and cannot open connections to your computer or home network.

In each step the model gets the visible text of the page, with every control as `[id] kind "name"`,
and answers with Python:

```python
goto("https://news.ycombinator.com")
stories = [(text, url) for text, url in links() if url.startswith("http")]
len(stories)
```

There are helpers for the common things (`click`, `fill`, `read`, `links`, `screenshot`, …), and
`page` is a [Playwright](https://playwright.dev/python/) page for everything else. The **REPL** tab
shows what ran, and you can type into the same session.

## Safety

An agent that browses reads text written by strangers, and some of it may try to give it orders.
Flow limits what can go wrong, but **no model resists every such attempt**. What the agent can see
and do in its Chrome, a hostile page may be able to make it do. So:

- Log in only to the accounts that a task needs, and prefer separate ones.
- Turn on **Approve each step** for anything delicate.
- With a cloud model, the content of the pages goes to that provider.

[docs/security.md](docs/security.md) explains what is protected, how, and what is not.

## Settings

Everything can be left alone. [.env.example](.env.example) lists what can be set: screen size, a
workspace folder on your machine, sites that Chrome may or may not open, and more. Copy it to
`.env`, and run `./flow up` again after a change.

Your data is in Docker volumes and survives updates. To update, `git pull` and run `./flow up`
again. `./flow reset` deletes everything.

## Contributing

[docs/development.md](docs/development.md) explains the code and how to run the tests.

## License

[MIT](LICENSE). The images also contain Chromium, noVNC (MPL-2.0), TigerVNC, Openbox and other
software under their own licenses.
