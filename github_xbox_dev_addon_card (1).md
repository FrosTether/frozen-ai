# GitHub Card: Xbox Dev Mode Companion Addon — Frozen Intelligence + RandomX (`WAVENOTE_QOIN_RX2_V1`)

**Repository:** `FrosTether/FrostGTA` (or `FrosTether/FrostAIGPT`)

**Labels:** `xbox-dev-mode`, `uwp-x64`, `frozen-intelligence`, `randomx`, `frostgta`, `ci-windows-latest`

**Status:** Ready for Implementation / CI Packaging

**Target Platform:** Xbox Series X|S & Xbox One (Developer Mode — `x64` UWP `.appx` / `.msixbundle`)

## Objective

mBuild and ship a standalone **Xbox Dev Mode UWP Companion Addon** (`FrostLink.XboxUWP`) that runs safely alongside **GTA VI**, converts non-sensitive device telemetry and verified save-diff parameters into **`WAVENOTE_QOIN_RX2_V1` RandomX-domain hashes**, and feeds deterministic micro-training updates to **FrozenAI (`FrozenAI-MMT-Tiny-v0`)** through **Frozen Intelligence (`frozengpt.finux.tech`)**.

## Architecture & Data Flow

1. **Sandboxed Device Telemetry & Parameter Capture (Zero Retail Memory Touch)**

   * Runs strictly inside the Xbox Dev Mode UWP app sandbox (never reads or hooks retail GTA VI GPU/RAM memory).

   * Collects safe local device signals:

     * CPU/frame-pacing timing jitter, UWP compute benchmark counters (GEMM GFLOPs, SHA-256 MB/s).

     * Verified GTA VI `SARC0005` (`ASAV v2`) daily save-diff metadata + `QOIN_CHAR_VIEW_V1` watch-only `save_binding_tag` (Jason & Lucia).

     * `FACE_MORPH_HEX_V1` 96-byte clamped 3D morph commitment (zero raw photos/biometrics).

2. **RandomX-Domain Hash Binding (`WAVENOTE_QOIN_RX2_V1`)**

   * Canonicalizes device telemetry + save-delta parameters into a deterministic seed buffer:

     ```
     rx_input = WAVENOTE_QOIN_RX2_V1 || device_telemetry_hash || save_binding_tag || epoch_timestamp
     
     
     ```

   * Produces RandomX-compatible work commitments (`qoin-pow` / `WAVENOTE_QOIN_RX2_V1`) without exposing any private spend keys or `.spend.opus` material.

3. **Frozen Intelligence Training Bridge (`frozengpt.finux.tech`)**

   * Streams anonymized, hash-verified feature batches from the Xbox UWP companion to **Frozen Intelligence** (`frozengpt.finux.tech`, Gemini-only active cloud AI policy) and updates local **FrozenAI-MMT-Tiny** weights.

   * Records verifiable compute receipts against the player's public `QOIN_LOCK_V2` / `fc…` address (`PAYOUTS_ENABLED = False` and `$0` initial balance until mainnet verification).

4. **Embedded Deacon's Garage & Guided Platform UI**

   * Ships with the bundled **FrostGTA Guided Wizard** (Xbox / PS5 / PC selector, `gta6-save-to-anything v3.5.0` pull/push workflow, Qoin watch-only dependency import, and MediaPipe 478-landmark + hex-signed morph studio).

## Hard Guardrails

* **Watch-Only Security:** Never import, store, or transmit `.spend.opus`, private spend keys, or mnemonics on Xbox or in GitHub Actions.

* **Playability First:** Never overwrite live `SARC0005` compressed LZ4 payloads without Save Garage's real `xboxsave.py` / `encsave.py` trailer recomputation and a read-only backup in `vault_originals/`.

* **Chain Isolation:** Do not modify Frostchain / FrostQoin mainnet consensus, Cryptodoku, or FrostCrush.

* **Free CI Runners Only:** Build `.appx` / `.msix` exclusively on GitHub-hosted `windows-latest` runners (never `self-hosted`).

## Acceptance Criteria

* \[ \] `.github/workflows/build-xbox-uwp.yml` compiles `FrostLink.XboxUWP` (`x64` Release `.appx`) on `windows-latest` and uploads the sideloadable bundle as a GitHub Release artifact.

* \[ \] Xbox Dev Mode Portal (`https://<xbox-ip>:11443`) installs the `.appx` cleanly and launches the FrostGTA + Deacon's Garage WebView.

* \[ \] Device telemetry + save-diff parameters hash cleanly under `WAVENOTE_QOIN_RX2_V1` with deterministic verification and zero retail GTA memory access.

* \[ \] Watch-only `QOIN_CHAR_VIEW_V1` (`frostview.json`) binds both Jason and Lucia, detects test incoming transfers, and rejects any spend-signing attempt.

* \[ \] Frozen Intelligence training endpoint accepts hash-verified batches and logs checkpoint deltas (`FrozenAI-MMT-Tiny`) with `PAYOUTS_ENABLED = False`.