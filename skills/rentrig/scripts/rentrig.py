#!/usr/bin/env python3
"""rentrig: rent GPUs on Vast.ai from your coding agent, with a hard money cap and automatic destroy.

Python standard library, ssh and tar. Needs a Vast API key in VAST_API_KEY or ~/.config/vastai/vast_api_key (the
file `vastai set api-key <key>` writes). The key goes only to console.vast.ai and is never printed.

  rentrig.py offers  [--gpu RTX_4090] [--count 1]
  rentrig.py rent    --minutes 30 --cap 0.30 [--gpu RTX_4090] [--count 1] [--image IMG] [--disk 40]
  rentrig.py run     <id> <command>
  rentrig.py put     <id> <local file or folder> <remote folder>
  rentrig.py get     <id> <remote file or folder> <local folder>
  rentrig.py destroy <id> | --all
  rentrig.py status | ledger | proof

Safety: the cap covers the whole rent call, failed tries included. Two watchdogs destroy the machine at the deadline:
one on the machine itself (Vast onstart hook, the instance's own key) and one detached process on this computer.
Every rental is written to ~/.rentrig/ledger.jsonl. `destroy --all` and `proof` touch only machines labelled rentrig.
"""
import argparse
import json
import os
import posixpath
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("RENTRIG_HOME", Path.home() / ".rentrig"))
LEDGER, CONFIG, KEY = HOME / "ledger.jsonl", HOME / "config.json", HOME / "id_ed25519"
API, LABEL = "https://console.vast.ai", "rentrig"
DEFAULT_IMAGE = "pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime"  # Python, CUDA 12.4, cuDNN 9; 3.3 GB
DEFAULTS = {"daily_cap_usd": 10.0, "max_cap_per_rental_usd": 5.0, "min_credit_usd": 0.0, "max_price_per_gpu_hour": 1.0,
            "min_reliability": 0.98, "min_inet_down_mbps": 300, "min_inet_up_mbps": 100, "min_cuda": 12.4,
            "boot_minutes": 10, "ssh_minutes": 4, "tries": 3}
PULL_ERRORS = ("pull access denied", "manifest unknown", "error pulling", "failed to pull", "no such image",
               "repository does not exist", "unauthorized: authentication required")

# Runs on the machine at its start (Vast onstart hook), before SSH works: no tmux on SSH logins, and a watchdog that
# deletes this machine at the deadline with the instance's own key (CONTAINER_API_KEY, valid only for this machine).
ONSTART = r"""touch /root/.no_auto_tmux
mkdir -p /opt/rentrig && cat > /opt/rentrig/watchdog.sh <<'RENTRIG_EOF'
#!/bin/bash
D=${1:-0}; [ "$D" = now ] && D=0
L=/opt/rentrig/watchdog.log
command -v curl > /dev/null || (apt-get update -qq && apt-get install -y -qq curl ca-certificates) > /dev/null 2>&1
while [ "$(date +%s)" -lt "$D" ]; do sleep 20; done
E=$(tr '\0' '\n' < /proc/1/environ 2> /dev/null)
ID=${CONTAINER_ID:-$(sed -n 's/^CONTAINER_ID=//p' <<< "$E" | head -1)}
[ -n "$ID" ] || ID=$(sed -n 's/^VAST_CONTAINERLABEL=C\.//p' <<< "$E" | head -1)
K=${CONTAINER_API_KEY:-$(sed -n 's/^CONTAINER_API_KEY=//p' <<< "$E" | head -1)}
echo "$(date -u +%FT%TZ) deadline reached, deleting instance ${ID:-unknown}" >> "$L"
for i in 1 2 3 4 5; do
  printf 'header = "Authorization: Bearer %s"\n' "$K" \
    | curl -s -m 30 -K - -X DELETE "https://console.vast.ai/api/v0/instances/$ID/" >> "$L" 2>&1
  echo >> "$L"; sleep 30
done
RENTRIG_EOF
chmod 700 /opt/rentrig/watchdog.sh
setsid nohup bash /opt/rentrig/watchdog.sh DEADLINE > /dev/null 2>&1 < /dev/null &
"""


