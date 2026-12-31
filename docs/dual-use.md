# Dual use: Frozen AI plus a FrostQore node

The machine that runs Frozen AI can also help the FrostQoin chain by running
FrostQore's `qoin-node`, which checks every block it receives, and the IceLynx
viewer. The AI itself doesn't validate blocks; these are separate programs that
Frozen AI starts and looks after.

```bash
frozen node run --bin-dir /path/to/frost-qore/target/release
```

What it does:

- Starts `qoin-node DATA PORT OM-REHEARSAL` at the lowest CPU and disk priority,
  pinned to one core by default (`--cores N` to change), so the model keeps the
  rest of the machine.
- Starts `icelynx --http 127.0.0.1:8088 PORT` so you can watch the chain in a
  browser on that machine (`--no-viewer` to skip).
- Restarts the node if it crashes, and stops both programs on Ctrl-C or SIGTERM.
- `frozen node status` asks the node for its network, height and block count.

Limits in this version, on purpose:

- Only the zero-value **OM-REHEARSAL** network can be started. QTST, QOIN-RC and
  OM-SHARED are refused until the owner approves a live network.
- Loopback only. `QOIN_PUBLIC_ADDR` and `QOIN_PEERS` are removed from the node's
  environment, so it opens no public port and follows no peers, and the viewer
  must listen on 127.0.0.1.
- Nothing here mines for value, spends, or creates a genesis.
- In the current frost-qore code, running a verifying node or IceLynx earns
  nothing; rewards go to miners and sealers. Paying verifier nodes would be a
  consensus change in frost-qore, not something Frozen AI can add.
- Running the model itself can earn test coins through `frozen reward`; see
  [reward.md](reward.md).

Build the two programs first, in a frost-qore checkout:

```bash
cargo build --release --locked -p qoin-node -p icelynx
```

Tested Dec 25 2026 against frost-qore main: the node came up on OM-REHEARSAL at
nice 19 on one core, `frozen node status` read it, the viewer answered on
127.0.0.1, no public port opened even with `QOIN_PUBLIC_ADDR` set, and SIGTERM
stopped both programs.
