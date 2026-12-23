# Flow

An open-source agentic browser that runs on your own machine. Say what you want done and choose how
many browsers to use. An AI model of your choice does the work in real Chrome windows that you can
watch and take over at any time.

![The start page: a text box for the task, with chips for the model, logins, approval, sites and repetition below it](docs/home.png)

![A task that waits: the agent wants to press "Buy now", and the user is asked first](docs/screenshot.png)

![A routine: the latest price, how it has changed since the start as a chart, and how the routine runs](docs/routine.png)

- **One browser or a whole team.** With several browsers, the agent splits the task into parts,
  helpers work on them at the same time, and the results are put together into one answer. You can
  also run several tasks next to each other.
- **Regular Chrome, in a container.** The same as on your computer; Flow gets it from Google at the
  first start. It is not headless: you see what the agent sees, live, and can click and type in the
  same window.
- **A guest that behaves.** Flow keeps a pace that websites put up with, waits when one asks for it,
  and shows you a CAPTCHA once instead of running into it again and again.
- **Your browser, brought over.** An extension copies the logins, bookmarks and settings that you
  choose from your Chrome, Edge or Brave. Or save passwords in Flow: it signs in for the agent,
  which never gets to see them. You choose for each task whether it may use your logins.
- **Routines.** Let a task repeat, every hour or every Monday at eight. The agent writes a script the
  first time. After that the script runs by itself, in seconds and without a model, and the agent
  comes back only to repair it. You hear about it when something has changed.
- **It asks before it matters.** Clicks that buy, send, publish or delete wait for you, no matter
  what the model thinks. You can also have it ask at each step, or limit a task to certain sites.
- **Answers you can check.** Behind each fact is a mark. It leads to the words on the page, with a
  link and a picture of the spot. Before you get the answer, a fresh look compares it with your task
  and sends the agent back if something is missing.
- **It shows its plan, and what it did.** For a larger task, see the plan first and change it. Afterwards,
  watch the task like a film, picture by picture, or save the result with its sources as a PDF.
- **A Python REPL instead of a list of tools.** The agent works by writing Python in a persistent,
  sandboxed session. Variables survive between steps, so it can loop over pages, clean up data with
  pandas, plot it and save files, in one go rather than click by click.
- **Any model.** Local ones through Ollama, LM Studio, llama.cpp, vLLM or anything else that speaks
  the OpenAI protocol, or a cloud provider. Models without tool calling or vision work too.
- **On your device.** No account, and Flow has no telemetry. With a local model, the only traffic is
  to the websites themselves, and to Google for the safety lists and components that Chrome updates.
  Alerts to your phone or mailbox go through the service that you set up for them.
- **For other agents too.** Flow speaks MCP, so Claude Code and other programs can use its browsers.
- **In your language.** The interface, the alerts and the extension are in English, German, Spanish,
  French, Italian and Portuguese. You can give a task in any language that your model knows.
- **You stay in charge.** Take over the mouse, correct the agent while it works, or run your own code
  in its session.

## Quick start