class VastError(Exception):
    pass


def config():
    c = dict(DEFAULTS)
    if CONFIG.exists():
        c.update(json.loads(CONFIG.read_text()))
    return c


# ---- Vast REST API (the endpoints the official vastai CLI uses) --------------------------------------------------------
def api_key():
    key = os.environ.get("VAST_API_KEY", "").strip()
    for p in (Path.home() / ".config/vastai/vast_api_key", Path.home() / ".vast_api_key"):
        if not key and p.is_file():
            key = p.read_text().strip()
    if not key:
        raise VastError("no Vast API key: make one at https://cloud.vast.ai/manage-keys/, then run "
                        "`vastai set api-key <key>` or set VAST_API_KEY")
    return key


def api(method, path, body=None, params=None, tries=3):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    data = None if body is None else json.dumps(body).encode()
    for n in range(tries):
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {api_key()}", "Content-Type": "application/json", "User-Agent": "rentrig"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (429, 500, 502, 503, 504) and n < tries - 1:
                time.sleep(3 * (n + 1))
                continue
            raise VastError(f"Vast {method} {path.split('?')[0]}: HTTP {e.code} {e.read()[:200].decode(errors='replace')}")
        except (urllib.error.URLError, OSError, ValueError) as e:
            if n < tries - 1:
                time.sleep(3 * (n + 1))
                continue
            raise VastError(f"Vast {method} {path}: {type(e).__name__}")


def instances():
    """Every instance in the account (all pages). Raises VastError when the answer is unknown, never returns 'empty'."""
    out, params = [], {"select_filters": "{}", "order_by": json.dumps([{"col": "id", "dir": "asc"}]), "limit": 25}
    for _ in range(100):
        d = api("GET", "/api/v1/instances/", params=params)
        if not isinstance(d, dict) or not isinstance(d.get("instances"), list):
            raise VastError("the Vast instance list has an unknown shape")
        out += d["instances"]
        if not d.get("next_token"):
            return out
        params["after_token"] = d["next_token"]
    raise VastError("the Vast instance list did not end")


def instance(iid):
    d = api("GET", f"/api/v0/instances/{int(iid)}/", params={"owner": "me"})
    i = d.get("instances") if isinstance(d, dict) else None
    return (i[0] if i else None) if isinstance(i, list) else i


def credit():
    d = api("GET", "/api/v0/users/current/")
    return float(d["credit"]) if isinstance(d, dict) and d.get("credit") is not None else None


def offers(gpu, count, max_dph, disk):
    c = config()
    q = {"verified": {"eq": True}, "external": {"eq": False}, "rentable": {"eq": True}, "rented": {"eq": False},
         "num_gpus": {"eq": count}, "gpu_name": {"in": [gpu.replace("_", " ")]}, "dph_total": {"lte": max_dph},
         "reliability": {"gte": c["min_reliability"]}, "inet_down": {"gte": c["min_inet_down_mbps"]},
         "inet_up": {"gte": c["min_inet_up_mbps"]}, "cuda_max_good": {"gte": c["min_cuda"]},
         "disk_space": {"gte": disk}, "order": [["dph_total", "asc"]], "type": "on-demand", "limit": 64,
         "allocated_storage": disk}
    d = api("POST", "/api/v0/bundles/", q) or {}
    seen, out = set(), []
    for o in sorted(d.get("offers") or [], key=lambda o: float(o.get("dph_total") or 99)):
        ip = o.get("public_ipaddr")
        if not ip or ip in seen or (o.get("end_date") and float(o["end_date"]) - time.time() < 4 * 3600):
            continue  # one offer per host, no host that leaves within 4 h
        seen.add(ip)
        out.append(o)
    return out


