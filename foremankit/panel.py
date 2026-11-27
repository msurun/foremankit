"""Backend of the ForemanKit VS Code panel: status of router and llama-server, the model list and the action commands.

The VS Code extension (vscode-extension/) is only a thin shell: it runs `python -m foremankit.panel <what>` and shows the
JSON this module prints. Keeping the logic here makes it testable and keeps the extension free of build steps.

    status                  router up?, llama-server up (model, context size), context fill reported by the gateway
    models                  every .gguf next to llama/start-llama.ps1 with its tuned profile (speed, context, offload)
    command <action> ...    the PowerShell line the extension runs in a visible terminal (long jobs: start, tune, sweep)
    start-router | stop-router | start-server --model F [--slots N] | stop-server | router-direct | router-normal
    role <orchestrator|worker|both>    what the local server is for
    profile-set --model F --fields '{"ctx": 65536, "temp": 0.6}'    hand-picked launch parameters
    orchestrator --name <worker|this>    serve Claude Code from another machine of the lab
    worker-test --name N    reachability, lab key and a short generation
    worker-enable true|false --name N    let the router use a worker or not
    pair-host | pair-state | pair-find | pair-join --ip I --port P --code C [--replace]
                   pair lab computers: show a code here, find hosts, join with a code (foremankit/pairing.py)
    supervisor-set haiku|agy|auto    who supervises bulk_code (Claude Haiku agent, Antigravity `foremankit supervise`, or auto per task)
    delegation-set true|false --name paid|free|local|agy|all    switch delegation (everything on Claude when all is off)
    delegations    delegated tasks, who did them and what they cost (today, last days)
    night-run on|off|status [--hours N --max N]    unattended local work until the deadline or the continue limit
    workers | worker-add --name N --url U [--accept A --priority P] | worker-remove --name N
    thinking --levels low=false,high=true    quick actions executed here (router-direct/-normal edit the VS Code
                            settings: the window must be reloaded afterwards)
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import datetime
import functools
import importlib.util
import io
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx

from foremankit import (
    budget,
    escalation,
    lead,
    lead_rules,
    model_watch,
    pairing,
    panel_agent_runs,
    presets,
    pricing,
    strata,
    upstream,
)
from foremankit import delegation as delegation_module
from foremankit.agent_lock import LockTimeout, _is_stale, _remove, _try_create
from foremankit.config import (
    _read_yaml,
    config_dir,
    load_env,
    read_env_file,
    state_dir,
    write_env_values,
)
from foremankit.driver import local_drives
from foremankit.gateway import DEFAULTS as GATEWAY_DEFAULTS
from foremankit.gateway import (
    LOCAL_ROLE_FILE,
    ORCHESTRATOR_FILE,
    local_role,
    orchestrator_target,
)
from foremankit.night_run import read_night, start_night, stop_night
from foremankit.nodes import (
    LAUNCH_SLOTS_FILE,
    LEVELS,
    WORKERS_FILE,
    _addresses,
    _url,
    ensure_key,
    load_nodes,
    load_workers,
    self_name,
)
from foremankit.providers import normalize_toggle
from foremankit.state import StateStore

ROOT = Path(__file__).resolve().parents[1]
LLAMA = ROOT / "llama"
SERVER_URL = os.getenv("LLAMACPP_URL", "http://127.0.0.1:8080")
PROBE_TIMEOUT_S = 1.0
STATE_LOCK_WAIT_S = 30.0
STATE_LOCK_POLL_S = 0.05
KAGGLE_URL_VAR, KAGGLE_KEY_VAR = "FOREMANKIT_NODE_KAGGLE_LAN", "KAGGLE_LLM_KEY"   # orchestrator.yaml upstreams.kaggle
CONTEXT_FRESH_S = 600          # the gateway's context counter older than this is not shown
PROFILE_FIELDS = ("ctx", "tg_tok_s", "ncmoe", "threads", "kv_cache", "reasoning", "think_budget", "temp", "manual")
# manual launch parameters: name -> (type, lowest, highest); None allowed for ncmoe (dense model or --fit decides)
MANUAL_RANGES = {"ctx": (int, 2048, 262144), "ncmoe": (int, 0, 99), "threads": (int, 1, 64),
                 "think_budget": (int, 0, 32768), "temp": (float, 0.0, 2.0)}
MANUAL_CHOICES = {"kv_cache": ("f16", "q8_0", "q4_0"), "reasoning": ("off", "on")}
SERVER_START_GRACE_S = 12  # seconds to catch failures during model allocation
SERVER_START_POLL_S = 1  # seconds between process and log checks
SERVER_ERROR_LINES = 3  # nonempty stderr lines included in the panel error
MODEL_MEMORY_FACTOR = 1.15  # allow 15 percent overhead beyond model weights
MIB_PER_GIB = 1024
SERVER_FAILURE_MARKERS = ("out of memory", "failed to load model", "error loading model")
SLOTS_DEFAULT = 4   # parallel slots (llama-server -np), same default as start-llama.ps1 -Slots
SLOTS_MAX = 16      # sanity cap: the context -c is shared, so many slots leave each one a tiny window
SERVER_LOG = "llama-server.log"   # in the temp folder: output of the server started from the panel
# What the same tokens would cost on Claude (USD per million tokens, input/output; Anthropic list prices of 2026-10-06,
# Haiku up to 100K prompt tokens). Cache discounts are ignored, so the figure is an upper bound.
CLAUDE_PRICES = {"haiku-5.5": (0.10, 0.50), "sonnet-5.5": (2.00, 10.00)}
RECENT_CALLS = 8              # delegated calls shown in the panel
HISTORY_DAYS = 7              # daily cost bars
PAIRING_STATE_FILE = "pairing.json"      # state dir: what the running pairing host shows (code, waiting/paired/expired)
PAIRED_PRIORITY = 5                       # a freshly paired lab computer ranks above the default worker priority
ROLES = {"orchestrator": "off", "worker": "on", "both": "auto"}   # role -> router toggle `llm:self` (delegated tasks)
WORKER_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")   # Claude Code's effort slider, lowest first
THINKING_LINE = re.compile(r"^thinking_by_effort:.*$", re.MULTILINE)
MOE_NAME = re.compile(r"-A\d+B", re.IGNORECASE)   # Qwen3.6-35B-A3B, gemma-4-26B-A4B: active-parameter suffix of MoE models


def probe(url: str, key: str | None = None) -> dict[str, Any] | None:
    """JSON answer of a GET, or None when nothing answers (or the answer is not JSON).

    The lab key is attached when this machine has one: a llama-server started with -Share locks its endpoints, so a
    keyless /props would return 401 and the panel would wrongly show the server as still starting.
    Pass an empty key explicitly for an external worker whose credential is absent."""
    key = read_lab_key() if key is None else key
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT_S) as answer:
            return json.loads(answer.read())
    except (OSError, ValueError):
        return None


def port_open(port: int) -> bool:
    """True when something accepts a TCP connection on localhost:port (any HTTP answer counts, even a 404)."""
    import socket
    with socket.socket() as sock:
        sock.settimeout(PROBE_TIMEOUT_S)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def server_process_running() -> bool:
    """True when a llama-server process exists. Without an answer on /props that means it is still loading the model."""
    if os.name != "nt":
        return subprocess.run(["pgrep", "-x", "llama-server"], capture_output=True, check=False).returncode == 0
    listing = subprocess.run(["tasklist", "/FI", "IMAGENAME eq llama-server.exe", "/NH"], capture_output=True, text=True,
                             check=False).stdout
    return "llama-server.exe" in listing


def server_status() -> dict[str, Any]:
    """llama-server: up?, the model it serves and the context size it was started with."""
    props = probe(SERVER_URL.rstrip("/") + "/props")
    if props is None:
        return {"up": False, "starting": server_process_running()}
    settings = props.get("default_generation_settings", {})
    return {"up": True, "model": props.get("model_alias") or props.get("model_path", "?"), "n_ctx": settings.get("n_ctx"),
            "slots": props.get("total_slots"), "engine": "strata" if strata_serving() else "llama.cpp"}


def strata_serving() -> bool:
    """True when the server on SERVER_URL is Strata (its /health names the service), not llama-server."""
    health = probe(SERVER_URL.rstrip("/") + "/health")
    return bool(health) and health.get("service") == "strata"


def context_usage() -> dict[str, Any] | None:
    """How full the local model's window is, as last reported by the gateway; None when stale or absent."""
    try:
        usage = json.loads((state_dir() / "gateway_context.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if time.time() - usage.get("time", 0) > CONTEXT_FRESH_S:
        return None
    return {"tokens": usage["tokens"], "window": usage["window"]}


def status() -> dict[str, Any]:
    """Everything the panel header shows."""
    port = int(_read_yaml(config_dir() / "orchestrator.yaml").get("port", 8081))
    return {"router": {"up": port_open(port), "port": port}, "server": server_status(), "context": context_usage(),
            "direct_mode": direct_mode(), "role": local_role(), "delegation": delegation_switches(), "supervisor": supervisor_choice(), "night": night_status(),"orchestrator": orchestrator_status(), "orchestrator_mode": orchestrator_mode_status(), "preset": preset_status(), "prices": prices_status(), "budget": budget_status(), "llama_installed": llama_installed(), "kaggle": kaggle_status(),
            "thinking": get_thinking()}


def load_profiles() -> tuple[dict[str, Any], str]:
    """(profiles.json, this machine's fingerprint); the fingerprint comes from the tuner so both always agree."""
    spec = importlib.util.spec_from_file_location("tune_llama", LLAMA / "tune_llama.py")
    tuner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tuner)
    profiles = json.loads((LLAMA / "profiles.json").read_text(encoding="utf-8"))
    return profiles, tuner.fingerprint()[0]


def model_entry(path: Path, profiles: dict[str, Any], machine: str) -> dict[str, Any]:
    """One row of the model list: file, size and, when tuned for this machine, the stored profile."""
    profile = profiles.get(f"{machine} || {path.stem.lower()}")
    entry = {"file": path.name, "size_gb": round(path.stat().st_size / 2**30, 1), "tuned": profile is not None,
             "moe": bool(MOE_NAME.search(path.name))}
    if profile:
        entry.update({key: profile.get(key) for key in PROFILE_FIELDS})
    return entry


def list_models() -> list[dict[str, Any]]:
    """Every .gguf in llama/ (and $FOREMANKIT_MODELS_DIR), vision projectors skipped, sorted by name."""
    folders = [LLAMA] + ([Path(os.environ["FOREMANKIT_MODELS_DIR"])] if os.getenv("FOREMANKIT_MODELS_DIR") else [])
    files = sorted((path for folder in folders if folder.is_dir() for path in folder.glob("*.gguf") if "mmproj" not in path.name),
                   key=lambda path: path.name.lower())
    try:
        profiles, machine = load_profiles()
    except (OSError, ValueError, RuntimeError):
        profiles, machine = {}, ""
    total_memory_gib = gpu_memory_gib()
    entries = [model_entry(path, profiles, machine) for path in files]
    for entry in entries:
        entry["fits"] = model_fits(entry, total_memory_gib)
    return entries + strata.list_models()   # Strata folders (split GGUF, RAM/SSD offload) after the llama.cpp files


def gpu_memory_gib() -> float | None:
    """Read the largest GPU's total memory once; unavailable measurements are unknown."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=False, timeout=PROBE_TIMEOUT_S)
        if result.returncode != 0:
            return None
        return max(float(line) for line in result.stdout.splitlines()) / MIB_PER_GIB
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def model_fits(entry: dict[str, Any], total_memory_gib: float | None) -> bool | None:
    """Estimate fit in GiB, honoring tuned expert offload when memory is known."""
    if total_memory_gib is None:
        return None
    # Tuned MoE profiles keep experts in CPU memory, so weight size alone overestimates VRAM.
    if entry.get("tuned") and entry.get("ncmoe") is not None:
        return True
    return entry["size_gb"] * MODEL_MEMORY_FACTOR <= total_memory_gib


def llama_installed() -> bool:
    """True when llama/LLAMA.CPP holds the llama-server binary (it is not in git: llama/get_llama.py downloads it)."""
    return (LLAMA / "LLAMA.CPP" / ("llama-server.exe" if os.name == "nt" else "llama-server")).exists()


def python_exe() -> str:
    """The interpreter of this repository's virtual environment (the one running this module)."""
    return sys.executable


def command_for(action: str, model: str = "") -> str:
    """PowerShell line for a long action, to be run in a visible terminal. Raises KeyError for an unknown action.

    `tune` stops the server, tunes the offload and threads, then finds the largest fast context (one job). Models whose
    name carries no active-parameter suffix (-A3B, -A4B) are treated as dense: they have no experts to offload."""
    py = f"& '{ps_quote(python_exe())}'"
    dense = "" if MOE_NAME.search(model) else " --dense"
    stop = f"{py} -m foremankit.panel stop-server"
    tune = f"{py} '{ps_quote(LLAMA / 'tune_llama.py')}' --model '{ps_quote(model)}'{dense}"
    sweep = f"{py} '{ps_quote(LLAMA / 'sweep_ctx.py')}' '{ps_quote(model)}'"
    commands = {
        "tune": f"{stop}; {tune}; {sweep}",
        "download-llama": f"{py} '{ps_quote(LLAMA / 'get_llama.py')}'",
    }
    return commands[action]


def call_target(call: dict[str, Any]) -> str:
    """Who did the work: provider (and node for a local machine) plus model, as far as the log knows."""
    place = f"{call.get('provider', '?')}@{call['node']}" if call.get("node") else call.get("provider", "?")
    return f"{place} / {call['model']}" if call.get("model") else place


def delegations(now: float | None = None) -> dict[str, Any]:
    """Delegated tasks from the router's call log: the latest ones, today's and the last days' cost, split by target.

    Costs are what the providers charged according to the log (`cost_usd`; free and local calls are 0). Days are local."""
    now = time.time() if now is None else now
    today = datetime.date.fromtimestamp(now)
    calls = [call for call in call_log().read() if call.get("event") == "call" and not call.get("dry_run")]
    per_day: dict[str, float] = collections.defaultdict(float)
    for call in calls:
        per_day[datetime.date.fromtimestamp(call["ts"]).isoformat()] += call.get("cost_usd") or 0.0
    days = [(today - datetime.timedelta(days=back)).isoformat() for back in range(HISTORY_DAYS - 1, -1, -1)]
    week_start = today - datetime.timedelta(days=HISTORY_DAYS - 1)
    by_target = today_by_target(calls, today)
    return {"today": {"calls": sum(row["calls"] for row in by_target.values()), "cost": per_day.get(today.isoformat(), 0.0),
                      "by_target": by_target},
            "claude_equivalent": claude_equivalent(calls, today, week_start),
            "days": [{"day": day, "cost": round(per_day.get(day, 0.0), 6)} for day in days],
            "week_cost": round(sum(per_day.get(day, 0.0) for day in days), 6),
            "recent": [recent_entry(call) for call in reversed(calls[-RECENT_CALLS:])]}


def today_by_target(calls: list[dict[str, Any]], today: datetime.date) -> dict[str, dict[str, float]]:
    """Calls and cost logged on `today`, per target (provider, node and model)."""
    totals: dict[str, dict[str, float]] = collections.defaultdict(lambda: {"calls": 0, "cost": 0.0})
    for call in calls:
        if datetime.date.fromtimestamp(call["ts"]) == today:
            row = totals[call_target(call)]
            row["calls"] += 1
            row["cost"] += call.get("cost_usd") or 0.0
    return dict(totals)


def claude_equivalent(calls: list[dict[str, Any]], today: datetime.date, week_start: datetime.date) -> dict[str, dict[str, float]]:
    """What the same tokens would have cost at each Claude model's list price, today and since `week_start`."""
    today_cost = {name: 0.0 for name in CLAUDE_PRICES}
    week_cost = {name: 0.0 for name in CLAUDE_PRICES}
    for call in calls:
        day = datetime.date.fromtimestamp(call["ts"])
        tokens_in = call.get("tokens_in") or 0
        tokens_out = call.get("tokens_out") or 0
        for name, (price_in, price_out) in CLAUDE_PRICES.items():
            worth = (tokens_in * price_in + tokens_out * price_out) / 1_000_000
            week_cost[name] += worth if day >= week_start else 0.0
            today_cost[name] += worth if day == today else 0.0
    return {"today": {name: round(total, 6) for name, total in today_cost.items()},
            "week": {name: round(total, 6) for name, total in week_cost.items()}}


def recent_entry(call: dict[str, Any]) -> dict[str, Any]:
    """One row of the recent-calls list: when, what, where, whether it worked, its tokens, cost and time."""
    return {"ts": call["ts"], "kind": call.get("kind"), "target": call_target(call), "ok": bool(call.get("success")),
            "tokens": (call.get("tokens_in") or 0) + (call.get("tokens_out") or 0), "cost": call.get("cost_usd") or 0.0,
            "seconds": call.get("latency_s"), "escalated": bool(call.get("escalate"))}


def call_log() -> Any:
    """The router's call log (a function so tests can point it at a temporary state dir)."""
    from foremankit.state import CallLog
    return CallLog()


def listening_programs() -> list[str]:
    """The python.exe files a firewall rule must name: the venv launcher and the base interpreter it starts (the process
    that opens the socket is the base one, and Windows rules match the file)."""
    base = getattr(sys, "_base_executable", "") or str(Path(sys.base_prefix) / "python.exe")
    return list(dict.fromkeys([sys.executable, base]))


def pair_firewall_open() -> bool | None:
    """True when allow rules for pairing exist on both the Private and the Public profile; None off Windows (no rule needed)."""
    if os.name != "nt":
        return None
    query = ("(Get-NetFirewallRule -DisplayName 'ForemanKit pairing*' -ErrorAction SilentlyContinue | "
             "Where-Object { $_.Enabled -eq 'True' -and $_.Action -eq 'Allow' } | ForEach-Object { $_.Profile }) -join ','")
    profiles = subprocess.run(["powershell", "-NoProfile", "-Command", query], capture_output=True, text=True, check=False).stdout
    return "Private" in profiles and "Public" in profiles


def ps_quote(text: object) -> str:
    """Escape text for a single-quoted PowerShell string: a lone apostrophe (a file name like Bob's.gguf, a user
    profile like O'Brien) would end the string early and break or hijack the command."""
    return str(text).replace("'", "''")


def open_pair_firewall() -> str:
    """Create the firewall rules for pairing on Private and Public networks. Windows asks for administrator consent (UAC)
    once; the script runs elevated and the result is checked afterwards."""
    if os.name != "nt":
        return "no firewall rule needed on this system"
    script = LLAMA / "pair-firewall.ps1"
    programs = ";".join(listening_programs())
    inner = f'-NoProfile -ExecutionPolicy Bypass -File "{script}" -Python "{programs}"'
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    f"Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '{ps_quote(inner)}'"], check=False)
    return ("firewall open for pairing on Private and Public networks (local subnet only)" if pair_firewall_open()
            else "the firewall was not changed (administrator consent refused or the script failed)")


