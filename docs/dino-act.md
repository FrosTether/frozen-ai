# dino/act and dido: Frozen AI that can act, the Linux way

Frozen AI works like a Linux user account. In **user mode** it reads your notes
and answers, and it can't change anything. When you ask it to *do* something,
it writes a **dino/act** request. **`dido`** is the sudo for that request: it
shows every step, and nothing runs until you type your vault passphrase. Every
run keeps what it needs for **Undo**.

This is the same idea as SuFiDo (formerly Dinosaur) in CookAIe, where SuFiDo
lines up changes and a manager taps Approve, with one-tap Undo. Here the
"manager" is you, the Approve button is your passphrase, and it runs on your
own device.

## Try it

```bash
frozen chat --act
```

Ask for something like "make a shopping list with buns and patties". Frozen AI
answers, then dido asks:

```
[dido] Frozen AI is asking for kernel access (request a1b2c3):
       goal: Make a shopping list
  1. Make the file lists/shop.txt (2 lines)
     why: you asked
[dido] passphrase for jacob to run it (Enter = not now):
```

Type your passphrase to run it. Press Enter alone to leave it waiting.

In the app: Settings, **Actions (dido)**, Turn on. Requests show as a big yellow
card with a box for each step, a passphrase box, **Approve and run**, **Not now**
and **Say no**. After a run, the card turns green with an **Undo** button.

## The dido command

| Command | What it does |
|---|---|
| `dido list` | requests waiting for you |
| `dido show ID` | the steps of one request |
| `dido run ID` | approve and run it (asks for your passphrase) |
| `dido run ID --only 1,3` | run only some steps |
| `dido deny ID` | say no |
| `dido undo` | put the last run back (`dido undo RUN` for an older one) |
| `dido log` | what ran and what was undone |
| `dido where` | your workspace folder |
| `dido do file.write path=notes/a.txt text="hi"` | ask for an action yourself, then approve it |

`frozen dido ...` does the same thing.

## What dino/act can do

| Action | What it does | Undo |
|---|---|---|
| `memory.remember` (text) | adds a note to your vault | removes that note |
| `memory.forget` (text) | removes notes that match | puts them back |
| `file.write` (path, text) | makes or replaces a text file | the old text comes back, or the new file goes away |
| `file.append` (path, text) | adds text to the end of a file | cuts it back to the old length |
| `folder.make` (path) | makes a folder | removes it if it's still empty |

## The rules (the "kernel")

- **Nothing runs from a chat.** The model can only write a request. The engine
  saves it and stops.
- **Your passphrase, typed, every time.** `dido run` ignores `$FROZEN_PASS`, so a
  script or the model can't approve for you. Over HTTP (`frozen serve`), running
  needs `dido_passphrase` in the body, apart from the headers a chat app sends
  anyway, so an app has to ask you to type it on its Approve card.
- **Only what can be undone.** There is no shell command and no delete action.
  A file over 256 KB can't be replaced, because dido couldn't keep it for Undo.
- **One folder.** File actions stay inside your workspace folder (`dido where`).
  Full paths, `..`, `~` and links that point out are refused.
- **Undo is careful.** If you edited a file after dido changed it, Undo leaves it
  as you left it and tells you.
- **All or nothing.** If one step fails, the steps before it in that run are put
  back.
- **Private.** Waiting requests and the run log (with what Undo needs) live
  inside your encrypted vault. The last 50 runs can be undone.
- **Not because a note says so.** Frozen AI is told to ask only when you asked it
  to do something. If a note or a file tries to make it ask anyway, the yellow
  card still shows you exactly what it wants, and you can say no.

## HTTP (for apps like Liberty)

With `frozen serve`, send `"frozen_act": true` in a chat request. A request comes
back as `frozen.dino` (id, goal and steps). Then, with the usual
`X-Frozen-User` and `X-Frozen-Passphrase` headers:

- `POST /v1/dino/pending`, `/v1/dino/log`
- `POST /v1/dino/run` with `{"id": "...", "dido_passphrase": "typed by the person", "only": [1, 3]}`
- `POST /v1/dino/deny` with `{"id": "..."}`
- `POST /v1/dino/undo` with `{"run": "..."}` (or `{}` for the last run)

## Not yet

- The Android app doesn't have dido yet (the Settings card is hidden there).
- Liberty and CookAIe don't call it yet. SuFiDo's kitchen actions could become
  dino/act actions later, so both apps share one approval rule.