def address(inst):
    """(host, port): the direct SSH port when the host maps 22/tcp, else the Vast SSH proxy."""
    p = (inst.get("ports") or {}).get("22/tcp")
    if inst.get("public_ipaddr") and p and p[0].get("HostPort"):
        return inst["public_ipaddr"], int(p[0]["HostPort"])
    if inst.get("ssh_host") and inst.get("ssh_port"):
        return inst["ssh_host"], int(inst["ssh_port"])
    return None


# ---- ledger ---------------------------------------------------------------------------------------------------------
def log(entry):
    HOME.mkdir(parents=True, exist_ok=True)
    with LEDGER.open("a") as f:
        f.write(json.dumps({"at": time.time(), **entry}) + "\n")


def rentals():
    """One record per instance id, merged from the ledger lines."""
    out = {}
    for line in LEDGER.read_text().splitlines() if LEDGER.exists() else []:
        if line.strip():
            e = json.loads(line)
            out.setdefault(int(e["id"]), {}).update(e)
    return out


def worst(r):
    """Actual cost of a finished rental, worst case (until its deadline) of a running one."""
    if r.get("end"):
        return r.get("cost_usd", 0)
    return r.get("dph", 0) * max(0, r.get("deadline", r.get("start", 0) + r.get("minutes_max", 0) * 60) - r.get("start", 0)) / 3600


def committed_today():
    day = time.strftime("%Y-%m-%d")
    return sum(worst(r) for r in rentals().values() if time.strftime("%Y-%m-%d", time.localtime(r.get("start", 0))) == day)


# ---- SSH ------------------------------------------------------------------------------------------------------------
def ensure_key():
    """rentrig's own SSH key (made once), registered with the Vast account. Returns the public key."""
    HOME.mkdir(parents=True, exist_ok=True)
    pub = Path(str(KEY) + ".pub")
    if not KEY.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "rentrig", "-f", str(KEY)], check=True)
    text = pub.read_text().strip()
    if text.split()[1] not in json.dumps(api("GET", "/api/v0/ssh/")):
        api("POST", "/api/v0/ssh/", {"ssh_key": text})
    return text


def ssh_base(iid, host, port):
    kh = HOME / "known_hosts"
    kh.mkdir(parents=True, exist_ok=True)  # one file per machine: hosts reuse IPs and ports
    return ["ssh", "-i", str(KEY), "-p", str(port), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={kh / str(iid)}",
            "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=8",
            "-o", "LogLevel=ERROR", f"root@{host}"]


def where(iid):
    r = rentals().get(int(iid), {})
    if r.get("host"):
        return r["host"], r["port"]
    a = address(instance(iid) or {})
    if not a:
        raise VastError(f"instance {iid} has no SSH address (not running, or not yours)")
    return a