def my_identity() -> dict[str, Any]:
    """This computer as the lab sees it: a worker-safe name and the llama-server port."""
    name = re.sub(r"[^a-z0-9_-]", "-", platform.node().lower()).strip("-")[:32] or "pc"
    return {"name": name, "llama_port": 8080}


def read_lab_key() -> str | None:
    """The lab key of this computer (environment, else the repo .env), or None when it has none yet."""
    key = os.getenv("FOREMANKIT_PEER_KEY")
    env_file = Path(ROOT / ".env")
    if not key and env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("FOREMANKIT_PEER_KEY="):
                key = line.split("=", 1)[1].strip()
    return key or None


def write_pairing_state(state: pairing.HostState) -> None:
    """Publish the host's state for the panel (a missing file is simply 'no pairing running')."""
    publish_json(state_dir() / PAIRING_STATE_FILE, state.as_dict())


def pairing_state() -> dict[str, Any]:
    """What the pairing host is doing now: {"state": "none"} when nothing runs or the session is over long ago."""
    try:
        state = json.loads((state_dir() / PAIRING_STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"state": "none"}
    if state.get("state") == "waiting" and state.get("expires", 0) < time.time():
        state["state"] = "expired"
    return state


def serve_pairing(code: str) -> str:
    """Run the pairing host in this process (the panel starts it detached); registers the joiner as a worker when paired."""
    key = read_lab_key()
    if key is None:
        raise ValueError("this computer has no lab key yet")
    host = pairing.PairingHost(code, key, my_identity(), write_pairing_state)
    final = host.run()
    if final.state == "paired" and final.peer:
        peer = final.peer
        add_worker(re.sub(r"[^a-z0-9_-]", "-", str(peer["name"]).lower())[:32], f"http://{peer['ip']}:{peer['llama_port']}",
                   "private", PAIRED_PRIORITY)
    return final.state


def other_hosts() -> list[dict[str, Any]]:
    """Lab computers answering a discovery broadcast, without this computer (its own loopback and adapter addresses)."""
    me = my_identity()["name"]
    return [host for host in pairing.find_hosts()
            if not host["ip"].startswith("127.") and re.sub(r"[^a-z0-9_-]", "-", host["name"].lower())[:32] != me]


def start_pairing_host() -> dict[str, Any]:
    """Create the lab key when this is the first computer of the lab, then start a two-minute pairing session in the
    background and return the code to show. The code travels to the child through the environment, not the command line."""
    with state_lock(state_dir() / PAIRING_STATE_FILE):
        active = pairing_state()
        if active.get("state") == "waiting":
            return {**active, "message": "pairing already open; use the existing code"}
        return _start_pairing_host()


def _start_pairing_host() -> dict[str, Any]:
    """Replace an expired or finished session while holding the startup lock."""
    _, created = ensure_key()
    code = pairing.new_code()
    write_pairing_state(pairing.HostState(code=code, expires=time.time() + pairing.SESSION_SECONDS))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    try:
        subprocess.Popen([sys.executable, "-m", "foremankit.panel", "pair-serve"], cwd=ROOT, creationflags=flags,
                         env={**os.environ, "FOREMANKIT_PAIR_CODE": code},
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except OSError as problem:
        write_pairing_state(pairing.HostState(code=code, state="failed", detail=str(problem)))
        raise ValueError(f"Could not start pairing; retry: {problem}") from problem
    note = " (a new lab key was created on this computer)" if created else ""
    return {"message": f"pairing open for {pairing.SESSION_SECONDS // 60} minutes{note}: enter the code on the other computer",
            "code": code, "expires": time.time() + pairing.SESSION_SECONDS}


def join_lab(ip: str, port: int, code: str, replace: bool = False) -> str:
    """Fetch the lab key from the computer at ip:port with the code, store it and register that computer as a worker.

    Errors come back as readable PairingError / ValueError messages for the panel."""
    me = my_identity()
    payload = pairing.join(ip, int(port), code, me)
    outcome = pairing.store_key(ROOT / ".env", payload["peer_key"], replace)
    name = re.sub(r"[^a-z0-9_-]", "-", str(payload["name"]).lower())[:32]
    add_worker(name, f"http://{ip}:{payload.get('llama_port', 8080)}", "private", PAIRED_PRIORITY)
    return (f"paired with {name}: lab key {outcome}, {name} added as a worker. Start your llama-server with -Share "
            f"(panel: 'Share with the lab') so {name} can use it too")


def delegation_switches() -> dict[str, bool]:
    """Which source categories delegation may use: paid clouds, free clouds, local models (on unless switched off) and agy (Antigravity, off unless switched on)."""
    state = StateStore().load()
    return {category: not delegation_module.is_switched_off(state, category) for category in delegation_module.CATEGORIES}


def supervisor_choice() -> str:
    """Who supervises bulk_code: "haiku" (the Claude Haiku agent), "agy" (`foremankit supervise`, Antigravity CLI) or "auto"."""
    return delegation_module.supervisor_mode(StateStore().load())


def set_supervisor_choice(value: str) -> str:
    """Choose the supervisor ("haiku", "agy" or "auto"); the nudge hook tells Claude which one to call."""
    try:
        chosen = delegation_module.set_supervisor(StateStore(), value)
    except ValueError as problem:
        return f"not done: {problem}"
    return f"supervisor: {chosen}"


def set_delegation(target: str, enabled: bool) -> str:
    """Switch one category (paid, free, local, agy) or `all` (on leaves agy alone) of delegation on or off; the router reads it on every call."""
    changed = delegation_module.set_switch(StateStore(), target, "on" if enabled else "off")
    return f"delegation {'on' if enabled else 'off'}: {', '.join(changed)}" + (
        "" if enabled or target != "all" else " (everything runs on Claude now)")


NIGHT_HOURS = 8
NIGHT_MAX_CONTINUES = 20
NIGHT_DONE_FILE = "DONE"        # a file of this name in the state folder ends the night run (the agent writes it when done)
NIGHT_TEXT = {
    "en": {"title": "Night run", "hours": "hours", "max": "max continues", "on": "Night run: ON, {count}/{max}, until {until}",
           "off": "Night run: OFF", "started": "night run on until {until}, up to {max} continues", "stopped": "night run off"},
    "pl": {"title": "Nocny przebieg", "hours": "godzin", "max": "maks. kontynuacji", "on": "Nocny przebieg: WŁ., {count}/{max}, do {until}",
           "off": "Nocny przebieg: WYŁ.", "started": "nocny przebieg włączony do {until}, najwyżej {max} kontynuacji", "stopped": "nocny przebieg wyłączony"},
}


def night_lang() -> str:
    """Language of the night-run texts: FOREMANKIT_LANG when it is en or pl, English otherwise."""
    lang = os.getenv("FOREMANKIT_LANG", "en").strip().lower()
    return lang if lang in NIGHT_TEXT else "en"


def _until_text(until: float) -> str:
    """The deadline as local HH:MM."""
    return time.strftime("%H:%M", time.localtime(until))


def night_status() -> dict[str, Any]:
    """The night-run switch: enabled, continues used of the limit, deadline, whether this computer drives, and the label."""
    state = read_night() or {}
    texts = NIGHT_TEXT[night_lang()]
    enabled = bool(state.get("enabled"))
    count, limit = int(state.get("count", 0)), int(state.get("max_continues", NIGHT_MAX_CONTINUES))
    until = float(state.get("until", 0.0))
    line = texts["on"].format(count=count, max=limit, until=_until_text(until)) if enabled else texts["off"]
    return {"enabled": enabled, "count": count, "max_continues": limit, "until": until,
            "driver_local": local_drives(), "line": line, "texts": texts}


def set_night(enabled: bool, hours: float = NIGHT_HOURS, max_continues: int = NIGHT_MAX_CONTINUES) -> str:
    """Switch the night run on for `hours` from now with at most `max_continues` continues, or off.

    A DONE file left by an earlier run is removed first, so it cannot stop the new run at once."""
    texts = NIGHT_TEXT[night_lang()]
    if not enabled:
        stop_night()
        return texts["stopped"]
    if hours <= 0 or max_continues < 1:
        raise ValueError("hours and max must be positive")
    done = state_dir() / NIGHT_DONE_FILE
    done.unlink(missing_ok=True)
    until = time.time() + hours * 3600
    start_night(until=until, max_continues=max_continues, done_file=str(done))
    return texts["started"].format(until=_until_text(until), max=max_continues)


def night_command(args: argparse.Namespace) -> str:
    """`night-run on|off|status` from the command line; status answers with the label line."""
    if args.action == "status":
        return night_status()["line"]
    if args.action not in ("on", "off"):
        raise ValueError("night-run needs on, off or status")
    return set_night(args.action == "on", args.hours, args.max_continues)


def set_role(role: str) -> str:
    """What the local server is for. The gateway reads the role file (orchestrator answers Claude Code, worker refuses);
    the router's own toggle `llm:self` decides whether delegated tasks may use this machine (off for the orchestrator)."""
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    (state_dir() / LOCAL_ROLE_FILE).write_text(role, encoding="utf-8")
    StateStore().update(lambda state: state.setdefault("toggles", {}).__setitem__("llm:self", ROLES[role]))
    return f"local server role: {role}"


def worker_url(name: str, entry: dict[str, Any]) -> str:
    """The URL of a node entry of nodes.yaml (first LAN address and the node's port)."""
    addresses = _addresses(name, entry, "lan")
    return _url(addresses[0], int(entry.get("port", 8080))) if addresses else ""


def worker_status(url: str, key: str | None = None) -> dict[str, Any]:
    """Is the server at `url` answering, and with which model (llama.cpp /props, else the OpenAI /v1/models list)."""
    props = probe(url.rstrip("/") + "/props", key)
    if props is not None:
        return {"up": True, "model": props.get("model_alias") or props.get("model_path", "?")}
    models = probe(url.rstrip("/") + "/v1/models", key)
    listed = (models or {}).get("data") or [{}]
    return {"up": models is not None, "model": listed[0].get("id")}


def worker_key(entry: dict[str, Any]) -> str:
    """Resolve external credentials explicitly so an absent key never exposes the lab key."""
    if entry.get("key_env"):
        return os.getenv(entry["key_env"], "")
    return read_lab_key() or ""


def worker_enabled(name: str) -> bool:
    """False while the router toggle `llm:<name>` is off (the worker stays configured but gets no tasks)."""
    return normalize_toggle(StateStore().load().get("toggles", {}).get(f"llm:{name}")) != "off"


def list_workers() -> list[dict[str, Any]]:
    """Every node except this machine: the lab's machines from nodes.yaml (read-only here) and the extra workers added in
    the panel (`editable`), each with its live status, whether the router may use it and whether it is the orchestrator."""
    nodes = load_nodes()
    me = self_name(nodes)
    extra = load_workers()
    chosen = (orchestrator_target() or {}).get("name")
    rows = []
    for name, entry in (nodes.get("nodes") or {}).items():
        if name != me:
            url = worker_url(name, entry or {})
            rows.append({"name": name, "url": url, "accept": (entry or {}).get("accept", "private"),
                         "priority": (entry or {}).get("priority"), "editable": name in extra,
                         "enabled": worker_enabled(name), "orchestrator": name == chosen,
                         **worker_status(url, worker_key(entry or {}))})
    return rows


def find_worker_url(name: str) -> str:
    """Address of a worker of the pool (nodes.yaml or added in the panel) without probing it."""
    entry = (load_nodes().get("nodes") or {}).get(name)
    if entry is None:
        raise ValueError(f"{name} is not a known worker")
    return worker_url(name, entry)


def timed_get(url: str, key: str | None) -> tuple[float, int]:
    """(seconds, HTTP status) of a GET with the lab key; an HTTP error answer is a result, a network failure is raised."""
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"} if key else {})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=5) as answer:
            status = answer.status
    except urllib.error.HTTPError as problem:
        status = problem.code
    return time.monotonic() - started, status


def test_worker(name: str) -> str:
    """Check a worker end to end: it answers, the lab key is accepted and a short generation works; one line of result."""
    url = find_worker_url(name).rstrip("/")
    key = os.getenv("FOREMANKIT_PEER_KEY") or None
    try:
        seconds, status = timed_get(url + "/health", key)
    except OSError as problem:
        return f"{name}: no connection to {url} ({problem}). Is its llama-server running with -Share, and the firewall open?"
    if status != 200:
        return f"{name}: reachable in {seconds * 1000:.0f} ms but answered HTTP {status}"
    return check_generation(name, url, key, seconds)


def check_generation(name: str, url: str, key: str | None, seconds: float) -> str:
    """Ask a worker that answered /health for a 16-token reply; one line saying whether generation worked and how long it took."""
    body = json.dumps({"messages": [{"role": "user", "content": "Say OK"}], "max_tokens": 16}).encode()
    request = urllib.request.Request(url + "/v1/chat/completions", body, {
        "Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            used = json.load(answer).get("usage", {}).get("completion_tokens", 0)
    except urllib.error.HTTPError as problem:
        hint = " (the lab key FOREMANKIT_PEER_KEY differs from the server's)" if problem.code in (401, 403) else ""
        return f"{name}: reachable in {seconds * 1000:.0f} ms, but generation failed with HTTP {problem.code}{hint}"
    except OSError as problem:
        return f"{name}: reachable, but generation failed ({problem})"
    return f"{name}: OK. Reachable in {seconds * 1000:.0f} ms, generated {used} tokens in {time.monotonic() - started:.1f} s"


def kaggle_status() -> dict[str, Any]:
    """The Kaggle notebook address and whether its key is set, as the repo .env holds them (never the key itself)."""
    values = read_env_file(ROOT / ".env")
    url = values.get(KAGGLE_URL_VAR) or os.getenv(KAGGLE_URL_VAR) or ""
    return {"url": url, "key_set": bool(values.get(KAGGLE_KEY_VAR) or os.getenv(KAGGLE_KEY_VAR))}


def set_kaggle(url: str, key: str) -> str:
    """Save the address and key the Kaggle notebook printed (new every session) into the repo .env; an empty key keeps
    the old one. The running router and MCP server pick them up on their next call (config.refresh_live_env)."""
    address = _checked_kaggle_url(url)
    values = {KAGGLE_URL_VAR: address}
    if key.strip():
        if any(char.isspace() for char in key.strip()):
            raise ValueError("the Kaggle key cannot contain spaces")
        values[KAGGLE_KEY_VAR] = key.strip()
    write_env_values(ROOT / ".env", values)
    return f"Kaggle address saved: {address}" + ("" if key.strip() else " (key unchanged)")


def _checked_kaggle_url(url: str) -> str:
    """The notebook root address (trailing / and /v1 removed); ValueError unless it is a plain https URL."""
    address = url.strip().rstrip("/")
    address = address[:-3].rstrip("/") if address.endswith("/v1") else address
    parts = urllib.parse.urlsplit(address)
    if parts.scheme != "https" or not parts.hostname or any(char.isspace() for char in address):
        raise ValueError("the Kaggle address must look like https://<name>.trycloudflare.com")
    return address


def test_kaggle() -> str:
    """Ask the Kaggle notebook for its model list with the saved key; one line saying whether address and key work."""
    state = kaggle_status()
    if not state["url"]:
        return "Kaggle: no address saved yet"
    key = read_env_file(ROOT / ".env").get(KAGGLE_KEY_VAR) or os.getenv(KAGGLE_KEY_VAR)
    try:
        seconds, status = timed_get(state["url"] + "/v1/models", key)
    except OSError as problem:
        return f"Kaggle: no connection to {state['url']} ({problem}). Is the notebook still running?"
    if status in (401, 403):
        return f"Kaggle: reachable, but the key was refused (HTTP {status}); paste the key from this session's banner"
    if status != 200:
        return f"Kaggle: reachable in {seconds * 1000:.0f} ms but answered HTTP {status}"
    return f"Kaggle: OK, address and key work ({seconds * 1000:.0f} ms)"


def set_worker_enabled(name: str, enabled: bool) -> str:
    """Let the router use a worker (auto) or not (off) without deleting it."""
    if name not in {row["name"] for row in list_workers()}:
        raise ValueError(f"{name} is not a known worker")
    StateStore().update(lambda state: state.setdefault("toggles", {}).__setitem__(f"llm:{name}", "auto" if enabled else "off"))
    return f"worker {name} {'enabled' if enabled else 'disabled'}"


def orchestrator_status() -> dict[str, Any]:
    """Where Claude Code's local model runs: {"name": "this PC" or a worker name, "url", "up", "model"}."""
    target = orchestrator_target()
    if target is None:
        return {"name": "this PC", "url": SERVER_URL}
    return {"name": target.get("name", "?"), "url": target["url"], **worker_status(target["url"])}


def orchestrator_mode_status() -> dict[str, Any]:
    """Who orchestrates Claude Code: {"mode", "modes"}; modes = claude, local and every upstream of orchestrator.yaml."""
    upstreams = _read_yaml(config_dir() / "orchestrator.yaml").get("upstreams") or {}
    return {"mode": upstream.active_mode(), "modes": [*upstream.BUILTIN_MODES, *upstreams]}


def preset_state(port: int | None = None) -> dict[str, Any]:
    """The independent settings a preset changes, as the pure functions of foremankit/presets.py expect them."""
    if port is None:
        port = int(_read_yaml(config_dir() / "orchestrator.yaml").get("port", 8081))
    return {"direct": direct_mode(), "mode": upstream.active_mode(), "role": local_role(),
            "server_up": bool(server_status().get("up")), "router_up": port_open(port)}


OFFERED_FILE = "models_offered.json"   # state dir: ids each provider listed at the last refresh {"at", "offered"}
OFFERED_TTL_S = 24 * 3600


def refresh_offered_models() -> dict[str, list[str]]:
    """Ask every cloud provider with a key what models it lists now (GET /models) and cache the answer. A provider that
    does not answer (blocked network, no key) is left out, so its models are never reported as gone."""
    from foremankit.providers import Provider, list_models
    offered: dict[str, list[str]] = {}
    sections = _read_yaml(config_dir() / "providers.yaml").get("providers") or {}
    with httpx.Client() as client:
        for name, section in sections.items():
            provider = Provider(name, section or {})
            if provider.is_llm or not provider.api_key() or section.get("enabled", True) is False:
                continue
            try:
                ids = list_models(client, section["base_url"], provider.api_key(), timeout=4)
                offered[name] = [model_id.removeprefix("models/") for model_id in ids]   # Gemini lists 'models/<id>'
            except (httpx.HTTPError, ValueError, KeyError):
                continue
    (state_dir() / OFFERED_FILE).write_text(json.dumps({"at": time.time(), "offered": offered}), encoding="utf-8")
    return offered


def cached_offered_models() -> dict[str, list[str]]:
    """The ids of the last refresh; {} when there is none (status never touches the network)."""
    try:
        return json.loads((state_dir() / OFFERED_FILE).read_text(encoding="utf-8")).get("offered") or {}
    except (OSError, ValueError):
        return {}


def model_issues() -> list[dict[str, str]]:
    """Panel problems for configured model ids that a provider no longer lists, with a one-click fix when a successor exists."""
    providers = _read_yaml(config_dir() / "providers.yaml").get("providers") or {}
    found = []
    for row in model_watch.stale_models(providers, cached_offered_models()):
        target = f"{row['provider']}:{row['alias']}"
        text = f"{row['provider']}: model {row['id']} is no longer offered"
        if row["candidates"]:
            found.append({"id": f"model:{target}", "text": f"{text}; closest successor: {row['candidates'][0]} (the price stays as configured)",
                          "fix": f"fix-model {target} {row['candidates'][0]}"})
        else:
            found.append({"id": f"model:{target}", "text": f"{text}; no successor found, edit providers.yaml", "fix": ""})
    return found


def fix_model(target: str, new_id: str) -> str:
    """Point `provider:alias` of providers.yaml at `new_id`; comments and prices stay. The price is NOT updated."""
    provider, _, alias = target.partition(":")
    path = config_dir() / "providers.yaml"
    try:
        path.write_text(model_watch.rewrite_model_id(path.read_text(encoding="utf-8"), provider, alias, new_id), encoding="utf-8")
    except KeyError as missing:
        raise ValueError(f"{missing} is not in providers.yaml") from missing
    return f"{target} now uses {new_id}. Check its price in providers.yaml: the old price is still counted."


BUDGET_KEYS = {(budget.DELEGATION, "daily"): "daily_usd", (budget.DELEGATION, "monthly"): "monthly_usd",
               (budget.ORCHESTRATOR, "daily"): "orchestrator_daily_usd",
               (budget.ORCHESTRATOR, "monthly"): "orchestrator_monthly_usd"}


def budget_status(now: float | None = None) -> dict[str, Any]:
    """What the panel shows per spend category: spent today and this month plus the caps (None = no cap)."""
    now = time.time() if now is None else now
    state = StateStore().load()
    caps = _read_yaml(config_dir() / "routing.yaml").get("budget") or {}
    rows: dict[str, Any] = {}
    for category in (budget.DELEGATION, budget.ORCHESTRATOR):
        day, month = budget.spent(state, now, category)
        daily_cap, monthly_cap = budget.caps(caps, category)
        rows[category] = {"day_usd": round(day, 4), "month_usd": round(month, 4),
                          "daily_cap": daily_cap, "monthly_cap": monthly_cap}
    return rows


def set_budget(category: str, period: str, value: str) -> str:
    """Write one cap into routing.yaml `budget:` (an empty value = no cap, stored as null). Comments stay."""
    key = BUDGET_KEYS.get((category, period))
    if key is None:
        raise ValueError("category must be delegation or orchestrator, period daily or monthly")
    text_value = _checked_amount(value)
    path = config_dir() / "routing.yaml"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    pattern = re.compile(rf"^(\s+){re.escape(key)}:\s*[^#\r\n]*?(\s*#.*)?$")
    for index, line in enumerate(lines):
        match = pattern.match(line.rstrip("\r\n"))
        if match:
            lines[index] = f"{match.group(1)}{key}: {text_value}{match.group(2) or ''}{_ending_of(line)}"
            break
    else:
        _insert_cap(lines, key, text_value)
    path.write_text("".join(lines), encoding="utf-8")
    return f"{category} {period} limit: {text_value or 'none'}"


def _checked_amount(value: str) -> str:
    """The number as text for the yaml ('none'/'null'/empty -> ''), refusing anything that is not a non-negative number."""
    text = (value or "").strip()
    if text.lower() in ("", "none", "null"):
        return ""
    try:
        amount = float(text)
    except ValueError as error:
        raise ValueError(f"{value!r} is not a number") from error
    if amount < 0:
        raise ValueError("a limit cannot be negative")
    return f"{amount:g}"


def _ending_of(line: str) -> str:
    """The line's own line ending ('' on the last line without one)."""
    body = line.rstrip("\r\n")
    return line[len(body):]


def _insert_cap(lines: list[str], key: str, text_value: str) -> None:
    """Add the key right after the `budget:` line when routing.yaml does not have it yet."""
    for index, line in enumerate(lines):
        if re.match(r"^budget:\s*$", line.rstrip("\r\n")):
            lines.insert(index + 1, f"  {key}: {text_value}{_ending_of(line)}")
            return
    raise ValueError("routing.yaml has no `budget:` block")


def orchestrator_budget_issues() -> list[dict[str, str]]:
    """A panel problem while an external orchestrator is active and its own budget is used up: the gateway refuses its
    requests, and the fix is to go back to Claude (the delegation budget is a separate counter)."""
    if upstream.active_mode() in upstream.BUILTIN_MODES:
        return []
    caps = _read_yaml(config_dir() / "routing.yaml").get("budget") or {}
    reason = budget.check(StateStore().load(), caps, time.time(), 0.0, budget.ORCHESTRATOR)
    if not reason:
        return []
    return [{"id": "orchestrator_budget", "text": f"The orchestrator's {reason}: its requests are refused. Raise orchestrator_daily_usd "
             "in routing.yaml or go back to Claude.", "fix": "apply-preset claude"}]


# A call moves about 31 input tokens per output token: the orchestrator's own proxy traffic (the bulk of what the
# upstreams serve) sends the whole context each turn (measured 2026-10-24: 31.6:1 over 1214 calls in calls.jsonl).
# Sorting by `ratio * input_miss + output` gives the same order as the blended price, since 1/(ratio+1) cancels.
PRICE_SORT_INPUT_RATIO = 31.0


def _model_price_sort_key(model: dict[str, Any]) -> tuple[float, float]:
    """A model's blended price per 1M tokens as a sort key: `ratio * input_miss + output`, cheapest first."""
    price = model.get("price") or {}
    input_miss = price.get("input_miss", float("inf"))
    output = price.get("output", float("inf"))
    return PRICE_SORT_INPUT_RATIO * input_miss + output, output


def prices_status(now: float | None = None) -> dict[str, Any]:
    """What the 'Prices now' menu shows: per provider of the orchestrator upstreams, each model's price now (peak or
    off-peak), the peak price, when the phase changes and the next announced price change; plus the tier the main
    loop runs on. Read from providers.yaml, the single source of prices."""
    now = time.time() if now is None else now
    providers = _read_yaml(config_dir() / "providers.yaml").get("providers") or {}
    upstreams = _read_yaml(config_dir() / "orchestrator.yaml").get("upstreams") or {}
    rows = []
    for name in upstreams:
        section = providers.get(upstream_provider(name, upstreams)) or {}
        models = {alias: {"id": entry.get("id"), **pricing.price_status(entry, section, now)}
                  for alias, entry in (section.get("models") or {}).items() if entry.get("price")}
        models = dict(sorted(models.items(), key=lambda item: _model_price_sort_key(item[1])))
        phases = {model["phase"] for model in models.values() if model["phase"]}
        rows.append({"provider": name, "phase": next(iter(phases), None), "next_change": next(
            (model["next_change"] for model in models.values() if model["next_change"]), None), "models": models})
    return {"providers": rows, "tier": read_tier(now),
            "escalation": [{"provider": name, "control": escalation_control(name), "modes": escalation_modes(name)}
                           for name in escalation_providers()]}


def escalation_providers() -> list[str]:
    """The orchestrator upstreams with a tier choice (an `escalation` block): deepseek, gemini."""
    upstreams = _read_yaml(config_dir() / "orchestrator.yaml").get("upstreams") or {}
    return [name for name, section in upstreams.items() if (section or {}).get("escalation")]


def escalation_aliases(provider: str) -> list[str]:
    """The model aliases of `provider` in providers.yaml (its selectable tiers)."""
    providers = _read_yaml(config_dir() / "providers.yaml").get("providers") or {}
    upstreams = _read_yaml(config_dir() / "orchestrator.yaml").get("upstreams") or {}
    section = providers.get(upstream_provider(provider, upstreams)) or {}
    return list((section.get("models") or {}).keys())


def escalation_modes(provider: str) -> list[dict[str, str]]:
    """The tier options of the panel's per-provider switch: auto plus the provider's model aliases."""
    options = [{"name": escalation.AUTO, "label": "auto (flash -> pro on errors)"}]
    options.extend({"name": alias, "label": alias} for alias in escalation_aliases(provider))
    return options


def escalation_control(provider: str) -> str:
    """The per-provider tier switch as saved (auto when the file is missing, broken or lacks the provider)."""
    try:
        saved = json.loads((state_dir() / escalation.MODE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return escalation.AUTO
    return escalation.mode_of(saved.get(provider)) if isinstance(saved, dict) else escalation.AUTO


def set_escalation_control(provider: str, mode: str) -> str:
    """Pin a provider's main-loop tier (its alias) or hand it back to the gateway (`auto`); the next request obeys it."""
    if mode not in escalation.MODES:
        raise ValueError(f"mode must be one of {', '.join(escalation.MODES)}")
    path = state_dir() / escalation.MODE_FILE
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        loaded = {}
    saved = loaded if isinstance(loaded, dict) else {}
    saved[provider] = mode
    state_dir().mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved, indent=1), encoding="utf-8")
    return f"{provider} tier: {mode}"


def upstream_provider(name: str, upstreams: dict[str, Any]) -> str:
    """The providers.yaml section of an orchestrator upstream (its `provider:` key, else the upstream's own name)."""
    return (upstreams.get(name) or {}).get("provider", name)


def read_tier(now: float) -> dict[str, Any] | None:
    """The tier the gateway last used for the main loop ({"mode", "tier", "alias"}); None when stale (an hour) or absent."""
    try:
        tier = json.loads((state_dir() / "orchestrator_tier.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return tier if now - tier.get("time", 0) < 3600 else None


def preset_status() -> dict[str, Any]:
    """What the panel's single 'who orchestrates Claude Code' choice shows: the preset in force, all presets and issues."""
    upstreams = _read_yaml(config_dir() / "orchestrator.yaml").get("upstreams") or {}
    state = preset_state()
    key_env = (upstreams.get(state["mode"]) or {}).get("key_env", "")
    problems = presets.issues({**state, "llama_installed": llama_installed(),
                               "key_missing": bool(key_env) and not os.getenv(key_env)})
    return {"current": presets.current_preset(state), "names": presets.preset_names(),
            "issues": problems + model_issues() + orchestrator_budget_issues(), "state": state}


class SensitivityRefused(ValueError):
    """The folder is more sensitive than the provider may see; `ceiling` is the level the user could declare instead."""

    def __init__(self, message: str, ceiling: str) -> None:
        super().__init__(message)
        self.ceiling = ceiling


def mark_folder(level: str, cwd: str = "") -> str:
    """Declare how sensitive the data in `cwd` is (writes .foremankit/sensitivity); only the user may decide this."""
    if level not in upstream.LEVELS:
        raise ValueError(f"level must be one of {', '.join(upstream.LEVELS)}")
    folder = Path(cwd or os.getcwd()) / upstream.SENSITIVITY_FILE
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text(level + "\n", encoding="utf-8")
    return f"folder marked as {level}"


def plan_preset(name: str, cwd: str = "") -> dict[str, Any]:
    """What choosing preset `name` would change; refused (ValueError) when the key is missing or `cwd` is too sensitive."""
    settings = {**GATEWAY_DEFAULTS, **_read_yaml(config_dir() / "orchestrator.yaml")}
    mode = presets.preset_mode(name)
    problem = upstream.check_switch(settings, mode, Path(cwd or os.getcwd()))
    if problem:
        ceiling = ((settings.get("upstreams") or {}).get(mode) or {}).get("ceiling")
        raise (SensitivityRefused(problem, ceiling) if ceiling and "sensitivity" in problem else ValueError(problem))
    return presets.preset_plan(name, preset_state())


MODEL_BACKUP_FILE = "claude_model_backup.json"   # state dir: the user's own `model` of ~/.claude/settings.json while ours is set


def claude_settings_path() -> Path:
    """Claude Code's user settings (FOREMANKIT_CLAUDE_SETTINGS overrides it in tests)."""
    return Path(os.environ.get("FOREMANKIT_CLAUDE_SETTINGS") or Path.home() / ".claude" / "settings.json")


def read_claude_settings() -> dict[str, Any]:
    """Validate Claude settings before any preset side effects."""
    path = claude_settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as problem:
        raise ValueError(f"Open or repair Claude settings at {path}: {problem}") from problem
    if not isinstance(data, dict):
        # JSON shape errors are values the panel can report through its ValueError boundary.
        raise ValueError(f"Repair Claude settings at {path}: expected a JSON object")  # noqa: TRY004
    return data


def sync_default_model(name: str) -> str:
    """Make new Claude Code conversations start on the model that fits the preset: the ForemanKit picker entry for
    local / DeepSeek / Gemini, the user's own choice again for claude. The user's value is kept in the state dir and
    restored; other keys of settings.json stay as they are. A conversation that is already open keeps its model."""
    path, backup = claude_settings_path(), state_dir() / MODEL_BACKUP_FILE
    data = read_claude_settings()
    ours = ((_read_yaml(config_dir() / "orchestrator.yaml").get("local_models")) or GATEWAY_DEFAULTS["local_models"])[0]
    if name != "claude" and data.get("model") != ours:
        backup.write_text(json.dumps({"model": data.get("model")}), encoding="utf-8")
        data["model"] = ours
    elif name == "claude" and backup.exists():
        original = json.loads(backup.read_text(encoding="utf-8")).get("model")
        data.pop("model", None) if original is None else data.__setitem__("model", original)
        backup.unlink()
    else:
        return ""
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return f"new chats start on {data.get('model', 'the default model')}"


def apply_preset(name: str, cwd: str = "") -> dict[str, Any]:
    """Carry out preset `name`: everything is validated first (no change on a refusal), `direct` is applied last because
    it makes VS Code reload. Returns {"message", "reload", "needs_server"}."""
    plan = plan_preset(name, cwd)
    try:
        read_claude_settings()
    except ValueError as problem:
        return {"error": str(problem), "message": str(problem), "reload": False, "needs_server": False}
    done = []
    for step in plan["steps"]:
        if step["action"] == "mode":
            done.append(set_orchestrator_mode(step["value"], cwd))
        elif step["action"] == "role":
            done.append(set_role(step["value"]))
        else:
            done.append(set_direct_mode(step["value"]))
    if plan["steps"]:
        done.append(sync_default_model(name))
    return {"message": "; ".join(part for part in done if part) or "already active", "reload": plan["reload"], "needs_server": plan["needs_server"]}


def set_orchestrator_mode(name: str, cwd: str = "") -> str:
    """Switch Claude Code's orchestrator to claude, local or an external upstream; refused when the key is missing or
    the folder `cwd` (the VS Code workspace) is more sensitive than the provider may see. The gateway re-reads the file."""
    settings = {**GATEWAY_DEFAULTS, **_read_yaml(config_dir() / "orchestrator.yaml")}
    problem = upstream.check_switch(settings, name, Path(cwd or os.getcwd()))
    if problem:
        raise ValueError(problem)
    upstream.set_mode(name)
    return f"orchestrator mode: {name}" + ("" if name in upstream.BUILTIN_MODES else " (router must be running; restart the Claude Code chat)")


def set_orchestrator(name: str) -> str:
    """Serve Claude Code from `name` (a worker of the pool, which must run its llama-server with -Share) or from this PC.

    The gateway reads the file on every request: no restart. A remote machine needs the same FOREMANKIT_PEER_KEY."""
    path = state_dir() / ORCHESTRATOR_FILE
    if name in ("", "this", "this PC"):
        path.unlink(missing_ok=True)
        return "orchestrator: this PC"
    row = next((worker for worker in list_workers() if worker["name"] == name), None)
    if row is None or not row["url"]:
        raise ValueError(f"{name} is not a known worker with an address")
    path.write_text(json.dumps({"name": name, "url": row["url"]}), encoding="utf-8")
    note = "" if row["up"] else " (it does not answer right now: start its llama-server with -Share)"
    return f"orchestrator: {name} at {row['url']}{note}"


@contextlib.contextmanager
def state_lock(path: Path) -> Iterator[None]:
    """Serialize state mutations across processes with crash recovery in the state directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(path.suffix + ".lock")
    deadline = time.monotonic() + STATE_LOCK_WAIT_S
    while not _try_create(lock):
        if _is_stale(lock):
            _remove(lock)
        elif time.monotonic() >= deadline:
            raise LockTimeout(f"State lock {lock} is busy; retry the panel action")
        else:
            time.sleep(STATE_LOCK_POLL_S)
    try:
        yield
    finally:
        _remove(lock)


def publish_json(path: Path, data: dict[str, Any]) -> None:
    """Replace a complete JSON document; unique siblings prevent competing writer collisions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name, suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, indent=1)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def add_worker(name: str, url: str, accept: str = "internal", priority: int = 10) -> str:
    """Register a worker, preserving existing settings outside the submitted panel fields."""
    if not WORKER_NAME.match(name):
        raise ValueError("name: 1-32 characters, lower-case letters, digits, - and _")
    if not url.startswith(("http://", "https://")):
        raise ValueError("url must start with http:// or https:// (for example http://192.168.1.50:8080)")
    if accept not in LEVELS:
        raise ValueError(f"accept must be one of {', '.join(LEVELS)}")
    with state_lock(state_dir() / WORKERS_FILE):
        workers = load_workers()
        workers.setdefault(name, {}).update(
            url=url.rstrip("/"), accept=accept, priority=int(priority))
        publish_json(state_dir() / WORKERS_FILE, workers)
    return f"worker {name} saved (accepts data up to {accept})"


def remove_worker(name: str) -> str:
    """Remove an extra worker added in the panel; workers of nodes.yaml cannot be removed here."""
    with state_lock(state_dir() / WORKERS_FILE):
        workers = load_workers()
        if name not in workers:
            raise ValueError(f"{name} is not an extra worker (edit nodes.yaml for fixed workers)")
        del workers[name]
        publish_json(state_dir() / WORKERS_FILE, workers)
    return f"worker {name} removed"


def checked_manual_value(name: str, value: Any) -> Any:
    """One manual launch parameter, converted and range-checked; ValueError names the offending field."""
    if name in MANUAL_RANGES:
        kind, low, high = MANUAL_RANGES[name]
        try:
            number = kind(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a number") from None
        if not low <= number <= high:
            raise ValueError(f"{name} must be between {low} and {high}")
        return number
    if value not in MANUAL_CHOICES[name]:
        raise ValueError(f"{name} must be one of {', '.join(MANUAL_CHOICES[name])}")
    return value


def set_profile(model: str, fields: dict[str, Any]) -> str:
    """Store hand-picked launch parameters in the model's profile (created when the model was never tuned).

    Empty values are dropped from the profile, so the launcher's defaults apply again. The launcher reads the profile
    on every start: nothing else needs to change. `manual: true` marks the entry as set by hand."""
    profiles, machine = load_profiles()
    key = f"{machine} || {Path(model).stem.lower()}"
    profile = profiles.setdefault(key, {"model": model})
    for name, value in fields.items():
        if name not in MANUAL_RANGES and name not in MANUAL_CHOICES:
            raise ValueError(f"unknown parameter {name}")
        if value in (None, ""):
            profile.pop(name, None)
        else:
            profile[name] = checked_manual_value(name, value)
    profile["manual"] = True
    (LLAMA / "profiles.json").write_text(json.dumps(profiles, indent=2, ensure_ascii=False), encoding="utf-8")
    return f"{model}: profile saved (applies at the next server start)"


@functools.cache
def load_installer() -> Any:
    """install.py is a script, not a package: load it by path (once) to reuse its VS Code and scheduler logic."""
    spec = importlib.util.spec_from_file_location("foremankit_install", ROOT / "install.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def vscode_settings_path() -> Path:
    """The VS Code user settings.json (the installer knows where it lives on every platform)."""
    return load_installer().Installer.vscode_user_dir() / "settings.json"


def direct_mode() -> bool:
    """True when VS Code no longer points Claude Code at the router, i.e. it talks straight to Anthropic (the default)."""
    try:
        settings = json.loads(vscode_settings_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return True
    names = {entry.get("name") for entry in settings.get("claudeCode.environmentVariables", [])}
    return "ANTHROPIC_BASE_URL" not in names


def set_direct_mode(direct: bool) -> str:
    """Direct mode (default): nothing of the router stays in VS Code or the Task Scheduler and the router is stopped.
    Router mode: the settings entries and the autostart are put in place and the router is started.

    Claude Code reads these variables only when a window starts, so the caller must tell the user to reload the window."""
    install = load_installer()
    installer = install.Installer(dry=False)
    with contextlib.redirect_stdout(io.StringIO()):   # the installer narrates; stdout must stay pure JSON
        if direct:
            installer.disable_router_mode()
        else:
            installer.enable_router_mode(Path(sys.executable))
    run_quick("stop-router" if direct else "start-router")
    mode = ("direct mode: Claude Code will talk straight to Anthropic" if direct
            else "router mode: Claude Code goes through the router (local models available)")
    return mode + ". RELOAD THE VS CODE WINDOW to apply."


def get_thinking() -> dict[str, bool]:
    """Which effort levels make the local model think (config/orchestrator.yaml, defaults from the gateway)."""
    configured = _read_yaml(config_dir() / "orchestrator.yaml").get("thinking_by_effort") or {}
    merged = {**GATEWAY_DEFAULTS["thinking_by_effort"], **configured}
    return {level: bool(merged[level]) for level in EFFORT_LEVELS}


def set_thinking(levels: dict[str, bool]) -> str:
    """Rewrite the thinking_by_effort line of orchestrator.yaml; the gateway re-reads the file on every request."""
    path = config_dir() / "orchestrator.yaml"
    flow = ", ".join(f"{level}: {'true' if levels[level] else 'false'}" for level in EFFORT_LEVELS)
    text = THINKING_LINE.sub(lambda _: "thinking_by_effort: {" + flow + "}", path.read_text(encoding="utf-8"))
    path.write_text(text, encoding="utf-8")
    return "thinking on for: " + (", ".join(level for level in EFFORT_LEVELS if levels[level]) or "no level")


def parse_levels(text: str) -> dict[str, bool]:
    """'low=false,high=true' -> {'low': False, ...}; levels not named keep their current value."""
    levels = get_thinking()
    for pair in filter(None, text.split(",")):
        name, _, value = pair.partition("=")
        if name in levels:
            levels[name] = value.strip().lower() == "true"
    return levels


def read_startup_log(path: Path) -> str:
    """Read redirected output while tolerating a file not created by the child yet."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""


def startup_failure_message(error_text: str, output_text: str) -> str:
    """Explain a startup failure and attach the last meaningful stderr lines."""
    if "out of memory" in (error_text + output_text).lower():
        cause = ("Za mało pamięci GPU na ten model; "
                 "wybierz model oznaczony jako dostrojony albo mniejszy.")
    else:
        cause = "Nie udało się załadować modelu; wybierz inny model lub sprawdź log serwera."
    lines = [line.strip() for line in error_text.splitlines() if line.strip()]
    return "\n".join([cause, *lines[-SERVER_ERROR_LINES:]])


def wait_for_server_start(log: Path) -> None:
    """Catch early load failures, raising ValueError for the panel's JSON error path."""
    deadline = time.monotonic() + SERVER_START_GRACE_S
    was_running = False
    while True:
        error_text = read_startup_log(Path(f"{log}.err"))
        output_text = read_startup_log(log)
        is_running = server_process_running()
        has_failure = any(marker in (error_text + output_text).lower()
                          for marker in SERVER_FAILURE_MARKERS)
        if has_failure or (was_running and not is_running):
            raise ValueError(startup_failure_message(error_text, output_text))
        was_running = was_running or is_running
        if time.monotonic() >= deadline:
            if not is_running:
                raise ValueError(startup_failure_message(error_text, output_text))
            return
        time.sleep(SERVER_START_POLL_S)


def check_slots(slots: int) -> int:
    """The number of parallel slots, or ValueError (shown in the panel) when it is outside 1..SLOTS_MAX."""
    if not 1 <= slots <= SLOTS_MAX:
        raise ValueError(f"slots must be 1-{SLOTS_MAX}, got {slots}")
    return slots


def remember_slots(slots: int) -> None:
    """Record the launch slots so the router lets this machine take that many requests at once."""
    publish_json(state_dir() / LAUNCH_SLOTS_FILE, {"slots": slots, "at": time.time()})


def launcher_arguments(model: str, share: bool, slots: int) -> str:
    """The Start-Process -ArgumentList that runs start-llama.ps1 for one model, its slots and optional -Share."""
    script = LLAMA / "start-llama.ps1"
    share_flag = ",'-Share'" if share else ""
    return (f"'-NoProfile','-ExecutionPolicy','Bypass','-File','\"{ps_quote(script)}\"','-Model','{ps_quote(model)}',"
            f"'-NoMenu','-Replace','-MaxCtx','-Slots','{slots}'{share_flag}")   # -MaxCtx: dense models fill free VRAM


def start_server(model: str, share: bool = False, slots: int = SLOTS_DEFAULT) -> str:
    """Start llama-server detached from VS Code: a terminal child dies when the window reloads (the router switch does that).

    The output goes to llama-server.log in the temp folder; -Replace swaps a server that is already running.
    `slots` is passed as -Slots (llama-server -np); the context is shared between the slots."""
    if not model:
        raise ValueError("choose a model first")
    if strata.is_strata_model(model):
        return start_strata(model, share)
    check_slots(slots)
    if strata_serving():
        strata.stop()   # both serve on port 8080; -Replace only swaps a llama-server
    log = Path(tempfile.gettempdir()) / SERVER_LOG
    log.write_text("", encoding="utf-8")
    Path(f"{log}.err").write_text("", encoding="utf-8")
    arguments = launcher_arguments(model, share, slots)
    # redirect at process level: PowerShell 5.1's `*>` turns the server's stderr lines into errors and stops the script.
    # Detached descendants must not keep the VS Code host's stdio pipes open.
    result = subprocess.run(["powershell", "-NoProfile", "-Command",
                    (f"Start-Process -WindowStyle Hidden -FilePath powershell.exe -ArgumentList {arguments} "
                    f"-RedirectStandardOutput '{ps_quote(log)}' -RedirectStandardError '{ps_quote(log)}.err'")],
                    check=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL)
    if result is not None:
        wait_for_server_start(log)
    remember_slots(slots)
    shared = " shared with the lab (-Share)" if share else ""
    return f"starting {model} with {slots} slot(s){shared} (log: {log}); loading takes about a minute"


def stop_llama_server() -> None:
    """Stop every llama-server process of this machine."""
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    "Get-Process llama-server -ErrorAction SilentlyContinue | Stop-Process -Force"], check=False)


def start_strata(model: str, share: bool) -> str:
    """Serve a Strata model folder on port 8080: llama-server is stopped first (same port), the lab key guards -Share."""
    stop_llama_server()
    message = strata.start(model, share, read_lab_key() if share else None)
    remember_slots(1)   # Strata with the DFlash2 drafter answers one request at a time
    return message


def run_quick(action: str, model: str = "", share: bool = False, slots: int = SLOTS_DEFAULT) -> str:
    """Execute a quick action and return one line saying what happened."""
    if action == "start-server":
        return start_server(model, share, slots)
    if action in ("router-direct", "router-normal"):
        return set_direct_mode(action == "router-direct")
    if action == "stop-server":
        stop_llama_server()
        if strata_serving():
            return "llama-server stopped; " + strata.stop()
        return "llama-server stopped"
    flag = {"start-router": [], "stop-router": ["-Stop"]}[action]
    result = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                             str(LLAMA / "Start-Router.ps1"), *flag], capture_output=True, text=True, check=False)
    return (result.stdout.strip().splitlines() or ["done"])[-1]


def run_join(args: argparse.Namespace) -> str:
    """pair-join from the command line; a rejected code or key comes back as a message, not a crash."""
    try:
        return join_lab(args.ip, args.port, args.code, args.replace)
    except (pairing.PairingError, ValueError) as problem:
        return f"not done: {problem}"


def config_actions(args: argparse.Namespace) -> dict[str, Callable[[], str]]:
    """The settings changes of the command line, each a function that runs only when its action is chosen."""
    return {
        "role": lambda: set_role(args.action or ""),
        "delegation-set": lambda: set_delegation(args.name or "all", args.action == "true"),
        "supervisor-set": lambda: set_supervisor_choice(args.action or ""),
        "escalation-set": lambda: set_escalation_control(args.name, args.model),
        "worker-test": lambda: test_worker(args.name),
        "orchestrator": lambda: set_orchestrator(args.name),
        "fix-model": lambda: fix_model(args.name, args.model),
        "budget-set": lambda: set_budget(args.name, args.action or "", args.value),
        "orchestrator-mode": lambda: set_orchestrator_mode(args.name, args.cwd),
        "worker-enable": lambda: set_worker_enabled(args.name, args.action == "true"),
        "profile-set": lambda: set_profile(args.model, json.loads(args.fields)),
        "worker-add": lambda: add_worker(args.name, args.url, args.accept, args.priority),
        "worker-remove": lambda: remove_worker(args.name),
        "night-run": lambda: night_command(args),
        **agent_config_actions(args),
        "kaggle-set": lambda: set_kaggle(args.url, args.key),
        "kaggle-test": test_kaggle,
    }


def agent_config_actions(args: argparse.Namespace) -> dict[str, Callable[[], str]]:
    """The agent-run settings changes exposed by the panel command line."""
    return {
        "agent-run-set": lambda: panel_agent_runs.set_agent_run(args.name or "all", args.action == "true"),
        "agent-run-resume": lambda: panel_agent_runs.resume_runner(args.name),
        "usage-refresh": lambda: panel_agent_runs.refresh_usage(),
        "usage-mark": lambda: panel_agent_runs.mark_usage(),
    }


def run_config_action(args: argparse.Namespace) -> str:
    """A settings change from the command line; a rejected value comes back as a message, not a crash."""
    try:
        return config_actions(args)[args.what]()
    except ValueError as problem:
        return f"not done: {problem}"


def add_server_arguments(parser: argparse.ArgumentParser) -> None:
    """The start-server launch options: LAN sharing and the number of parallel slots."""
    parser.add_argument("--share", action="store_true", help="start-server: listen on the LAN with the lab key (-Share)")
    parser.add_argument("--slots", type=int, default=SLOTS_DEFAULT,
                        help="start-server: parallel slots (llama-server -np, 1-16); the context is shared between them")


def build_parser() -> argparse.ArgumentParser:
    """The command line of the panel: one action plus the options the actions read."""
    parser = argparse.ArgumentParser(prog="foremankit.panel")
    parser.add_argument("what", choices=["status", "models", "command", "start-router", "stop-router", "stop-server", "start-server", "router-direct", "router-normal", "thinking", "role", "workers", "worker-add", "worker-remove", "worker-enable", "worker-test", "orchestrator", "orchestrator-mode", "preset-plan", "apply-preset", "mark-folder", "fix-model", "refresh-models", "budget-set", "profile-set", "delegations", "night-run", "pair-host", "pair-serve", "pair-state", "pair-find", "pair-join", "pair-firewall", "pair-firewall-status", "delegation-set", "supervisor-set", "escalation-set", "kaggle-set", "kaggle-test", "agent-runs", "agent-run-set", "agent-run-resume", "usage-refresh", "usage-mark"])
    parser.add_argument("action", nargs="?")
    parser.add_argument("--model", default="")
    parser.add_argument("--fields", default="{}", help="profile-set: JSON object of launch parameters")
    add_server_arguments(parser)
    add_pairing_arguments(parser)
    parser.add_argument("--name", default="")
    parser.add_argument("--cwd", default="", help="orchestrator-mode: the workspace folder whose sensitivity is checked")
    parser.add_argument("--url", default="")
    parser.add_argument("--accept", default="internal")
    parser.add_argument("--priority", type=int, default=10)
    parser.add_argument("--value", default="", help="budget-set: the amount, empty = no cap")
    parser.add_argument("--key", default="", help="kaggle-set: the notebook's API key, empty = keep the saved one")
    parser.add_argument("--levels", default="", help="thinking: comma list like low=false,high=true")
    parser.add_argument("--hours", type=float, default=NIGHT_HOURS, help="night-run on: hours until the run stops")
    parser.add_argument("--max", dest="max_continues", type=int, default=NIGHT_MAX_CONTINUES, help="night-run on: continue limit")
    return parser


def add_pairing_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the pairing connection and replacement options to the panel parser."""
    parser.add_argument("--ip", default="")
    parser.add_argument("--port", type=int, default=pairing.PAIRING_PORT)
    parser.add_argument("--code", default="")
    parser.add_argument("--replace", action="store_true", help="pair-join: replace a different lab key")


def guarded(action: Callable[..., dict[str, Any]], *args: Any) -> dict[str, Any]:
    """Run a preset action; a refusal comes back as {"error": text}, not as a crash."""
    try:
        return action(*args)
    except SensitivityRefused as problem:
        return {"error": str(problem), "mark": problem.ceiling}
    except ValueError as problem:
        return {"error": str(problem)}


def info_answers(args: argparse.Namespace) -> dict[str, Callable[[], Any]]:
    """Read-only actions and the function that answers each; the lambdas run only when their action is chosen."""
    return {
        "status": status,
        "models": list_models,
        "command": lambda: {"command": command_for(args.action, args.model)},
        "preset-plan": lambda: guarded(plan_preset, args.name, args.cwd),
        "refresh-models": lambda: {"message": f"offered models refreshed for {', '.join(refresh_offered_models()) or 'no provider'}"},
        "apply-preset": lambda: guarded(apply_preset, args.name, args.cwd),
        "mark-folder": lambda: guarded(lambda: {"message": mark_folder(args.name, args.cwd)}),
        "pair-host": start_pairing_host,
        "pair-firewall": lambda: {"message": open_pair_firewall()},
        "pair-firewall-status": lambda: {"open": pair_firewall_open()},
        "pair-state": pairing_state,
        "pair-find": other_hosts,
        "pair-join": lambda: {"message": run_join(args)},
        "delegations": delegations,
        "agent-runs": lambda: panel_agent_runs.agent_runs_status(),
        "workers": list_workers,
    }


def action_output(args: argparse.Namespace, answers: dict[str, Callable[[], Any]]) -> dict[str, Any]:
    """The JSON object one action prints: a read-only answer, or the message of a change or a quick action."""
    if args.what in answers:
        return answers[args.what]()
    if args.what in ("role", "worker-add", "worker-remove", "worker-enable", "worker-test", "orchestrator", "orchestrator-mode", "fix-model", "budget-set", "profile-set", "delegation-set", "supervisor-set", "escalation-set", "kaggle-set", "kaggle-test", "night-run", "agent-run-set", "agent-run-resume", "usage-refresh", "usage-mark"):
        return {"message": run_config_action(args)}
    if args.what == "thinking":
        return {"message": set_thinking(parse_levels(args.levels))}
    try:
        return {"message": run_quick(args.what, args.model, args.share, args.slots)}
    except (ValueError, OSError) as problem:
        return {"error": str(problem)}


LEAD_COMMANDS = ("lead-status", "lead-set", "lead-launch", "lead-rules")


def lead_rules_installed(vendor: str) -> bool:
    """Detect owned rules rather than treating unrelated user instructions as installed."""
    if vendor not in lead.CLI_VENDORS:
        return False
    path = lead_rules.rules_path(vendor)
    if not path.is_file():
        return False
    if vendor == "agy":
        return True
    content = path.read_text(encoding="utf-8")
    return lead_rules._block_bounds(content) is not None


def lead_vendor_status(vendor: str) -> dict[str, Any]:
    """Report binary availability and the installed rules for one lead."""
    return {"id": vendor, "available": lead._find_binary(vendor) is not None,
            "ceiling": lead.ceiling(vendor), "rules_installed": lead_rules_installed(vendor)}


def lead_status(cwd: str = "") -> dict[str, Any]:
    """Return the selected lead, vendor capabilities and current repository sensitivity."""
    return {"lead": lead.get_lead(),
            "vendors": [lead_vendor_status(vendor) for vendor in lead.VENDORS],
            "repo_sensitivity": upstream.repo_sensitivity(Path(cwd or Path.cwd()).resolve())}


def set_panel_lead(vendor: str) -> dict[str, Any]:
    """Persist the selected vendor and report the resulting selection."""
    lead.set_lead(vendor)
    return {"lead": lead.get_lead()}


def change_lead_rules(action: str, vendor: str) -> dict[str, Any]:
    """Install or remove owned rules and return a JSON-compatible result."""
    if action == "install":
        return {"path": str(lead_rules.install(vendor)), "rules_installed": True}
    return {"removed": lead_rules.uninstall(vendor), "rules_installed": False}


def build_lead_parser() -> argparse.ArgumentParser:
    """Define lead subcommands separately to preserve the existing panel argument grammar."""
    parser = argparse.ArgumentParser(prog="foremankit.panel")
    commands = parser.add_subparsers(dest="what", required=True)
    status_parser = commands.add_parser("lead-status")
    status_parser.add_argument("--cwd", default="")
    selection = commands.add_parser("lead-set")
    selection.add_argument("vendor", choices=lead.VENDORS)
    launch = commands.add_parser("lead-launch")
    launch.add_argument("vendor", choices=lead.VENDORS)
    launch.add_argument("--cwd", required=True)
    rules = commands.add_parser("lead-rules")
    rules.add_argument("action", choices=("install", "uninstall"))
    rules.add_argument("vendor", choices=lead.CLI_VENDORS)
    return parser


def parse_panel_arguments(argv: list[str] | None) -> argparse.Namespace:
    """Choose the lead subcommand grammar or the unchanged legacy panel grammar."""
    arguments = sys.argv[1:] if argv is None else argv
    parser = build_lead_parser() if arguments and arguments[0] in LEAD_COMMANDS else build_parser()
    return parser.parse_args(arguments)


def lead_output(args: argparse.Namespace) -> dict[str, Any]:
    """Dispatch lead commands without launching processes or registering MCP."""
    if args.what == "lead-status":
        return guarded(lead_status, args.cwd)
    if args.what == "lead-set":
        return set_panel_lead(args.vendor)
    if args.what == "lead-launch":
        return lead.plan_launch(args.vendor, args.cwd)
    return guarded(change_lead_rules, args.action, args.vendor)


def main(argv: list[str] | None = None) -> None:
    """Console entry: print the JSON answer of a read-only action, or carry out a change or a quick action."""
    load_env()   # provider keys from .env: the preset checks that the chosen provider has one
    args = parse_panel_arguments(argv)
    if args.what in LEAD_COMMANDS:
        print(json.dumps(lead_output(args)))
        return
    answers = info_answers(args)
    if args.what == "pair-serve":
        serve_pairing(os.environ["FOREMANKIT_PAIR_CODE"])
    else:
        print(json.dumps(action_output(args, answers)))


if __name__ == "__main__":
    main()
