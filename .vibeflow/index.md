# Working in this code

Only what [AGENTS.md](../AGENTS.md), [CONTRIBUTING.md](../CONTRIBUTING.md) and
[docs/architecture.md](../docs/architecture.md) do not say. Seen on 2027-01-01, after `e9ff200`. **Tried** means
done in a copy of the repository, with that result. Where this page and the code disagree, correct the page.

## Why it is like this

Look for the reason before calling something strange. The ones that decide something are in
[docs/architecture.md](../docs/architecture.md) and [docs/reliability.md](../docs/reliability.md). The story behind
them is in the bodies of the commits up to `60a77b3` and in `git show 07844bf:docs/architecture.md`.

## Which way to follow

| To | Do it like | Not like |
| --- | --- | --- |
| Speak in the chat | `Link.reply` from a tool, which survives a restart and counts as the answer. What the person needs to act on it goes along in `facts=`. Elsewhere `Store.owe`, then `Link.settle` | A sender of `Telegram` handed to another part. In `live` only `Link` has one. **Tried**: the request stays open |
| Wake the assistant | `Link.tell(..., facts=...)`, which keeps the message and the new position together. A `Notice` when it comes from an account. See `run` in `genius/news.py` | `Store.fact` and then `tell`, which `c228cd3` took out |
| Reuse a helper | Inside one of `genius/`, `computer/`, `window/` and `front/`. They run apart, which is why `stop` and `end`, `either` and `both`, and three `pour` look repeated | An import from one to another. **Tried** from `computer/`: every check passes, and the folder alone, which is all that its image has, does not open |

`docs/connectors.md` explains `see`. The service also looks in `connector.py` for `describe` (`genius/rules.py`),
`news` and `READS` (`genius/news.py`) and, for a `[program]`, `linked`, `left`, `share`, `TOOLS` and `call`
(`genius/programs.py`).

## What looks right and breaks

- **A column added to `TABLES`** in `genius/schema.py`. That is version 1, frozen. Add a step to `migrate` and
  raise `VERSION`. **Tried**: the whole suite passes, and a database that already exists fails on the first write.
- **A new field in `Asked`** in `genius/approvals.py`. A card waits in the database for up to a day, also across
  an upgrade. Read the field with `.get`, or migrate. **Tried**: without that, a yes sends nothing, and the
  card tells the person to check whether it went. The computer's `~/.genius/waiting` (`computer/delivery.py`) has
  the same risk.
- **The facts of an account** (`Store.fact`, one text for each name) are listed nowhere. `link` is the sign-in,
  `news` where the last look stopped, `looked` the last good one, `looks` the tools that only read, `owed` what waits
  to be read, and `why` the last failure. `down` is when the failure was last *told*, and not when it began. A new one
  needs no migration, but has to enter the list in `Store.bind`. **Tried**: if not, it passes to the next sign-in.
- **A fact that leads somebody to act**, like `window`, what the last browser button opens. Give it an end, as a card
  has a day, and take it out of a restored copy, in `prepare` of `genius/restore.py`.
- **What opens or ends something has to say what.** Each browser button leads to `/me/browser/<button>`, the plain
  address is only theirs, and the forms of a page go back to its own address. The name is in the path, because
  `browser.js` loads the page again by its path alone. **Tried**: with one address for all, a page that was already
  there opens what came after it.
- **Who holds a thing says whose it is.** The browser keeps which button opened it, `whose` in `window/window.py`, and
  gives what they left only to that one. **Tried**: with the service keeping it, a Done in the same moment as an Open,
  or a fall between the two, gives the assistant the bank they were in.
- **Where a site ends is for `site_of` to say**, in `genius/rules.py`, and never for the end of an address. For a key,
  ask `Key.opens`. The browser has its own `site_of`, and `window/Dockerfile` the same version of the list. **Tried**:
  with `on` alone, a password of `amazonaws.com` goes to the buckets of anyone.