def ssh_try(iid, addr, command, timeout=40):
    try:
        r = subprocess.run(ssh_base(iid, *addr) + [command], capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "ssh timed out"


# ---- destroy and watchdog -------------------------------------------------------------------------------------------
def gone(iid):
    return all(int(i.get("id", -1)) != int(iid) for i in instances())


def destroy(iid, why, tries=4):
    """Delete, then confirm with the instance list that it is gone. Books the cost once."""
    iid = int(iid)
    for _ in range(tries):
        try:
            api("DELETE", f"/api/v0/instances/{iid}/", {})
        except VastError:
            pass
        for _ in range(10):
            try:
                if gone(iid):
                    return book(iid, why)
            except VastError:
                pass
            time.sleep(6)
    raise VastError(f"DESTROY NOT CONFIRMED for {iid}: destroy it now at https://cloud.vast.ai/instances/")


def book(iid, why):
    r = rentals().get(iid, {})
    if r.get("end") or not r.get("start"):
        print(f"destroyed {iid} ({why})", flush=True)
        return
    minutes = (time.time() - r["start"]) / 60
    cost = round(r.get("dph", 0) * minutes / 60, 4)
    log({"id": iid, "end": time.time(), "minutes": round(minutes, 1), "cost_usd": cost, "why": why})
    print(f"destroyed {iid} after {minutes:.1f} min, about ${cost:.3f} ({why})", flush=True)


def watchdog(iid, deadline):
    """Detached process: destroy the instance at the deadline, and keep trying until the API confirms it."""
    while time.time() < deadline:
        time.sleep(min(30, max(1, deadline - time.time())))
        if rentals().get(iid, {}).get("end"):
            return
    for _ in range(120):
        if rentals().get(iid, {}).get("end"):
            return
        try:
            destroy(iid, "deadline reached (watchdog)")
            return
        except VastError as e:
            print(time.strftime("%F %T"), iid, e, flush=True)
            time.sleep(60)


# ---- rent -----------------------------------------------------------------------------------------------------------
def rent(a):
    c = config()
    if a.minutes < 10:
        raise VastError("--minutes must be at least 10: a machine needs 1 to 10 minutes to start")
    if a.cap > c["max_cap_per_rental_usd"]:
        raise VastError(f"cap ${a.cap} is above max_cap_per_rental_usd ${c['max_cap_per_rental_usd']} ({CONFIG}); "
                        "ask the user first")
    if committed_today() + a.cap > c["daily_cap_usd"]:
        raise VastError(f"daily cap ${c['daily_cap_usd']} would be exceeded (${committed_today():.2f} used or held today)")
    have = credit()
    held = sum(max(0, worst(r) - r.get("dph", 0) * (time.time() - r.get("start", 0)) / 3600)
               for r in rentals().values() if not r.get("end"))
    if have is None or have - a.cap - held < c["min_credit_usd"]:
        raise VastError(f"Vast credit ${have} minus this cap would fall below min_credit_usd ${c['min_credit_usd']}")
    pub = ensure_key()
    max_dph = min(a.cap * 60 / a.minutes, c["max_price_per_gpu_hour"] * a.count)
    spent, tries = 0.0, 0
    for o in offers(a.gpu, a.count, max_dph, a.disk):
        dph = float(o["dph_total"])
        if tries >= c["tries"] or spent + dph * a.minutes / 60 > a.cap:
            break
        t0 = time.time()
        deadline = t0 + a.minutes * 60
        body = {"client_id": "me", "image": a.image, "env": {"NVIDIA_DRIVER_CAPABILITIES": "all"}, "disk": a.disk,
                "label": LABEL, "onstart": ONSTART.replace("DEADLINE", str(int(deadline))),
                "runtype": "ssh_direc ssh_proxy", "cancel_unavail": True}
        try:
            res = api("PUT", f"/api/v0/asks/{int(o['id'])}/", body)
        except VastError as e:
            print(f"offer {o['id']} not rented: {e}")
            continue
        if not isinstance(res, dict) or not res.get("new_contract"):
            print(f"offer {o['id']} not rented: {str(res)[:160]}")
            continue
        iid, tries = int(res["new_contract"]), tries + 1
        log({"id": iid, "gpu": f"{o['num_gpus']}x {o['gpu_name']}", "dph": dph, "cap": a.cap, "minutes_max": a.minutes,
             "start": t0, "deadline": deadline, "offer": o["id"], "where": o.get("geolocation"), "image": a.image})
        with (HOME / "watchdog.log").open("a") as wl:
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "_watch", str(iid), str(deadline)],
                             start_new_session=True, stdin=subprocess.DEVNULL, stdout=wl, stderr=wl)
        try:
            api("POST", f"/api/v0/instances/{iid}/ssh/", {"ssh_key": pub})
        except VastError:
            pass  # account keys usually reach new machines anyway; the SSH check below decides
        print(f"rented {iid}: {o['num_gpus']}x {o['gpu_name']} in {o.get('geolocation')} at ${dph:.3f}/h. Deadline "
              f"{time.strftime('%H:%M', time.localtime(deadline))}, then the watchdogs destroy it. Waiting for SSH ...",
              flush=True)
        try:
            why = wait_ready(iid, t0, deadline, c)
        except KeyboardInterrupt:
            destroy(iid, "rent interrupted")
            raise
        if why is None:
            return
        destroy(iid, why)
        spent += rentals()[iid].get("cost_usd", 0)
    raise VastError(f"no usable machine after {tries} tries (${spent:.3f} spent on them). Raise the cap a little or "
                    "pick another GPU.")


