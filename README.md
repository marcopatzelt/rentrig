# rentrig

A Claude Code skill that rents a cloud GPU on [Vast.ai](https://vast.ai) when your computer is too slow for a job:
rendering Blender frames, transcribing hours of audio, fine-tuning a small model. Claude rents the machine, runs the
job over SSH, downloads the results and destroys the machine. Every rental has a hard money cap and a deadline, and
two watchdogs destroy the machine at the deadline even if Claude or your laptop stops.

One Python file, standard library only. No server, no account other than Vast.

## Install

You need Python 3.9 or newer, `ssh`, `ssh-keygen` and `tar` (Linux and macOS have them), and
[Claude Code](https://claude.com/claude-code) if Claude should drive it.

```bash
git clone https://github.com/marcopatzelt/rentrig
mkdir -p ~/.claude/skills && cp -r rentrig/skills/rentrig ~/.claude/skills/
```

Claude Code finds the skill on its next start. The script also works on its own:
`python3 ~/.claude/skills/rentrig/scripts/rentrig.py --help`.

### Vast.ai key

1. Make an account on [vast.ai](https://vast.ai), add some credit (Billing), and make an API key at
   https://cloud.vast.ai/manage-keys/.
2. Give the key to rentrig in one of two ways:

```bash
# a) with Vast's own CLI, which writes ~/.config/vastai/vast_api_key
pip install vastai && vastai set api-key <your key>

# b) or as an environment variable, for example in your shell profile
export VAST_API_KEY=<your key>
```

rentrig reads the key from `VAST_API_KEY` or `~/.config/vastai/vast_api_key`, sends it only to console.vast.ai and
never prints it. It never goes to the rented machine. On the first rental rentrig makes its own SSH key in
`~/.rentrig/` and registers it with your Vast account.

## Use

Ask Claude in plain words:

> Render frames 1-250 of scene.blend on a rented GPU. Spend at most 1 dollar.

Claude says GPU, price, minutes and cap before it rents, and shows `proof` and `ledger` at the end. Or run the script
yourself:

```bash
S=~/.claude/skills/rentrig/scripts/rentrig.py
python3 $S offers --gpu RTX_4090 --max-price 0.50          # cheapest good offers
python3 $S rent --gpu RTX_4090 --minutes 30 --cap 0.30      # prints the id when SSH, GPU and both watchdogs are ready
python3 $S run <id> "nvidia-smi"
python3 $S put <id> ./scene.blend /root/
python3 $S get <id> /root/out ./
python3 $S destroy <id>
python3 $S proof     # "0 own machines left" - asked from the Vast API, not assumed
python3 $S ledger    # GPU, minutes, dollars and the reason for every rental
```

Recipes in [`skills/rentrig/recipes/`](skills/rentrig/recipes/): Blender render, Whisper transcription, LoRA
fine-tune (the LoRA recipe has not run end to end yet).

## What it costs

You pay Vast by the second for the machine; rentrig itself is free. Real rentals with rentrig in November 2026, all
on one RTX 4090 at 0.36 to 0.46 $ per hour:

| Job | Machine time | Cost |
| --- | --- | --- |
| Whisper large-v3-turbo, 8 recordings, 3.7 h of audio (127 s of GPU time) | 5.5 min | 0.035 $ |
| Smoke test: Blender default cube at 4096 samples (21 s) and a short Whisper clip | 3.0 min | 0.020 $ |
| Watchdog test, 6-minute deadline, not destroyed by hand | 6.1 min | 0.046 $ |

Failed starts count against the cap: rentrig books each one as if the machine ran until it was dropped.

## Safety

- **Hard cap.** The cap covers the whole rent call, failed tries included. Offers whose price times the minutes (plus
  the laptop watchdog's 30 s) does not fit are skipped.
- **Limits** in `~/.rentrig/config.json`: `daily_cap_usd` (10), `max_cap_per_rental_usd` (5), `min_credit_usd` (0),
  `max_price_per_gpu_hour` (1.0).
- **Two watchdogs.** The machine watchdog runs on the rented machine and deletes it at the deadline with the
  machine's own Vast key (`CONTAINER_API_KEY`, valid only for that machine). It is armed by the Vast onstart hook, the
  first thing Vast runs for us, and armed again over SSH; `rent` hands you the machine only after it has read back
  that the watchdog is armed with the right deadline and key. The laptop watchdog is a detached process on your
  computer: 30 s after the deadline it destroys the machine if it is still there, and keeps trying until Vast
  confirms. The ledger says which watchdog did it.
- **Tested for real** (28 November 2026): an RTX 4090 rented with a 6-minute deadline and not destroyed by hand. The
  machine started 36 s after the rent call, the onstart hook armed the machine watchdog 13 s later, and SSH answered
  after 59 s. The Vast API still listed the machine 0.2 s before the deadline and no longer 2.7 s after it. Ledger:
  "deadline reached (machine watchdog)", 6.1 min, 0.046 $. `proof`: 0 machines left.
- `destroy --all` and `proof` only touch machines that rentrig rented (label `rentrig`).
- While Vast still pulls the image, nothing of ours runs on the machine yet, so only the laptop watchdog can act.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests need no network and no Vast account: they run the real watchdog script against a fake Vast API on
127.0.0.1, and check the laptop watchdog and the price and cap math.

## See also

[expert-brain](https://github.com/marcopatzelt/expert-brain) builds a searchable knowledge base and a Claude skill
from everything one person said or wrote in public. It bundles rentrig to run Whisper on a rented GPU.

## License

MIT
