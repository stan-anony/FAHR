#!/usr/bin/env python3
'Local Hugging Face full/LoRA SFT on pretokenized reviewed sessions.'
from __future__ import annotations

import argparse
import json
from pathlib import Path

import torch
from torch.utils.data import Dataset
from transformers import AutoConfig, AutoModelForCausalLM, AutoTokenizer, Trainer, TrainingArguments, set_seed


def linear_lr_factor(step: int, total_steps: int, warmup_steps: int, min_lr_ratio: float) -> float:
    if step < warmup_steps:
        return max(0, step) / max(1, warmup_steps)
    progress = min(1.0, max(0.0, (step - warmup_steps) / max(1, total_steps - warmup_steps)))
    return 1.0 - (1.0 - min_lr_ratio) * progress


class LinearMinLRTrainer(Trainer):
    def __init__(self, *args, min_learning_rate: float, **kwargs):
        super().__init__(*args, **kwargs)
        self.min_learning_rate = min_learning_rate

    def create_scheduler(self, num_training_steps: int, optimizer=None):
        if self.lr_scheduler is None:
            warmup_steps = self.args.get_warmup_steps(num_training_steps)
            min_lr_ratio = self.min_learning_rate / self.args.learning_rate
            self.lr_scheduler = torch.optim.lr_scheduler.LambdaLR(
                optimizer if optimizer is not None else self.optimizer,
                lambda step: linear_lr_factor(step, num_training_steps, warmup_steps, min_lr_ratio),
            )
            self._created_lr_scheduler = True
        return self.lr_scheduler


class ReviewedSessions(Dataset):
    def __init__(self, path: Path):
        self.rows = []
        for number, line in enumerate(path.open(encoding="utf-8"), 1):
            if not line.strip():
                continue
            item = json.loads(line)
            metadata = item["metadata"]
            tokens = metadata["input_ids"]
            mask = metadata["loss_mask"]
            if len(tokens) < 2 or len(tokens) != len(mask) or not any(mask[1:]):
                raise ValueError(f"invalid token mask at {path}:{number}")
            self.rows.append((tokens, mask))
        if not self.rows:
            raise ValueError(f"empty training dataset: {path}")

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index):
        tokens, mask = self.rows[index]
        return {"input_ids": tokens, "labels": [token if keep else -100 for token, keep in zip(tokens, mask)]}


class PadSessions:
    def __init__(self, pad_token_id: int):
        self.pad_token_id = pad_token_id

    def __call__(self, features):
        length = max(len(feature["input_ids"]) for feature in features)
        return {
            "input_ids": torch.tensor([
                feature["input_ids"] + [self.pad_token_id] * (length - len(feature["input_ids"]))
                for feature in features
            ], dtype=torch.long),
            "attention_mask": torch.tensor([
                [1] * len(feature["input_ids"]) + [0] * (length - len(feature["input_ids"]))
                for feature in features
            ], dtype=torch.long),
            "labels": torch.tensor([
                feature["labels"] + [-100] * (length - len(feature["labels"]))
                for feature in features
            ], dtype=torch.long),
        }


