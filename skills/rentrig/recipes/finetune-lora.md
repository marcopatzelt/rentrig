# Recipe: fine-tune your own model (LoRA) on one GPU

Train a small open model (7-8B parameters) on your own examples, e.g. your scripts or support answers, without owning a
GPU. One RTX 4090 (24 GB) fits a 4-bit 7-8B model with LoRA; use an 80 GB A100/H100 for bigger models.
Not yet run end to end with rentrig: check the first steps with short `run` calls.

1. Data: `train.jsonl`, one example per line: `{"messages": [{"role": "user", "content": "..."}, {"role": "assistant", "content": "..."}]}`.
   A few hundred good examples beat thousands of bad ones.
2. Rent: `rent --gpu RTX_4090 --minutes 90 --cap 1.00`.
3. Setup: `run <id> "pip install -q unsloth"` (it brings its own PyTorch); upload:
   `put <id> ./train.jsonl /root/`.
4. Train (no measured time yet: watch the first log lines and destroy if it is too slow for the cap):
   ```bash
   run <id> "cd /root && nohup python - > train.log 2>&1 <<'PY' &
   from unsloth import FastLanguageModel
   from datasets import load_dataset
   from trl import SFTTrainer, SFTConfig
   model, tok = FastLanguageModel.from_pretrained('unsloth/Qwen2.5-7B-Instruct-bnb-4bit', max_seq_length=2048, load_in_4bit=True)
   model = FastLanguageModel.get_peft_model(model, r=16, lora_alpha=16, target_modules=['q_proj','k_proj','v_proj','o_proj','gate_proj','up_proj','down_proj'])
   ds = load_dataset('json', data_files='train.jsonl')['train'].map(lambda e: {'text': tok.apply_chat_template(e['messages'], tokenize=False)})
   SFTTrainer(model=model, tokenizer=tok, train_dataset=ds, args=SFTConfig(output_dir='out', num_train_epochs=2, per_device_train_batch_size=2, gradient_accumulation_steps=4, learning_rate=2e-4, logging_steps=10, dataset_text_field='text')).train()
   model.save_pretrained('adapter'); tok.save_pretrained('adapter')
   PY"
   ```
5. Watch: `run <id> "tail -3 /root/train.log"`. Quick test on the machine (before/after on 3 prompts), then
   `get <id> /root/adapter ./` (gives `./adapter`).
6. `destroy <id>`, `proof`, `ledger`. Run the adapter later with Ollama/llama.cpp or rent again for inference.
