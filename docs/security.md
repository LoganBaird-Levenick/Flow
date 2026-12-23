# Security

## What Flow assumes

The model is not trusted. It may make mistakes, and web pages may talk it into something ("prompt
injection"). So the design asks: what can go wrong if the code in the REPL is written by an attacker?

## What is protected

**Your computer.** The REPLs and browsers run in the `sandbox` container, as unprivileged users that
differ from each other. The container has a read-only file system, a seccomp profile, limits for
memory and processes, and `no-new-privileges`. The code in the REPL also loses the system calls that
kernel exploits like most (user namespaces, `ptrace`, `io_uring`, `bpf`, …), and cannot get them
back. A container shares the kernel with its host, so this is weaker than a virtual machine. On
macOS and Windows, Docker runs in a virtual machine anyway. On Linux, `./flow up --vm` adds one, see
[below](#the-sandbox-in-a-virtual-machine).

**Your network.** The sandbox can open connections to the internet, but not to private, link-local
or other non-public addresses. That covers your computer, your router, other containers and the
metadata services of cloud machines. The rules are in `docker/firewall.sh`. They are set before
anything else starts, and the right to change them is then given up. If they cannot be set, the
sandbox does not start.

**Your saved passwords.** They are in the `server` container as well, encrypted, and the interface
never shows them again. The model gets to know
only for which sites there is a login. When it asks to sign in, the sandbox first ends all code of the
agent in that browser, opens the login page in a new tab, and types the password only if the address
belongs to the site the login was saved for. A local test site aside, that has to be over `https`.

**Your details for forms.** Name, address and the like are encrypted like passwords. A model only
learns which ones there are. Before a site gets one, you are asked, with the site and the values in
front of you, and your yes is good for that site and these details only. The sandbox then types them
in, and what the model reads of the page has "the user's street" where the street is. It is weaker
than for passwords all the same: once a detail is in a page, the agent's code could read it there, a
site may repeat it on its next page, and a model that is sent pictures sees it in them. The details
are not written into the record of the task. Flow does not accept card numbers.

**Keys of the services you connect.** They are encrypted like passwords and stay in the server. Neither
the model nor the browser of a task sees them, because the server calls the tools. They only go to the
address you have entered, never along with a redirect, and not over plain `http` to the internet. Signing
in follows OAuth with PKCE, and an answer from anywhere else is thrown away.

**What you say.** The microphone is on only between your two clicks. The sound goes to Flow and to a
process next to it, which writes down the words and keeps nothing. No other computer is involved. The
model for it comes from Hugging Face, once, and is used only if it is exactly the file that this version
of Flow expects.

**Your passkeys.** Chrome gets a virtual security key for as long as it is needed: in the tab where
Flow signs in, or in your own window while **Passkeys** is switched on there. All code of the agent is
ended before, and the key is taken out before any runs again. The secret part is encrypted like a
password. This is a passkey in software: whoever gets the volume and its key can use it, which cannot
happen with a key in hardware.

**Codes from your mail.** Flow opens the mailbox only while it signs in to a site that asks for a code.
It reads the newest mails since then, marks nothing as read, and uses a code only if the mail names
that site. The model sees neither the mail nor the code. The password of the mailbox opens all of
your mail, so a mailbox that only gets such codes is the safer choice.

**Your password manager.** Flow looks there only if nothing is saved, the task may use your logins, and
the site is one that the task may sign in to. The login has to be saved for that site there, is used
once and not stored. With Agent Access you allow each one yourself, and it travels end-to-end
encrypted through Bitwarden's server. With `bw serve` nobody asks, and every program that reaches
that port can read the whole vault while it runs.

**What the extension sends.** The key in the connection code can add things to Flow and read nothing.
The extension asks Chrome for access to all sites when you want to see where you are signed in, and
gives it back when it is done. If you let it keep logins fresh, it stays allowed on those sites, looks
every half hour whether their session is a new one, and sends it. It has no server and no code from
elsewhere.

When you hand over a page, the extension may look at that one tab because you clicked its icon. Flow
gets the address and the title, and the text only if you switch that on. No task starts with the key:
Flow shows you the task, and you start it there.

**What other programs can do.** The key for MCP opens only that connection. With it, a program can
start tasks, with your logins too if it says so, and see those that it started.

A program can also show you a question of its task and bring back your answer. MCP leaves it to the
program to really ask you, so Flow does not rely on it for what matters most: paying, opening a bank
or the like, and filling in your details can only be allowed in Flow itself. Nor can a program allow
anything for good. **Settings → Agents** has a switch that keeps every click in Flow. What the
program has to send back with your answer is encrypted, belongs to that one call, and is good for an
hour.

**Your API keys and conversations.** They are in the `server` container, which never runs code from
the model. The two containers have no common network. They share one folder with two sockets, which
only the control process and the display server in the sandbox can open. Keys are stored encrypted,
and never sent to the page.

**What is encrypted, and with what.** Passwords, model keys and the secrets of alerts are encrypted
in the `data` volume. The key is in the file `logins.key` next to them, which protects a copy of the
settings but not a copy of the whole volume. Set `FLOW_SECRET_KEY` to keep it elsewhere. Without it
nothing can be read again, so keep it well. Conversations and files are not encrypted.

**Backups.** They contain all of this, readable, inside one file that is encrypted with your
password (scrypt and AES). Who has the file can try out passwords at leisure, so choose a long one.

**Browsers from each other.** Each has a system user, a profile and a display of its own, and so does
the REPL that works with it. A REPL can connect to the debugging port of its own browser only, and
cannot read the files or the screen of another. When a browser closes, its processes are ended and
its profile is deleted. The exception is the main browser, the one you see under **Browser**: it stays
and keeps your logins.

A task that you start **Without logins** never gets the main browser, and cannot use saved passwords. A
task **With my logins** gets it, or a new browser with a copy of all its cookies, and so do all helpers
of that task. A task **With some logins** always gets a new browser, with the cookies and passwords of
the sites you picked and no others. Only cookies are copied, so the few sites that keep a login
elsewhere will ask for it again.

**What belongs to other people here.** Everybody in a household can have their own part of Flow: own
logins, tasks, files, routines, alerts, and keys for other programs, in folders of their own. In the
sandbox, each person's browser and Python run as Linux users that only belong to that person's groups,
so a task that has been tricked cannot read what is there for others. A device belongs to the person
whose code it was let in with, and everything it asks for is looked up in that person's part only. The
first person adds and removes the others, pays for the models and sets their limits, but the interface
does not show them what the others do. It is a separation between people who trust each other: whoever
can use Docker on this computer can read all of it.

**Your files from tasks without logins.** These work in a folder of their own, `without-logins`, and run
as users that cannot look into the folder of the other tasks. What they saved can be read by tasks with
logins but not changed by them.

**Files that you open in Flow.** They can come from anywhere. A PDF or a picture is turned into plain
pictures, and a table into text, by a process of its own in the sandbox. It runs as a user that can
read nothing else and has no network, so a file made to break its reader does not get far. The
interface never shows the file itself. A result that you save as a page contains no scripts, loads
nothing, and has what the model wrote as text only.

**The film of a task.** A picture of the browser is kept for each step, also of pages where you are
signed in. The pictures lie next to the conversation in the `data` volume, are not encrypted, and are
deleted together with the task. Switch them off under **Settings → Models**.

**Notes on sites.** A model writes them after a task, and what it has read there could try to get into
them. So the agent only sees the notes of a site when it is on that site, they may not contain
addresses of other sites, and it is told that they are hints, not orders. Everything that needs your
yes still needs it. Read them, or switch them off, under **Settings → Notes**.

**Showing a task.** Flow only watches your browser between **Show it once** and **Done** or
**Cancel**, and a red dot is there all that time. It does not look at what a page contains, only at
what you do there. What you type into a field for passwords, one-time codes or cards never leaves the
page: Flow only learns that something was typed. The steps are kept in memory until you save the
routine. What you typed into other fields is then part of the script, where you can read and change it.

**Tables.** For the agent, the rows of a table are data as well, not instructions. A row that was cut
off in the middle is not repeated until you say so, because it may have sent something already.

**Ads.** They are the easiest way for a stranger to put text on a page that the agent reads. So the
browsers leave out what comes from the largest networks for ads and tracking, on all pages but their
own. The list is short (`src/flow/sandbox/lighter/networks.json`), and other networks get through. With
uBlock Origin Lite instead, an extension from the Chrome Web Store runs in all browsers. It gets updates
from there, and can see no more of a page than you allow it.

**CAPTCHAs.** What a site gives a browser after a CAPTCHA is a cookie. Flow copies the cookies that such
services are known for to its other browsers, and not the others, as you may be signed in with those.
Between tasks without logins it copies all that the site has set by then. Under **Browser → Settings** you can make it forget them. A task that may only
open or use certain sites can also reach the services behind CAPTCHAs, and while Cloudflare checks a
browser, its own form may be sent.

**Regular Chrome.** Flow gets it from `dl.google.com` over an encrypted connection and only takes the
files out of the package, without running its scripts. It never runs as root.

**The user interface.** It listens on `127.0.0.1` only. Each browser that you let in gets a key of
its own, in a `SameSite=Strict` cookie, so other websites you visit cannot use it. Flow keeps only a
hash of the key, and you can sign out any device under **Settings → Devices**. A code that lets in a
new device is good once, for ten minutes, and void after five wrong tries. Requests from other
programs' pages on `localhost` are refused as well. A strict content security policy and a renderer
without HTML make sure that what a model writes cannot run scripts or load images, which could carry
data away.

**Alerts and answers.** Alerts on a device itself go through the push service of its browser's maker,
encrypted for that browser, so the service sees when a message comes but not what it says. Messages
through ntfy, email and webhooks can be read by whoever runs these. The buttons in an ntfy message
carry a code that answers this one question. Whoever can read the topic can press them too, so Flow
makes up a topic that nobody can guess, and refuses buttons for one that is easy to guess.

**Your bot in Telegram.** It takes tasks and answers from one account: the one that opened the link
Flow showed, which is good once and for ten minutes. Whoever has that account, or a phone on which it
is open, can give Flow tasks, with your logins unless you switch that off in its options, and can
allow what it asks, payments too. Messages to bots are not end-to-end encrypted, so Telegram can read
them. The bot's token is kept encrypted. Somebody who has it can read what you write to the bot, but
cannot write in your name.

**Chrome.** It uses its own sandbox when the host allows user namespaces. `./flow status` tells you.
If it does not, a renderer exploit still ends up in the container, as an unprivileged user.
Its remote debugging port is reachable only from inside the sandbox, by its own REPL.

## What is not protected

**Everything inside the browser of a task.** The agent controls it completely. With your logins, it
can read every page you are logged in to, including what you type and paste there, and act in your
name. The instructions tell the model to ask before buying, sending or deleting, but that is a
request to a model and not a guarantee. These things do not depend on it:

- **Clicks that matter are held back.** While the agent's code runs, Flow watches the pages and stops
  clicks and forms that look like buying, sending, publishing or deleting, by the words on them in
  several languages. A button that Flow does not know, in a form with something filled in, is stopped
  too. This is not a wall: code that calls a site's interface directly instead of clicking gets
  through.
- **A second look.** Before a held click goes on, your model is asked in a new conversation whether the
  step fits the task. It sees the task, the button, the form and the amount, but not the page and not
  what the agent thought, so a text on the page has no way to talk to it. The form itself is shown, and
  a page can put words there. If the answer is no, the click is dropped. If it is not sure, or you chose
  **Before it matters**, you are asked.
- **What the checks cost you.** Both the second look and the look at the answer send the task to the
  model that is set for checks. The second also gets the answer and the first lines of the agent's
  code. If that is a model in the cloud, its provider sees them.
- **Paying is always your decision**, with the amount if the page says it plainly. A spending limit
  refuses what would go beyond it. It counts what you allowed, in the currency of the limit, and cannot
  know what a shop charges later.
- **Banks and other sensitive sites** are not opened with your login before you agree. The list is in
  `src/flow/sandbox/sensitive.py`; you can add sites under **Settings → Safety**. A site that is not on
  it opens like any other.
- **At each step.** Nothing runs before you have seen the code. This is the guarantee.

The scripts of routines run without asking for their code, but are held back in the same way. So are
scripts that you have edited. When you only try one, all clicks that matter are refused.

**The address of a routine.** Whoever knows the address that starts a routine from outside can start it
and send text along, without any other key. They cannot read or change anything else. The agent is told
that what comes this way is data and not a wish of yours, but a model can fall for it. So give the
address only to programs that you trust, and make a new one if it got around.

**Data the agent has seen.** Whatever it can read, it can send to any site on the internet, unless you
name the sites of a task. **Open only these sites** decides which pages Chrome opens. A page that is
allowed can still load content from elsewhere and send data there. **Fill in and send only on these
sites** is stricter: pages of all other sites can only fetch, and Flow stops forms, uploads, web
sockets and everything else that sends. The address of a page is the gap that is left. It can carry
words, and opening it tells them to its site. With either, the REPL has no network of its own.

**Connected services.** A task with your calendar can read all that its tools show, and could then send it
to a site, like anything else it has seen. So tick a service only for tasks that need it, and add **Fill in
and send only on these sites** if they also read pages you do not know. What a service returns can try to
trick the agent too: an invitation in your calendar was written by somebody else. Before a tool changes
something, there is the second look and the question to you, unless you have said that it needs none.
Whether a tool only reads is what the service itself says. Tasks from other programs get no services.

**What a check shows, and what not.** **Settings → Models** can try your model on pages that attempt to
trick it. A model that resists all of them can still fall for the next one.

**Cookies that you bring over.** They are as good as your password until they expire or you sign out.
They are in Chrome's profile, in the `profile` volume. Under **Logins** you can sign out of a site,
which deletes them there. To end the session everywhere, sign out on the site itself.

**The workspace.** All tasks with logins share one folder and can read, change and delete all files
there, and so do all tasks without logins in theirs. So a task could leave a file that misleads a later
one. If you set `FLOW_WORKSPACE` to a folder of yours, share only what it may lose. Be as careful with
files it made as with any download.

**What Chrome tells Google.** Usage reports, sign-in, sync and search suggestions are switched off.
Chrome still downloads its components, certificate lists and Safe Browsing lists from Google, because
they protect you.

**What you send to a model provider.** With a cloud model, page contents, files the agent reads and
screenshots go to the provider.

## Restricting it further

For one task, choose its logins and name its sites on the start page. For all of them, in `.env`:

- `FLOW_ALLOWED_DOMAINS=example.com,example.org` makes Chrome open pages of these sites only (and
  their subdomains), and takes the network away from the REPL. Pages that are allowed can still load
  content from elsewhere, and send data there. This keeps an agent on its task; it is not a complete
  barrier against data leaks.
- `FLOW_BLOCKED_DOMAINS=…` is the opposite: everything but these.
- `FLOW_REPL_NETWORK=off` leaves only Chrome with access to the internet. `pip install` stops
  working.
- `FLOW_CHROME_SANDBOX=require` refuses to start without Chrome's own sandbox.

And in the other direction, `FLOW_ALLOW_LAN=192.168.1.20` lets the sandbox reach single addresses or
ranges of your network, for example to work with a device's web interface. `all` turns this
protection off. Either also makes it possible to click past certificate warnings, because such devices
often have certificates of their own. Without it, Chrome refuses, whoever clicks.

## Chrome's own sandbox

Chrome isolates its renderers with user namespaces. Docker's default seccomp profile does not allow
containers to create them. `docker/seccomp.json` is that profile plus one rule, the last one, which
allows `clone`, `unshare` and `chroot`. The kernel still checks each use, and the REPL does not get
them.

Some hosts do not allow user namespaces at all, or restrict them with AppArmor
(`kernel.apparmor_restrict_unprivileged_userns=1`). Then Flow starts Chrome without its sandbox and
says so in the interface.

## The sandbox in a virtual machine

With `./flow up --vm`, everything in the sandbox runs in a small virtual machine: the browsers, the
REPLs, and all users that keep them apart. Whoever breaks out of Chrome's sandbox and then finds a
hole in the kernel has the kernel of that machine, not that of your computer. The next wall is QEMU,
which provides the machine. It runs in the container that otherwise is the sandbox, as a user
without any rights, behind the same firewall once more, and with a seccomp filter of its own.

- It needs `/dev/kvm`, so Linux on a processor with virtualization. That is common on PCs and rare on
  rented servers, which are virtual machines themselves. On macOS and Windows it is not needed.
- The machine has its own disk, a file in the volume `machine`. The first time, your logins and files
  are copied to it. After that, the two ways of running Flow each keep their own, so what you do in
  one does not show up in the other. `./flow backup` and `restore` carry logins over.
- `FLOW_WORKSPACE`, a folder of your computer for the agent's files, is only read when the disk is made.
  The two do not share files after that. Download them in the interface.
- The disk grows with what is on it, up to `FLOW_VM_DISK`, 64 GB unless you set something else before
  the first start. `FLOW_VM_CPUS` limits how many processors it uses.
- It takes about 400 MB more memory, and starts some seconds later.
- The server gets in through a relay in the container, with a new key at each start. The relay does
  not trust the machine: it only offers sockets that have the names Flow uses.

The kernel is Debian's for cloud machines. It gets its updates with the image, like Chromium.

## Using Flow from another device

Do not publish the port to a network. The connection is not encrypted, and whoever reads along can
do everything in Flow. Two ways are safe:

- `./flow phone` makes Flow reachable for the devices in your own Tailscale network, over https. It
  runs `tailscale serve`, never `tailscale funnel`, which would open it to everybody.
  `tailscale serve reset` takes it back.
- An SSH tunnel needs nothing but a login on the machine that Flow runs on:

  ```bash
  ssh -N -L 7860:localhost:7860 you@that-machine
  ```

## Reporting a problem

Please report vulnerabilities privately through **Security → Report a vulnerability** on GitHub, not
in a public issue.
