# rentrig

A Claude Code skill that rents a cloud GPU on [Vast.ai](https://vast.ai) when your computer is too slow for a job:
rendering Blender frames, transcribing hours of audio, fine-tuning a small model. Claude rents the machine, runs the
job over SSH, downloads the results and destroys the machine. Every rental has a hard money cap and a deadline, and
two watchdogs destroy the machine at the deadline even if Claude or your laptop stops.

One Python file, standard library only. No server, no account other than Vast.

## Install

```bash
git clone https://github.com/marcopatzelt/rentrig
mkdir -p ~/.claude/skills && cp -r rentrig/skills/rentrig ~/.claude/skills/
```

Give it a Vast API key (make one at https://cloud.vast.ai/manage-keys/, and add some credit):

```bash
pip install vastai && vastai set api-key <your key>    # or: export VAST_API_KEY=<your key>
```

rentrig makes its own SSH key in `~/.rentrig/` on the first rental and registers it with your Vast account.

## Use

Ask Claude in plain words:

> Render frames 1-250 of scene.blend on a rented GPU. Spend at most 1 dollar.

Or run the script yourself:

```bash
S=~/.claude/skills/rentrig/scripts/rentrig.py
python3 $S rent --gpu RTX_4090 --minutes 30 --cap 0.30   # prints the instance id when SSH and the GPU answer
python3 $S run <id> "nvidia-smi"
python3 $S put <id> ./scene.blend /root/
python3 $S get <id> /root/out ./
python3 $S destroy <id>
python3 $S proof     # "0 own machines left" - asked from the Vast API, not assumed
python3 $S ledger    # GPU, minutes, dollars and reason for every rental
```

Recipes in `skills/rentrig/recipes/`: Blender render, Whisper transcription, LoRA fine-tune.

## Safety

- The cap covers the whole rent call, failed tries included. Offers whose price times the minutes does not fit are
  skipped.
- Limits in `~/.rentrig/config.json`: `daily_cap_usd` (10), `max_cap_per_rental_usd` (5), `min_credit_usd` (0).
- At the deadline a watchdog on the machine deletes it with the machine's own Vast key, and a detached process on
  your computer deletes it too and keeps trying until Vast confirms.
- `destroy --all` and `proof` only touch machines that rentrig rented (label `rentrig`).
- Your API key is read from `VAST_API_KEY` or `~/.config/vastai/vast_api_key`, sent only to console.vast.ai and never
  printed. It never goes to the rented machine.

## License

MIT
