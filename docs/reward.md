# Node reward: earn test FrostQoins for running Frozen AI

Run Frozen AI, answer a round's public questions, and earn a share of the
coins FrostQore holds for AI trainers (10% of every block). Test chains only:
the coins have no value.

## How you earn

1. A checker gives you a round file.
2. You answer it with your own copy of the model:

   ```bash
   frozen reward prove --round frozen-reward-round.json --model ~/models/brain.gguf --address YOUR_QOIN_ME_ADDRESS
   ```

3. Send `frozen-reward-claim.json` back before the round's deadline block.
4. If your answers check out, you're on the round's reward sheet. Your share
   arrives in your Qoin.me wallet once three of the chain's five payout keys
   approve your line, and can be spent 60 blocks later.

Every runner who passes gets an equal share of the round's pot.

## What stays private

The claim holds your address and your answers to the round's questions. Those
questions are public, harmless ones ("Give one practical tip that involves a
kettle and salt"). Your vault, notes and chats are never opened or sent.

## Why faking it earns nothing

- **Questions are new each round:** they come from a block that didn't exist
  before, so nobody can answer early.
- **Questions are yours:** they're made from your address too, so someone
  else's answers don't fit your questions, and copying a claim fails.
- **Answers are re-checked:** each checker re-asks a few of your questions on
  the same pinned model. Which ones depends on the deadline block, so you
  can't guess them. Made-up or other-model answers don't match.
- **One pass per address per round,** and two claims with the same answers
  both count as one.

## For checkers

```bash
frozen reward round --network NET --seed-block BLOCK --height H --deadline D \
  --model-sha256 SHA --pot ATOMS --start NEXT_TRAINING_PAYOUT
frozen reward check claims/*.json --round frozen-reward-round.json \
  --model ~/models/brain.gguf --deadline-block DEADLINE_BLOCK_ID
```

Take claims only until the deadline block appears, because after that the
checked questions are known. `check` writes `frozen-reward-sheet.txt`; compare
it with the other checkers, then approve it in frost-qore with
`qoinlocker approve-sheet` (see frost-qore `docs/AI-REWARDS.md`).

## Limits

- It proves you ran this model on these questions, not that you helped
  anyone. Very short answers prove little.
- Greedy answers can drift a little between machines, so a match needs 80%
  similar text. Checkers on different hardware might disagree about a claim;
  a line pays only when three of them sign the same sheet.
- With 3 of 8 questions checked, someone who answers only some questions
  honestly still has a chance to pass. Raise `--checks` for a stricter round.
- One person with many addresses does more work for more pay, like mining.
- Payout rounds run on a GENESIS-TEST charter chain. `frozen node run` still
  runs only OM-REHEARSAL, which holds training coins but names no payout keys.
