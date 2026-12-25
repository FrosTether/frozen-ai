"""Optional: train a personal LoRA adapter from your own exported vault.

    frozen export my-data.jsonl
    python scripts/train_lora.py my-data.jsonl --base Qwen/Qwen3.5-2B --out my-adapter

Needs a GPU (or a lot of patience) and:  pip install torch transformers peft trl datasets
The adapter is yours: it stays next to your vault and is never uploaded by
this script. The base model files are not changed.

Status: written for transformers/peft/trl as of late 2026; not yet run end to
end in this repo's CI (no GPU there). Start with a 0.8B or 2B base.
"""
import argparse


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data")
    ap.add_argument("--base", default="Qwen/Qwen3.5-2B")
    ap.add_argument("--out", default="frozen-adapter")
    ap.add_argument("--epochs", type=int, default=2)
    ap.add_argument("--rank", type=int, default=16)
    a = ap.parse_args()

    from datasets import load_dataset
    from peft import LoraConfig
    from trl import SFTConfig, SFTTrainer

    ds = load_dataset("json", data_files=a.data, split="train")
    trainer = SFTTrainer(
        model=a.base,
        train_dataset=ds,
        peft_config=LoraConfig(r=a.rank, lora_alpha=2 * a.rank, lora_dropout=0.05, target_modules="all-linear",
                               task_type="CAUSAL_LM"),
        args=SFTConfig(output_dir=a.out, num_train_epochs=a.epochs, per_device_train_batch_size=2,
                       gradient_accumulation_steps=4, learning_rate=2e-4, logging_steps=10,
                       save_strategy="epoch", report_to=[]),
    )
    trainer.train()
    trainer.save_model(a.out)
    print(f"Saved your adapter to {a.out}. To use it with llama.cpp, convert it with "
          f"convert_lora_to_gguf.py and start llama-server with --lora.")


if __name__ == "__main__":
    main()
