# Frozen AI test token (FZT) and the encrypted training set

People can choose to give Frozen AI a training example. It is encrypted on
their device to one trainer. If the trainer accepts it, they earn FZT.

**FZT is a prototype with no value.** It only works next to FrostQore's
zero-value OM-REHEARSAL chain. There is no sale, no exchange and no wallet app.

## What pays, and what doesn't

| | Pays |
|---|---|
| An example the trainer read and accepted | FZT: one 1,000 FZT pot per settlement, split by how much of the text is new |
| RandomX shares and icelinker proofs on FrostQore | that chain's own test coin, under its own rules; never FZT |
| Streaming a game, listening, or leaving something running | nothing: a video can be replayed or faked |

The training set never touches a block's sine. The sine stays fixed by the
chain, so every node still renders the same audio.

## Try it

Start an icelinker in a frost-qore checkout. It runs the test chain:

```bash
bash scripts/icelink.sh YOUR_QOIN_ME_ADDRESS
```

**Trainer** (once the chain has its first block, about five minutes):

```bash
frozen token start --port 35541
```

Send `frozen-token-invite.json` to contributors, and tell them its code another
way, such as in person. If the code differs, someone swapped the file.

**Contributor.** It shows exactly what will be shared and asks first:

```bash
frozen token give --ask "Why does ice float?" --answer "It is less dense than water."
```

Send `contribution.json` back. Any channel will do, because it is encrypted.

**Trainer:**

```bash
frozen token receive contribution.json
frozen token review
frozen token accept ID ID --port 35541
frozen token anchor --port 35541 --bin-dir ../frost-qore/target/release
```

The last command waits until a block has notarized the settlement, usually five
to ten minutes. The next settlement has to come at least 12 blocks later (about
an hour).

`frozen token dataset` writes the accepted examples for `scripts/train_lora.py`.
That file is plain text, so delete it after training.

**Anyone** with a copy of the `frozen-token` folder and their own node:

```bash
frozen token check --port 35541
```

Other commands: `address`, `balance`, `send ADDRESS AMOUNT`, `given`,
`withdraw ID` and `reject ID`.

## How it works

- **Encryption:** each example gets its own key from X25519 + ML-KEM-768, then
  AES-256-GCM. The ledger holds only a hash of the encrypted bytes.
- **Signatures:** ML-DSA-65. Keys live in the owner's encrypted vault. Losing
  the vault or its passphrase loses the FZT.
- **Ledger:** a signed, hash-chained file. The trainer puts records in order,
  but can't forge anyone's transfer, contribution or withdrawal. Changing an old
  entry breaks every later one.
- **Icelinker as notary:** `frozen token anchor` makes normal icelinker proofs
  whose payout address is a hash of the ledger. The block that carries one proves
  the ledger existed then. The test coins those proofs earn are burned. A block
  keeps the 32 best proofs, so it keeps making them until one gets in.
- **Supply:** at most 33,000,000 FZT, minted only by settlements. No premine.
  Each settlement needs the previous one to be notarized in an earlier block, so
  the trainer can't mint faster than the chain runs or backdate anything.

## Limits, so nobody is surprised

- **It has one operator.** The trainer decides what to accept, can refuse
  records, and could accept their own examples. That is visible in the ledger,
  not prevented. A token people hold for real would need its rules in FrostQore
  consensus, and several independent trainers.
- **The trainer can read what you give.** It is private from everybody else.
- **You can withdraw an example, not un-train a model.** The trainer's copy
  deletes the file, but you are trusting them not to have kept another. A keyed
  fingerprint of its phrases stays, so the same text can't be sold twice. You
  keep the FZT you earned.
- **The new-text score is not a quality score.** Fresh nonsense scores well,
  so the trainer has to read each example. One person can use many addresses;
  that never makes the pot bigger, but it does take a bigger share of it.
- **The private-data warning is basic.** It spots emails, long numbers and keys.
  It misses names, addresses and recovery phrases.
- **Anyone with the ledger sees** addresses, amounts, sizes and times.
- If the test chain is reset or reorganized, old block references stop matching.
- No independent security review yet. Get one, and legal advice, before any
  version with value.