def wait_ready(iid, t0, deadline, c):
    """None when SSH and the GPU answer; else the reason to destroy this machine and try the next offer."""
    running, last = None, "no SSH address yet"
    while True:
        try:
            inst = instance(iid)
        except VastError:
            inst = {}  # a short API hiccup is not a reason to give up
        if inst is None and time.time() - t0 > 60:
            return "the machine disappeared while starting"
        inst = inst or {}
        msg = str(inst.get("status_msg") or "").strip()
        if any(e in msg.lower() for e in PULL_ERRORS):
            return f"image could not be pulled: {msg[:160]}"
        a = address(inst)
        if inst.get("actual_status") == "running":
            running = running or time.time()
            if a:
                rc, out = ssh_try(iid, a, "echo ssh-ok; nvidia-smi -L")
                if rc == 0 and "GPU 0" in out:
                    log({"id": iid, "host": a[0], "port": a[1], "ready_s": round(time.time() - t0)})
                    print(f"ready after {time.time() - t0:.0f} s: {out.splitlines()[-1]}\n"
                          f"ssh {shlex.join(ssh_base(iid, *a))}\nDestroy it when the results are downloaded.")
                    return None
                last = out[-300:] or f"ssh exit {rc}"
                if "ssh-ok" in out:
                    return f"no GPU visible: {last}"
        if running and time.time() - running > c["ssh_minutes"] * 60:
            return f"running, but no SSH after {c['ssh_minutes']} min: {last}"
        if not running and time.time() - t0 > c["boot_minutes"] * 60:
            return f"not running after {c['boot_minutes']} min (status {inst.get('actual_status')}: {msg[:120]})"
        if time.time() > deadline - 30:
            return "deadline reached while starting"
        time.sleep(8)


# ---- files ----------------------------------------------------------------------------------------------------------
def put(iid, local, remote):
    p = Path(local).resolve()
    dest = shlex.quote(remote)
    tar = subprocess.Popen(["tar", "-C", str(p.parent), "-czf", "-", p.name], stdout=subprocess.PIPE)
    ssh = subprocess.Popen(ssh_base(iid, *where(iid)) + [f"mkdir -p {dest} && tar -C {dest} -xzf -"], stdin=tar.stdout)
    tar.stdout.close()
    return ssh.wait() or tar.wait()


def get(iid, remote, local):
    remote = remote.rstrip("/") or "/"
    parent, name = posixpath.dirname(remote) or ".", posixpath.basename(remote)
    Path(local).mkdir(parents=True, exist_ok=True)
    ssh = subprocess.Popen(ssh_base(iid, *where(iid)) + [f"tar -C {shlex.quote(parent)} -czf - {shlex.quote(name)}"],
                           stdout=subprocess.PIPE)
    tar = subprocess.Popen(["tar", "-C", str(local), "-xzf", "-"], stdin=ssh.stdout)
    ssh.stdout.close()
    return tar.wait() or ssh.wait()