def zero3_config(offload_parameters: bool = False) -> dict:
    zero = {
        "stage": 3,
        "offload_optimizer": {"device": "cpu", "pin_memory": True},
        "overlap_comm": True,
        "contiguous_gradients": True,
        "reduce_bucket_size": "auto",
        "stage3_prefetch_bucket_size": "auto",
        "stage3_param_persistence_threshold": "auto",
        "stage3_gather_16bit_weights_on_model_save": True,
    }
    if offload_parameters:
        zero["offload_param"] = {"device": "cpu", "pin_memory": True}
    return {
        "bf16": {"enabled": "auto"},
        "optimizer": {
            "type": "AdamW",
            "params": {"lr": "auto", "betas": "auto", "eps": "auto", "weight_decay": "auto"},
        },
        "zero_optimization": zero,
        "gradient_accumulation_steps": "auto",
        "gradient_clipping": "auto",
        "train_batch_size": "auto",
        "train_micro_batch_size_per_gpu": "auto",
        "steps_per_print": 1000000,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--epochs", type=float, default=2)
    parser.add_argument("--mode", choices=("full", "lora"), default="lora")
    parser.add_argument("--deepspeed-config", type=Path)
    parser.add_argument("--offload-parameters", action="store_true")
    parser.add_argument("--rank", type=int, default=32)
    parser.add_argument("--alpha", type=int, default=32)
    parser.add_argument("--learning-rate", type=float)
    parser.add_argument("--min-learning-rate", type=float, default=1e-6)
    parser.add_argument("--warmup-ratio", type=float, default=0.05)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--grad-accum", type=int, default=2)
    args = parser.parse_args()
    if args.mode == "lora" and (args.deepspeed_config or args.offload_parameters):
        parser.error("DeepSpeed options require --mode full")
    if args.deepspeed_config and args.offload_parameters:
        parser.error("configure offload_param in the custom DeepSpeed config instead")
    if args.deepspeed_config and not args.deepspeed_config.is_file():
        parser.error(f"DeepSpeed config does not exist: {args.deepspeed_config}")
    if args.learning_rate is None:
        args.learning_rate = 2e-5 if args.mode == "full" else 2e-4
    if args.batch_size <= 0 or args.grad_accum <= 0 or args.epochs <= 0:
        parser.error("batch-size, grad-accum and epochs must be positive")
    if args.rank <= 0 or args.alpha <= 0:
        parser.error("rank and alpha must be positive")
    if not args.learning_rate > 0 or not 0 <= args.min_learning_rate <= args.learning_rate:
        parser.error("learning-rate must be positive and min-learning-rate must be between 0 and learning-rate")
    if not 0 <= args.warmup_ratio < 1:
        parser.error("warmup-ratio must be in [0, 1)")
    if args.seed < 0:
        parser.error("seed must be nonnegative")
    set_seed(args.seed)

    tokenizer = AutoTokenizer.from_pretrained(args.model, trust_remote_code=True)
    if tokenizer.pad_token_id is None:
        if tokenizer.eos_token_id is None:
            raise ValueError("tokenizer has no padding or EOS token")
        tokenizer.pad_token = tokenizer.eos_token

    deepspeed = None
    if args.mode == "full":
        deepspeed = str(args.deepspeed_config) if args.deepspeed_config else zero3_config(args.offload_parameters)
    training = TrainingArguments(
        output_dir=str(args.output),
        num_train_epochs=args.epochs,
        per_device_train_batch_size=args.batch_size,
        gradient_accumulation_steps=args.grad_accum,
        learning_rate=args.learning_rate,
        weight_decay=0.1 if args.mode == "full" else 0.0,
        adam_beta2=0.98 if args.mode == "full" else 0.999,
        deepspeed=deepspeed,
        lr_scheduler_type="linear",
        warmup_ratio=args.warmup_ratio,
        seed=args.seed,
        data_seed=args.seed,
        bf16=True,
        gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
        ddp_find_unused_parameters=False,
        logging_steps=5,
        save_strategy="steps",
        save_steps=50,
        save_total_limit=3,
        report_to="none",
        remove_unused_columns=False,
    )
    config = AutoConfig.from_pretrained(args.model, trust_remote_code=True)
    model_class = AutoModelForCausalLM
    if any("ForConditionalGeneration" in architecture for architecture in (config.architectures or [])):
        from transformers import AutoModelForImageTextToText
        model_class = AutoModelForImageTextToText
    model = model_class.from_pretrained(args.model, torch_dtype=torch.bfloat16, trust_remote_code=True)
    model.config.use_cache = False
    if args.mode == "lora":
        from peft import LoraConfig, get_peft_model

        model = get_peft_model(model, LoraConfig(
            r=args.rank,
            lora_alpha=args.alpha,
            lora_dropout=0.0,
            target_modules=[
                "q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj",
                "in_proj_qkv", "in_proj_z", "in_proj_b", "in_proj_a", "out_proj",
            ],
            task_type="CAUSAL_LM",
            bias="none",
        ))
        model.print_trainable_parameters()
    else:
        model.requires_grad_(True)
        print("Hugging Face full-parameter SFT: all model parameters are trainable, uses DeepSpeed ZeRO-3")
    trainer = LinearMinLRTrainer(
        model=model,
        args=training,
        min_learning_rate=args.min_learning_rate,
        train_dataset=ReviewedSessions(args.data),
        data_collator=PadSessions(tokenizer.pad_token_id),
        processing_class=tokenizer,
    )
    trainer.train()
    final_dir = args.output / ("final_model" if args.mode == "full" else "final_adapter")
    trainer.save_model(str(final_dir))
    if trainer.is_world_process_zero():
        tokenizer.save_pretrained(str(final_dir))


if __name__ == "__main__":
    main()
