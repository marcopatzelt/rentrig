---
name: rentrig
description: Rent a cloud GPU on Vast.ai for work this computer cannot do fast or at all, with a hard money cap and automatic destroy. Use when a task needs a GPU or hours of compute - rendering Blender/Cycles frames, transcribing hours of audio with Whisper, fine-tuning (LoRA) or running open models, image or video generation - or when the user says "rent a GPU", "use a cloud GPU", "render this on a GPU", "train a model".
---

# rentrig

rentrig rents a GPU machine on Vast.ai, runs your commands on it over SSH and copies files up and down.
Every rental has a money cap and a deadline; two watchdogs destroy the machine at the deadline.
At the end you destroy the machine, `proof` asks Vast that none is left, and the ledger shows the cost.

Script: `scripts/rentrig.py` (Python standard library, `ssh`, `tar`). It needs a Vast API key in `VAST_API_KEY` or in
`~/.config/vastai/vast_api_key` (`pip install vastai && vastai set api-key <key>` writes that file). It makes its own
SSH key in `~/.rentrig/` and registers it with Vast. It never prints the API key.

## Commands
```bash
S=<this skill folder>/scripts/rentrig.py
python3 $S offers --gpu RTX_4090                          # cheapest good offers, $/h
python3 $S rent --gpu RTX_4090 --minutes 40 --cap 0.40    # rents, waits for SSH, the GPU and both watchdogs
python3 $S put <id> ./scene.blend /root/                  # file or folder INTO a remote folder
python3 $S run <id> "nvidia-smi && ls /root"
python3 $S get <id> /root/out ./                          # remote file or folder INTO a local folder (-> ./out)
python3 $S destroy <id>                                   # or --all (only machines rentrig rented)
python3 $S proof && python3 $S ledger                     # proof must say "0 own machines left"
python3 $S status                                         # running machines, minutes used, deadline
```
`rent` takes `--count N` (N GPUs on one machine), `--max-price` ($ per GPU hour, never above
`max_price_per_gpu_hour`), `--image` (default `pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime`: Python, pip, CUDA 12.4,
cuDNN 9; `apt-get` works) and `--disk` in GB (default 40).

## Safety rules (always)
1. **Say it before you rent.** Tell the user GPU, price per hour, minutes and cap in one line. Ask first if the cap
   is above 5 $ (`max_cap_per_rental_usd`).
2. **Every rental has `--minutes` and `--cap`.** Minutes = your estimate + 50 %, at least 20 (in rentrig's tests a
   machine answered SSH after 32 to 62 s, but a bad host can cost up to 10 minutes before rentrig drops it). The cap is
   hard: it covers failed tries too, and the script only picks offers whose price times the minutes (plus 30 s for the
   laptop watchdog) fits. It refuses rentals beyond `daily_cap_usd` and below `min_credit_usd` of Vast credit left.
3. **The watchdogs destroy the machine at the deadline**, even when the agent or the laptop stops. The machine
   watchdog runs on the machine and deletes it with the machine's own Vast key; the onstart hook starts it, and `rent`
   starts it again over SSH and checks it before it hands you the machine. The laptop watchdog is a detached process
   here: 30 s after the deadline it destroys the machine if it is still there. Do not rely on them; they are the last
   line.
4. **Destroy as soon as the results are downloaded.** Then run `proof` and `ledger` and show both to the user (GPU,
   minutes, dollars, why destroyed). Never end a task with a machine running.
5. **When anything is unclear about cost or state, destroy first, then ask.**
6. **Upload only what the job needs** (input files, your script). Never upload secrets, `.env` files or SSH keys.
7. **Start long jobs with `nohup ... &`** and check them with short `run` calls, so a dropped SSH connection does not
   stop the job.
8. Pick the cheapest GPU that fits: RTX 4090 (24 GB) for rendering, Whisper and LoRA on 7-8B models; A100/H100 80 GB
   only for bigger models; several machines only when the work splits (frames, files).

Limits live in `~/.rentrig/config.json` (defaults: `daily_cap_usd` 10, `max_cap_per_rental_usd` 5,
`min_credit_usd` 0, `max_price_per_gpu_hour` 1.0, `min_reliability` 0.98, `boot_minutes` 10, `ssh_minutes` 4,
`tries` 3, `laptop_grace_s` 30). Ledger: `~/.rentrig/ledger.jsonl` (the reason says which watchdog destroyed a machine).
Local watchdog log: `~/.rentrig/watchdog.log`; on the machine: `/opt/rentrig/watchdog.log`.

## Recipes
- `recipes/blender-render.md`: Cycles render on one or more GPUs by frame range, then ffmpeg.
- `recipes/whisper.md`: transcribe a folder of audio or video with faster-whisper.
- `recipes/finetune-lora.md`: LoRA fine-tune a small open model on your own JSONL, get the adapter back.

## When it fails
- "not reachable by SSH", "no GPU visible" or "machine watchdog not armed": the script destroys that machine and tries
  the next offer (3 tries).
- "no usable machine": raise the cap a little or pick another GPU, and tell the user.
- "DESTROY NOT CONFIRMED": tell the user at once and give the link https://cloud.vast.ai/instances/.
