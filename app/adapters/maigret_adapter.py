import shutil, subprocess, time
from .base import AdapterResult, elapsed_ms
from ..engine.entropy import handle_passes_gate

def run(identity, api_keys, conn=None):
    handles = [h for h in identity.get("handles", []) if handle_passes_gate(h)]
    if not handles:
        return [AdapterResult("Maigret (optional)", "no eligible handle", "UNCHECKED",
                              reason="Handle entropy gate not passed; username enumeration suppressed")]
    binary = shutil.which("maigret")
    if not binary:
        return [AdapterResult("Maigret (optional)", handles[0], "UNCHECKED",
                              reason="Maigret executable not installed on this host; candidate not penalized")]
    started = time.time()
    try:
        proc = subprocess.run([binary, handles[0], "--top-sites", "50", "--no-progressbar"],
                              capture_output=True, text=True, timeout=60)
        output = (proc.stdout or "")[-4000:]
        hits = [line.strip() for line in output.splitlines() if line.strip().startswith("http")]
        personas = [{"name": identity.get("full_name", ""), "url": u, "platform": "Maigret",
                     "source_group": "maigret", "handle": handles[0]} for u in hits[:10]]
        return [AdapterResult("Maigret (optional)", handles[0], "HIT" if hits else "MISS",
                              str(proc.returncode), f"{len(hits)} profile record(s) returned",
                              elapsed_ms(started), personas=personas,
                              artifacts=[{"kind": "maigret", "title": "Maigret output excerpt",
                                          "url": "", "payload": {"excerpt": output},
                                          "http_status": "", "source_group": "maigret"}])]
    except Exception as e:
        return [AdapterResult("Maigret (optional)", handles[0], "UNCHECKED",
                              reason=f"{type(e).__name__}: {e}", latency_ms=elapsed_ms(started))]
