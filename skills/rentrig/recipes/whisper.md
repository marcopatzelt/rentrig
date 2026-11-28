# Recipe: transcribe hours of audio with faster-whisper

Measured with rentrig (28 Nov 2026, one RTX 4090 at 0.381 $/h): 8 recordings, 3.7 h of audio, transcribed with
large-v3-turbo in 127 s of GPU time (about 100 times real time). The whole machine, from rent to destroy, ran 5.5 min
and cost 0.035 $ (SSH ready after 32 s; upload and `pip install faster-whisper` 1 min 40 s).

1. Rent: `rent --gpu RTX_4090 --minutes <audio hours x 4 + 20> --cap <...>` (generous: large-v3-turbo needs about
   35 s of GPU time per hour of audio, plus the setup).
2. Setup: `run <id> "pip install -q faster-whisper"`.
3. Upload the audio (`put <id> ./audio /root/`) or download it on the machine (yt-dlp, URLs).
4. Transcribe. faster-whisper needs the CUDA libraries from the image's pip packages on `LD_LIBRARY_PATH`, else it stops
   with "libcublas.so.12 is not found":
   ```bash
   run <id> "cd /root && export LD_LIBRARY_PATH=\$(python -c 'import os, nvidia.cublas.lib as b, nvidia.cudnn.lib as c; \
     print(os.path.dirname(b.__file__) + \":\" + os.path.dirname(c.__file__))'):\$LD_LIBRARY_PATH && nohup python - > whisper.log 2>&1 <<'PY' &
   from faster_whisper import WhisperModel
   import pathlib, json
   m = WhisperModel('large-v3-turbo', device='cuda', compute_type='float16')
   out = pathlib.Path('out'); out.mkdir(exist_ok=True)
   for f in sorted(pathlib.Path('audio').glob('*')):
       segs, info = m.transcribe(str(f), vad_filter=True)
       (out / (f.stem + '.json')).write_text(json.dumps(
           [{'start': s.start, 'end': s.end, 'text': s.text} for s in segs], ensure_ascii=False))
   print('done')
   PY"
   ```
5. Watch: `run <id> "ls /root/out | wc -l; tail -2 /root/whisper.log"`.
6. `get <id> /root/out ./` (gives `./out`), then `destroy <id>`, `proof`, `ledger`.
