# Recipe: Blender (Cycles) render on rented GPUs

Numbers from one real scene (Nov 2026; a meadow, 2304x1296, 64 samples, about 1.5 million grass instances): one RTX 4090
needs about 20 s per frame and process and runs 3 processes in parallel, so 300 frames took about 35 min (about
0.26 $ at 0.44 $/h, calculated). A laptop CPU (Ryzen AI 9 HX 370) needed 85 s for one frame of it, so 300 frames would take about
7 h (projected from that one frame, not measured). rentrig test (28 Nov 2026): Blender setup 38 s, the default cube at
4096 samples in 21 s (OptiX).

1. Estimate: minutes = frames x seconds per frame / (60 x processes x machines) + 10 min for start and setup.
2. Rent: `rent --gpu RTX_4090 --minutes <estimate x 1.5> --cap <price x hours x 1.2>` (one call per machine).
3. Install Blender on each machine (use the version the .blend was saved with; 4.5 LTS here):
   ```bash
   run <id> "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
     xz-utils libxi6 libxxf86vm1 libxfixes3 libxrender1 libgl1 libsm6 libxkbcommon0 libegl1 > /dev/null && \
     curl -sL https://download.blender.org/release/Blender4.5/blender-4.5.17-linux-x64.tar.xz | tar -xJ -C /opt && \
     ln -sf /opt/blender-4.5.17-linux-x64/blender /usr/local/bin/blender && blender --version | head -1"
   ```
4. Pack textures first (File > External Data > Pack Resources), then upload: `put <id> ./scene.blend /root/`.
5. Split the frames: machine k of N renders frames `start + k*chunk` to `start + (k+1)*chunk - 1`. On one 24 GB card
   run 2-3 processes with separate ranges:
   ```bash
   run <id> "mkdir -p /root/out && cd /root && \
     nohup blender -b scene.blend -E CYCLES -o /root/out/f_#### -s 1 -e 100 -a -- --cycles-device OPTIX > r1.log 2>&1 &"
   ```
6. Watch: `run <id> "ls /root/out | wc -l; tail -1 /root/r1.log"`. Download: `get <id> /root/out ./` (gives `./out`).
7. Encode here: `ffmpeg -framerate 30 -i out/f_%04d.png -c:v libx264 -crf 16 -pix_fmt yuv420p film.mp4`.
8. `destroy <id>`, `proof`, `ledger`.