# ---- commands -------------------------------------------------------------------------------------------------------
def own(all_instances):
    known = {i for i, r in rentals().items() if not r.get("end")}
    return [i for i in all_instances if i.get("label") == LABEL or int(i["id"]) in known]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest="cmd", required=True)
    for name in ("offers", "rent"):
        x = s.add_parser(name)
        x.add_argument("--gpu", default="RTX_4090")
        x.add_argument("--count", type=int, default=1)
        x.add_argument("--disk", type=int, default=40)
    r = s.choices["rent"]
    r.add_argument("--minutes", type=float, required=True)
    r.add_argument("--cap", type=float, required=True)
    r.add_argument("--image", default=DEFAULT_IMAGE)
    x = s.add_parser("run"); x.add_argument("id"); x.add_argument("command", nargs=argparse.REMAINDER)
    x = s.add_parser("put"); x.add_argument("id"); x.add_argument("local"); x.add_argument("remote")
    x = s.add_parser("get"); x.add_argument("id"); x.add_argument("remote"); x.add_argument("local")
    x = s.add_parser("destroy"); x.add_argument("id", nargs="?"); x.add_argument("--all", action="store_true")
    for name in ("status", "ledger", "proof"):
        s.add_parser(name)
    x = s.add_parser("_watch"); x.add_argument("id", type=int); x.add_argument("deadline", type=float)
    a = p.parse_args()

    if a.cmd == "offers":
        for o in offers(a.gpu, a.count, config()["max_price_per_gpu_hour"] * a.count, a.disk)[:10]:
            print(f"{o['id']:>10}  {o['num_gpus']}x {o['gpu_name']:<10} ${float(o['dph_total']):.3f}/h  "
                  f"rel {float(o.get('reliability2') or o.get('reliability') or 0):.3f}  {o.get('geolocation', '')}")
    elif a.cmd == "rent":
        rent(a)
    elif a.cmd == "run":
        cmd = " ".join(a.command[1:] if a.command[:1] == ["--"] else a.command)
        sys.exit(subprocess.run(ssh_base(a.id, *where(a.id)) + [cmd]).returncode)
    elif a.cmd == "put":
        sys.exit(put(a.id, a.local, a.remote))
    elif a.cmd == "get":
        sys.exit(get(a.id, a.remote, a.local))
    elif a.cmd == "destroy":
        if a.all:
            ids = [int(i["id"]) for i in own(instances())]
        elif a.id and (int(a.id) in rentals() or any(int(i["id"]) == int(a.id) for i in own(instances()))):
            ids = [int(a.id)]
        else:
            raise VastError("give an instance id that rentrig rented, or --all (other machines are never touched)")
        for i in ids:
            destroy(i, "destroyed by command")
        if not ids:
            print("nothing to destroy")
    elif a.cmd == "status":
        recs = rentals()
        for i in own(instances()):
            r = recs.get(int(i["id"]), {})
            print(f"{i['id']}  {i.get('num_gpus')}x {i.get('gpu_name')}  {i.get('actual_status')}  "
                  f"{(time.time() - r.get('start', time.time())) / 60:.0f}/{r.get('minutes_max', '?')} min  "
                  f"${float(i.get('dph_total') or 0):.3f}/h  deadline "
                  f"{time.strftime('%H:%M', time.localtime(r['deadline'])) if r.get('deadline') else '?'}")
        print(f"used or held today: ${committed_today():.2f} of ${config()['daily_cap_usd']}")
    elif a.cmd == "ledger":
        total = 0
        for iid, r in rentals().items():
            total += r.get("cost_usd", 0)
            print(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(r.get('start', 0)))}  {iid}  {r.get('gpu')}  "
                  f"${r.get('dph', 0):.3f}/h  {r.get('minutes', 'running')} min  ${r.get('cost_usd', '?')}  "
                  f"{r.get('why', '')}")
        print(f"total ${total:.2f}")
    elif a.cmd == "proof":
        end = time.time() + 90  # destroy is asynchronous: wait up to 90 s
        while (left := own(alle := instances())) and time.time() < end:
            time.sleep(5)
        others = len(alle) - len(left)
        print(("0 own machines left" if not left else f"STILL RUNNING: {[i['id'] for i in left]}") +
              f" (Vast API, {time.strftime('%H:%M')}; {others} other machines in the account, not touched; "
              f"credit ${credit() or 0:.2f})")
        sys.exit(1 if left else 0)
    elif a.cmd == "_watch":
        watchdog(a.id, a.deadline)


if __name__ == "__main__":
    try:
        main()
    except VastError as e:
        sys.exit(f"rentrig: {e}")