- **The same rule names the keys, the files and the sessions** of what is already kept. **Tried**: with another rule
  alone, the true cookie of an older sign-in reaches the assistant when the site changes it. `Sites.retire`, at the
  start, takes away what is no longer of a single site.
- **What leaves the browser is of one site**, and `given` in `window/window.py` is where it stops. **Tried**: with one
  profile and without that, a request takes out the bank of their own browser, and the key of who signs them in.
- **Databases and sealed copies made since `60a77b3`** have to open. The copies of then have no manifest, and may not
  say the name of the folder. A new fact lets the version before go on with the same files. A new `VERSION` does not.
- **A new file that the host or a Mac runs** needs its Python in `pyproject.toml` and a line in
  `tests/test_runtimes.py`. Give one pattern to each file, because two have no order. **Tried**: `ruff format` by
  stdin ignores them all, unless the name of the file is absolute.
- **What `HOUSE.md` says about forgetting** has a copy for the laptop, `KNOW` in `deploy/laptop/said.py`.
- **A new kind of file, or a folder inside `genius/`.** `.dockerignore` lets files in by name. `tests/rig/up.sh`
  mounts the checkout over the images and hides what is missing. Only `tests/rig/install.py` runs them as built.
- **Two things of the browser page are written twice**, and no test compares them. The signs that it can type:
  `PASS` in `genius/static/browser.js`, and `SIGNS`, `LETTERS` and `NAMED` in `window/window.py`. The height of its
  bars: `BAR` and `TOOLS` in `genius/page.py`, and `genius/static/page.css`. They match today.
- **A loop added to the `TaskGroup` of `live`** in `genius/__main__.py`. What it raises stops the whole service.
  It happened with one account (`a5c39c6`). Catch what comes from outside inside the loop, as `look` does in
  `genius/news.py`.

## How to prove it

The commands in CONTRIBUTING.md take a little over a minute, almost all of it in four test files. Without them, the
rest of the suite runs in 7 seconds:

```sh
uv run --locked pytest -q --ignore=tests/test_whatsapp.py --ignore=tests/test_one_assistant.py \
  --ignore=tests/test_backup.py --ignore=tests/test_laptop.py
```

Recent tests have a file for each subject, and borrow the scene from an older one:

| Scene | From | What is real in it |
| --- | --- | --- |
| `House`, `live` | `tests/test_genius.py` | The door, the cards and the chat, with a made-up account |
| `Home`, `at_home` | `tests/test_connectors.py` | The same, with the connectors of `connectors/` |
| `Shop`, `at_the_shop` | `tests/test_sites.py` | The same, with a site where the person is signed in |
| `Desk`, `at_the_desk` | `tests/test_page.py` | The same, with the pages and the linking of accounts. `tools(desk)` in `tests/test_record.py` adds the assistant's tools |
| `Service`, `run` | `tests/test_hand_over.py` | The whole service through `live`, and its falls. The others do not see how `live` puts it together |
| another `Desk` | `tests/test_one_assistant.py` | The computer's agent and the link, with `tests/fake_claude.py` as the CLI |

- A test that opens a socket takes the fixture `short`. **Tried**: on a Mac, the path under `tmp_path` is too long.
- No command shows the pages of `genius/page.py` in a browser. **Tried**: the `Desk` of `tests/test_page.py` serves
  them on a socket file, and a relay from a local port to it is enough.
- No test opens a real browser. **Tried**: `window/window.py` opens the Chrome of a Mac, with `--headless=new`, when the
  screen and the window manager become a `sleep` and the test itself answers at `PORT`, its way out.
- `tests/fake_claude.py` imitates the CLI version that `computer/Dockerfile` pins. Change both, then run the rig.
- Two tests skip without the memory engine. Not run for this page: the rig, which needs Docker (in CI it takes six
  minutes, and passed at this commit), and the two exercises with a real model, which spend a subscription.
