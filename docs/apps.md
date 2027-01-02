# Frozen AI apps for Windows and Android

Both apps show the same bright, large-print screen and work the same way:

1. **Pick a brain size.** The app suggests the one that fits your device's memory
   (marked in blue). It downloads once from Hugging Face and its SHA-256 is pinned,
   so a swapped file is refused later.
2. **Open your vault.** Type your name and a passphrase (8+ characters). A new name
   makes a new vault. Nobody can reset a forgotten passphrase.
3. **Chat.** Type `remember: ...` to teach it about you; "My notes" lists and removes
   what it knows. Under each answer: **Play as tones**, **Locked tones** (encrypted
   with a tone passphrase of 16+ characters first) and **Play as music**. "Read tones" turns a tone file
   back into text.

Your vault stays on the device that made it. It uses the same file format as the
command-line version, so a vault (and tone files) move between PC and phone.

## Windows

- `FrozenAI-Setup-<version>.exe` installs for your user only (no admin prompt) and
  adds a Start menu and desktop shortcut. A portable `.zip` is built too.
- The window is an Edge or Chrome app window pointed at `http://127.0.0.1:8724`,
  which only answers this computer. Close Frozen AI with **Settings > Quit**.
- Brains: Tiny (Qwen3.5-0.8B), Small (2B), Full (9B, needs ~8 GB RAM) and Huge
  (Qwen4-35B-A3B, needs ~48 GB). The bundled llama-server is a CPU build that needs a
  processor with AVX2 (most PCs from 2013 on).
- **Let my phone use this PC** (Settings) opens port 8726 on your network. It only
  forwards chat requests to this PC's brain, and only with the six-word code shown on
  screen. Windows asks about the firewall the first time: allow private networks only.
- Uninstalling keeps `%USERPROFILE%\.frozen-ai` (your vault and the downloaded brain).
- The installer isn't code-signed yet, so Windows SmartScreen shows "Windows protected
  your PC". Click **More info**, then **Run anyway**.

## Android

- One APK for 64-bit phones and old 32-bit ones (Android 8 or newer).
- Brains: Tiny (Qwen3.5-0.8B, 2-3 GB phones) and Small (Qwen3.5-2B, 4 GB+), run by a
  llama.cpp server built into the app, on `127.0.0.1` only.
- Phones too small for a brain can pick **No brain on this phone: use my PC**. The
  vault still stays on the phone.
- **Send hard questions to my PC** (Settings): type the address and code your PC shows.
  Questions that look hard (code, plans, explanations, long prompts) go to the PC with
  the few notes that matter; if the PC is off, the phone answers itself. The vault
  itself never leaves the phone, and app backups are off so it never goes to a cloud
  backup.
- The current APK is a test build signed with a debug key. Android asks you to allow
  installs from your browser or file manager. A store-ready build needs a release
  signing key that you keep.

## Building

`.github/workflows/apps.yml` builds both on GitHub's machines for every pull request
and puts the files on the workflow run's page. It builds llama.cpp's `llama-server`
from the pinned tag in `LLAMA_TAG`. To try the desktop app from source on any OS:

```bash
pip install -e . && frozen app
```

(`frozen app` uses a `llama-server` on your PATH, or the one named by
`FROZEN_LLAMA_SERVER`.)