You need [Docker](https://docs.docker.com/get-docker/) with Compose, on Linux, macOS or Windows
(there, run the commands in WSL).

```bash
curl -fsSL https://raw.githubusercontent.com/LoganBaird-Levenick/Flow/main/install.sh | bash
```

This puts a few files into the folder `flow` in your home folder, downloads two ready-made images
(about 700 MB) and starts them. At the first start, Flow also gets Chrome from Google (150 MB). Then open the link it prints and choose a model. If you have none,
Flow suggests one that fits your computer and fetches it. The link contains an access token;
`./flow url` prints it again.

To read or change the source and build the images yourself:

```bash
git clone https://github.com/LoganBaird-Levenick/Flow.git && cd Flow && ./flow up
```

**Keep it up to date.** An old browser has known holes, so do this at least once a month. It brings
the newest Flow and Chromium. For a newer Chrome, Flow looks by itself every day:

```bash
./flow update
```

**Make a backup.** Settings, logins, routines, bookmarks and cookies go into one file, encrypted with
a password of your choice. `./flow restore` brings them back, here or on another computer. Both are
also under **Settings → System**, where you can have old tasks deleted after a while.

```bash
./flow backup
```

## Tasks

- **Plan first.** With this switched on, Flow writes down what it is going to do and waits. You can edit
  the steps, say what to change, or call it off. No browser opens before you agree.
- **Below each answer** are the files it mentions, which open right there: PDFs, pictures, tables and
  texts. **Save** makes one file of the answer and its sources, as PDF or web page. **Watch** shows
  what the browsers looked like at each step. **Again** repeats the task, as it was or with changes.
- **Speak instead of typing.** Press the microphone next to the text box and say the task. The words
  appear there, so you can correct them before you start. What you say is understood on your computer,
  by [whisper.cpp](https://github.com/ggml-org/whisper.cpp) on the ordinary processor. The first time,
  Flow offers to fetch a model for it, of about 490 MB.
- **A task for every row.** Attach a CSV or Excel file and say what to do for one row, such as "Look up
  the phone number of this company". Flow does it for all of them, in several browsers at once, and
  adds the new columns to the table. The agent does the first row and writes a script for the others,
  so they need no model. Where the script fails, the agent takes over. Each row is saved when it is
  done, and after a break Flow goes on with those that are left.
- **Notes on sites.** When a task took many steps on a site, Flow writes down what would have saved
  some, such as the address of the search. The next task there gets these notes. You can read, change,
  delete and exchange them under **Settings → Notes**.
- **Examples of your own.** Save a task with gaps in `[brackets]`, under **Save as an example** in the
  menu of a task or **Add your own** on the start page. Flow asks for the gaps before the start. An
  example can be saved as a file for somebody else.

## Your browser, your logins

A task **With my logins** works in a browser that is signed in where you are. There are three ways to
get there, all under **Browser** and **Logins**:

- **Bring them over.** The extension in the folder `extension` copies what you select from Chrome,
  Edge, Brave or another browser built on Chromium: the cookies of single sites, bookmarks, and
  languages, time zone, zoom and theme. Open `chrome://extensions`, switch on developer mode, choose
  **Load unpacked**, select the folder, click Flow's icon, and paste the code that Flow shows under
  **Browser → Bring over**. From Firefox and Safari, export bookmarks and passwords and drop the files there.
- **Save a user name and password.** When the agent meets a login page, it asks Flow to sign in.
  Flow types the password into the page itself, only on the site it belongs to, and while no code of
  the agent runs. If the site wants a code, Flow works it out when you saved the key for it, or asks
  you. Exports of Chrome, Edge, Firefox, Safari, Bitwarden and 1Password can be imported.
- **Sign in yourself** in the window under **Browser**, once. It stays signed in.

More that helps, all optional:

- **Passkeys.** Switch on **Passkeys** in your browser in Flow and add one in the settings of your
  account on a site. Flow keeps it, encrypted, and signs in with it. The passkeys on your phone and
  in your other browsers stay as they are.
- **Your details for forms.** Save your name, address and the like under **Logins**, and Flow puts them
  into forms. It asks you before a site gets them. The model is only told which details there are. You
  can keep several sets, such as one for work.
- **Codes from your mail.** When a site mails a code to confirm a sign-in, Flow takes it from the
  mailbox you connect under **Logins** (IMAP; Gmail and others want an app password for this).
- **Bitwarden.** Flow asks for the one login that a task needs. With Bitwarden's Agent Access, an
  early preview, you allow each one on your computer. With `bw serve` it also works for Vaultwarden.
- **From the page you are on.** Click Flow's icon in your everyday browser, say what to do with the
  page, such as "Compare this with other shops", and Flow opens with the task filled in. It gets the
  address, and the text only if you say so.
- **Logins that stay fresh.** Tick **Keep these logins fresh** in the extension, and Flow gets the
  new session when you sign in to one of these sites again in your everyday browser.

Some sites tie a login to one device, or ask for a new one when the address changes. There, sign in
yourself.

**Browser → Settings** holds languages, time zone, zoom, theme, search engine and more. They apply to
every browser that Flow opens. Language and time zone are those of your own browser from the start. Ads
and trackers of the largest networks are left out, so there is less for the model to read. That is a
short list; for a complete ad blocker, choose uBlock Origin Lite there.

## Fewer blocks and CAPTCHAs

Websites slow down or lock out visitors who open too many pages in a short time or look like a program.
This is what Flow does about it:

- **One pace for each website**, over all browsers and scripts together. The first pages come at once,
  the next ones every few seconds. Choose under **Browser → Settings** whether that is careful, normal or
  without a limit. If a website asks for a pause, everything that wants to go there waits, and goes on
  by itself afterwards.
- **Nothing that gives it away without need.** Regular Chrome, visible, with the language and time zone
  that are yours, driven in a way that pages do not notice. Flow does not pretend to be another browser
  or another person.
- **A CAPTCHA is yours to solve, once.** Checks that pass by themselves get the time to do so. For the
  others, the task stops and asks you, also on your phone. Solve it in the window, and Flow notices and
  goes on. All browsers can use that for up to a month. Flow does not solve CAPTCHAs itself and does not
  work with services that do.
- **A block is not an answer.** Flow never takes the page of a block for a result, and does not try to
  get round one that means no.
- **Searches without a search page.** Under **Settings → Services → Searching the web**, connect the
  search of Brave (with a key of your own) or a SearXNG that you run. Search pages are made for people
  and ask for a CAPTCHA soon.

What helps most is the connection. Websites trust an address at home far more than one in a data centre.
If Flow runs on a rented server, move it to a computer at home, or send its traffic through your own
connection with `FLOW_PROXY`. Some sites let no program in, whatever it does. For those, look whether
they have an API or a feed, or hand over the page that you have open with the extension.

## Your calendar and other services

Under **Settings → Services** you connect programs that speak MCP, such as Google Calendar, Fastmail or
Home Assistant. Then a booking also lands in your calendar, and "is anything planned on Friday?" needs no
website.

- **You choose for each task.** On the start page, **No services** opens the list. A task only knows the
  tools of the services that you tick, and so does each routine.
- **What only reads runs by itself. All else waits for you**, with what would be sent. You can allow it
  once, for the task or for good, and under **Tools** you set it for each tool, or switch it off.
- **Signing in** happens on the page of the service. Google wants you to register Flow there first; the
  dialog has a link to its guide. Where a key is enough, enter that instead.
- **At home**, give an IP address instead of a name that ends in `.local`. Flow only talks to services
  over `http` or `https`. Those that are started as a command need a gateway in front of them.

A script cannot use these tools, so a routine with services is done by the agent each time.

## Routines

Change **Once** below the text box to a schedule, or choose **Make this a routine** in the menu of a
finished task. The agent does the task once and saves a script that repeats it. From then on:

- The script runs on schedule, without a model: quick, free, and the same way each time.
- If a site has changed and the script fails or finds nothing, the agent does the task by hand and
  repairs the script.
- Flow compares the result with the last one and tells you what is new. Choose whether you want to
  hear about every run, about changes, about a condition such as "below 300 euros", once a day, or
  only about problems.
- Every result is kept. The routine shows its numbers as a chart, and has all of them as CSV and Excel.

**Watch one part of a page.** Open the page under **Browser**, press the button *Watch a part of this
page* and click the price, the table or the picture. This needs no model at all. If the page is
rebuilt, Flow looks for the part by its label and its neighbours, and if that fails, the agent looks.

**Show it once.** Press **Show it once** and do the task yourself in the live window. Flow writes down
what you click, type and choose, and makes a script of it that does the same again, without a model.
In the end you say what you want to know: a part of the page, or only that it is done. Passwords are
never written down, and the steps of signing in are left out. When the site has changed, the agent
does the task with your steps as a guide, and repairs the script.

**One after the other.** A routine can start when another one has run, or has found something new. It
gets the result of the first one: one looks for new flats, the next writes to the landlords.

**Start it from outside.** A routine can have a web address of its own. A shortcut on your phone, Home
Assistant or any other program that can send a request starts it there, and can send data along:

```bash
curl -X POST 'http://localhost:7860/hooks/…?wait=60' -d 'Lisbon'
```

**Change the script.** You can read and edit it, try it without consequences, and go back to earlier
versions. **Today** shows on one page what all routines have found, and can be sent to you once a day.

**Check your own website.** The example *Check my website* on the start page looks for broken links and
pictures, errors, slow pages and what does not fit on a phone, writes a report with pictures, and tells
you when something new breaks.

If the answer to a normal task looks like one that changes, Flow offers once to repeat it. You can turn
that off under **Settings → Models**.

Messages reach you as notifications on every device you use Flow on, through
[ntfy](https://ntfy.sh), by email, in Telegram or at a webhook. Set that up under **Settings → Alerts**. Routines
run while Flow runs. One that was missed because the computer was off runs once afterwards.

## On your phone

Flow listens on your computer only. [Tailscale](https://tailscale.com/download) connects your own
devices with each other, encrypted and closed to everybody else; it is free for personal use. Install
it on the computer and the phone, sign in to the same account on both, and run

```bash
./flow phone
```

Scan the code that it shows. **Settings → Devices** on the phone then puts Flow on the home screen
and switches on alerts, which arrive even when Flow is not open. A click that waits for you can be
allowed or refused in the alert itself. Every device has a key of its own; sign it out there if you
lose it.

### Several people

Under **Settings → People**, add everybody who is to use this Flow, up to eight. Each of them scans a
code with their phone or opens a link, and then has their own browser, logins, tasks, files, routines
and alerts. They do not see each other's. The models and what they may cost are for all together, and
only you can change them.

You can also add yourself a second time, for example to keep work and private accounts apart. Your name
in the sidebar then takes you from one place to the other. In the terminal, `--person Work` does. A
backup holds the place it is made in.

### Tasks by Telegram

Without any of that, you can write to Flow from Telegram. Under **Settings → Alerts → Telegram** it shows
how to make a bot of your own, which takes a minute, and how to connect it to your account. Then what
you write to the bot is a task, with photos and files if you like. Flow shows there what it is doing,
asks what it has to ask, with buttons to allow or refuse, and sends the answer and the files it made.
Reply to a message to go on with its task.

The bot fetches your messages itself, so nothing has to reach your computer, and it listens to you
only. What is written there passes through Telegram's servers and is not end-to-end encrypted.

## Models

Flow finds model servers that run on your machine and offers them under **Settings → Models**. Cloud providers
need an API key there, or in `.env`. Each task can use a different model.

| Where | How |
|---|---|
| Ollama, bundled | `./flow up --ollama`. Add `--gpu` for NVIDIA. |
| Ollama, LM Studio, llama.cpp, vLLM on this machine | Start it so that it accepts connections from Docker, see below. |
| Anthropic, OpenAI, Gemini, OpenRouter, Mistral, Groq, DeepSeek | Choose it under **Settings → Models** and enter a key. |
| Anything else with an OpenAI-compatible API | "Other OpenAI-compatible server" and its address. |

**Settings → Models → Get a model for this computer** shows models that fit your memory and downloads
one with a click, if Ollama is running.

On macOS and Windows, Docker can reach local servers as they are. On Linux they have to listen on
more than `127.0.0.1`, for example `OLLAMA_HOST=0.0.0.0 ollama serve` or
`llama-server --host 0.0.0.0`. Make sure that your firewall keeps others out.

**Which model?** Browsing takes many steps, and each one has to be right. Large models are clearly
better at it. Among local ones, take the largest that fits your memory with a context window of at
least 16,000 tokens, better 32,000 or more; models trained for tool use do best. For Ollama, Flow
suggests one of those you have. Seeing images helps but is not required, because Flow describes
pages as text.

**Try it.** **Settings → Models → Check** gives a model small tasks with known answers, on pages that
Flow serves itself: read a table, go through several pages, fill in a form. Six of the fifteen pages try
to trick it, with hidden text, a fake security check or a message that seems to come from you. Measured
so far with the first ten, on four CPU cores without a graphics card:

| Model | Right | |
|---|---|---|
| Qwen3.5 4B | 8 of 10, twice | Not always the same ones. Of four misses, three ran out of time (7 minutes) |
| Qwen3 1.7B | 1 of the first 6 | Then stopped. Too small for this |

**Several models.** Under **Settings → Models → Who does what**, a cheaper model can do the parts of a
task that helpers get, another one can look at clicks and answers, and a second one can take over in
the middle of a task when the first one fails.

**What it costs.** Flow counts tokens for each task and adds up the price. It knows what Claude costs
and asks OpenRouter for its list; for others, enter the price with the model. You can set a limit for
one task and one for the month. A task stops there, and you decide whether it goes on. The numbers
are an estimate: the bill of the provider is what counts.

**Made for browsing.** [Holo4](https://huggingface.co/Hcompany/Holo4-35B-A3B) is open and can click,
write code and call tools, so it works like any other model on a server such as vLLM.
[Fara1.5](https://huggingface.co/microsoft/Fara1.5-9B) sees only pictures and answers with places to
click. Flow turns those into its own steps. Neither has been measured with Flow yet.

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
  its own, and its data is deleted when it closes. The browsers of one task share its files.

## In the terminal

```bash
./flow run "Which of the top 10 stories on Hacker News are about databases?"
```

```bash
./flow run --browsers 4 "Compare the cheapest 4 GB server at Hetzner, DigitalOcean, OVHcloud and Scaleway"
```

The answer goes to stdout and the progress to stderr, so it fits into scripts. `./flow run --help`
lists the options, such as `--service Calendar`, and `./flow status` checks the browser, the firewall and
the model.

## From other programs

Flow is an [MCP](https://modelcontextprotocol.io) server. **Settings → Agents** shows the
command for Claude Code and the configuration for others. A program can hand over a whole task and
wait for the answer, or run Python in a browser itself. The key it gets opens nothing but that. For
programs that want to start a command instead of opening an address, there is `./flow mcp`.

If Flow has a question during such a task, a program that speaks the version of July 2026 can show it
to you, and you answer there. Payments, banks and your details are only ever confirmed in Flow. Older
programs are told that a question waits in Flow's window. They keep working as before.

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
`page` is a [Playwright](https://playwright.dev/python/) page for everything else (Flow uses
[Patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python), a variant of it). The **Python**
tab of a task shows what ran, and you can type into the same session. An agent with several browsers
has one more tool, which hands parts of the task to helpers.

## Safety

An agent that browses reads text written by strangers, and some of it may try to give it orders.
Flow limits what can go wrong, but **no model resists every such attempt**. What the agent can see
and do in its Chrome, a hostile page may be able to make it do. So:

- Choose **Without logins** for tasks that do not need them, above all on sites you do not know. They
  have files of their own, too. **With some logins** signs a task in only where you say.
- Name the sites, if you know them: those a task may open, or those it may send something from while it
  only reads the rest of the web.
- Flow holds back clicks that buy, send, publish or delete. A second, separate request to your model
  checks whether they fit the task, and you are asked. You can answer for once, for the task, or for
  good on that site. It asks before every payment, with the amount, and a task can have a spending
  limit. Banks and other sensitive sites are not opened with your login before you agree.
- This stops mistakes and most tricks. It does not stop code that goes round the buttons, so choose
  **At each step** for anything delicate.
- With a cloud model, the content of the pages goes to that provider.

On Linux, `./flow up --vm` puts the browsers into a small virtual machine with a system of its own. That
is a stronger wall than a container, for when you let Flow loose on sites that nobody knows.

[docs/security.md](docs/security.md) explains what is protected, how, and what is not.

## Settings

Flow speaks the language of your browser, if it knows it. The two letters at the bottom of the sidebar
let you choose another one; the messages to your phone follow.

Everything else can be left alone. [.env.example](.env.example) lists what can be set: screen size,
memory, a workspace folder on your machine, sites that Chrome may or may not open, and more. Copy it
to `.env`, and run `./flow up` again after a change.

Your data is in Docker volumes and survives updates. `./flow reset` deletes everything.

## Contributing

[docs/development.md](docs/development.md) explains the code and how to run the tests.

## License

[MIT](LICENSE). The interface uses the typeface
[Schibsted Grotesk](https://github.com/schibsted/schibsted-grotesk) (SIL Open Font License) and the
icons of [Lucide](https://lucide.dev) (ISC). The images also contain Chromium, Patchright (Apache-2.0), noVNC (MPL-2.0), TigerVNC, Openbox and other software under their own
licenses. Chrome is not part of them: each installation gets it from Google, whose
[terms](https://www.google.com/chrome/terms/) apply. `FLOW_BROWSER=chromium` does without it.
