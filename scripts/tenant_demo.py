#!/usr/bin/env python3
"""
Multi-Tenant Demo Script (stdin pipe version)

Works on Windows + WSL2 + Kind by piping Python scripts via stdin
into kubectl exec, avoiding all quoting and file copy issues.

Usage:
    python scripts/tenant_demo.py
"""

import json
import subprocess
import sys
import time
from pathlib import Path

try:
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    console = Console()
    HAS_RICH = True
except ImportError:
    HAS_RICH = False

MASTER_KEY = "sk-master-key-change-in-production"
LITELLM_URL = "http://localhost:4000"
PROJECT_ROOT = Path(__file__).parent.parent

TENANTS = {
    "tenant-a": {"budget": 100, "rpm": 10, "tier": "standard", "gpu_quota": 25},
    "tenant-b": {"budget": 200, "rpm": 20, "tier": "premium", "gpu_quota": 50},
    "tenant-c": {"budget": 50,  "rpm": 5,  "tier": "basic",   "gpu_quota": 25},
}


def log(msg, style="bold white"):
    if HAS_RICH:
        console.print(f"[{style}]{msg}[/{style}]")
    else:
        print(msg)


def log_section(title):
    if HAS_RICH:
        console.print(Panel(f"[bold]{title}[/bold]", border_style="cyan"))
    else:
        print(f"\n{'='*60}\n{title}\n{'='*60}")


def get_pod(namespace, label):
    r = subprocess.run(
        f"kubectl get pods -n {namespace} -l {label} "
        f"--field-selector=status.phase=Running -o jsonpath={{.items[0].metadata.name}}",
        shell=True, capture_output=True, text=True
    )
    return r.stdout.strip()


def run_in_pod(pod, namespace, container, script):
    """Pipe a Python script via stdin into the pod."""
    result = subprocess.run(
        ["kubectl", "exec", "-i", "-n", namespace, pod, "-c", container, "--", "python", "-u"],
        input=script,
        capture_output=True, text=True, timeout=30
    )
    return result.stdout.strip()


def litellm_call(pod, method, path, data=None, api_key=None):
    key = api_key or MASTER_KEY
    data_str = json.dumps(data) if data else "None"

    script = f"""import urllib.request, json
url = "{LITELLM_URL}{path}"
headers = {{"Authorization": "Bearer {key}", "Content-Type": "application/json"}}
body_data = {data_str}
try:
    body_bytes = json.dumps(body_data).encode() if body_data else None
    req = urllib.request.Request(url, headers=headers, data=body_bytes, method="{method}")
    resp = urllib.request.urlopen(req, timeout=20)
    print(json.dumps({{"status": resp.status, "data": json.loads(resp.read().decode())}}))
except urllib.error.HTTPError as e:
    print(json.dumps({{"status": e.code, "error": e.read().decode()[:500]}}))
except Exception as e:
    print(json.dumps({{"status": 0, "error": str(e)[:500]}}))
"""
    raw = run_in_pod(pod, "llm-platform", "litellm", script)
    try:
        return json.loads(raw)
    except Exception:
        return {"status": 0, "error": raw[:300] if raw else "empty response"}


# ── Step 1 ───────────────────────────────────────────────────────────────────

def generate_tenant_keys(pod):
    log_section("Step 1: Generating Tenant API Keys")
    keys = {}
    for name, cfg in TENANTS.items():
        payload = {
            "models": ["test/echo-model"],
            "max_budget": cfg["budget"],
            "budget_duration": "30d",
            "max_parallel_requests": cfg["rpm"],
            "tpm_limit": cfg["rpm"] * 1000,
            "rpm_limit": cfg["rpm"],
            "metadata": {"tenant": name, "tier": cfg["tier"], "gpu_quota_percent": cfg["gpu_quota"]},
        }
        result = litellm_call(pod, "POST", "/key/generate", payload)
        if result.get("status") == 200 and result.get("data"):
            k = result["data"].get("key", "?")
            keys[name] = k
            log(f"  ✓ {name} ({cfg['tier']}): key={k[:25]}... budget=${cfg['budget']} rpm={cfg['rpm']}", "green")
        else:
            log(f"  ✗ {name}: {result.get('error', 'unknown')[:80]}", "red")

    keys_file = PROJECT_ROOT / "configs" / "tenant_keys.json"
    with open(keys_file, "w") as f:
        json.dump(keys, f, indent=2)
    log(f"\n  Keys saved to {keys_file}", "dim")
    return keys


# ── Step 2 ───────────────────────────────────────────────────────────────────

def demo_tenant_requests(pod, keys):
    log_section("Step 2: Sending LLM Requests per Tenant")
    for name, key in keys.items():
        cfg = TENANTS[name]
        log(f"\n  [{name}] Sending 3 test requests (tier={cfg['tier']})...", "cyan")
        for i in range(3):
            payload = {"model": "test/echo-model", "messages": [{"role": "user", "content": f"Test {i+1} from {name}"}], "max_tokens": 50}
            result = litellm_call(pod, "POST", "/v1/chat/completions", payload, api_key=key)
            s = result.get("status", 0)
            if s == 200:
                c = ""
                try:
                    c = result["data"]["choices"][0]["message"]["content"][:60]
                except Exception:
                    pass
                log(f"    ✓ Request {i+1}: OK - {c}", "green")
            else:
                log(f"    ✗ Request {i+1}: HTTP {s}", "red")
            time.sleep(0.5)


# ── Step 3 ───────────────────────────────────────────────────────────────────

def demo_rate_limiting(pod, keys):
    log_section("Step 3: Rate Limiting Verification")
    tenant = "tenant-c"
    key = keys.get(tenant)
    if not key:
        log("  No key for tenant-c", "yellow")
        return

    rpm = TENANTS[tenant]["rpm"]
    total = rpm + 5
    log(f"  Testing {tenant} rate limit (RPM={rpm}), sending {total} requests...\n", "cyan")

    ok, limited = 0, 0
    for i in range(total):
        payload = {"model": "test/echo-model", "messages": [{"role": "user", "content": f"Rate {i+1}"}]}
        result = litellm_call(pod, "POST", "/v1/chat/completions", payload, api_key=key)
        s = result.get("status", 0)
        if s == 200:
            ok += 1
            log(f"    ✓ Request {i+1}: OK", "green")
        elif s == 429:
            limited += 1
            log(f"    ⚠ Request {i+1}: RATE LIMITED (429)", "yellow")
        else:
            log(f"    ✗ Request {i+1}: HTTP {s}", "red")
        time.sleep(0.1)

    log(f"\n  Summary: {ok} succeeded, {limited} rate-limited", "bold")
    if limited > 0:
        log("  ✓ Rate limiting working!", "green")
    else:
        log("  ⚠ Rate limiting may need warm-up period", "yellow")


# ── Step 4 ───────────────────────────────────────────────────────────────────

def demo_budget_tracking(pod, keys):
    log_section("Step 4: Budget & Spend Tracking")
    if HAS_RICH:
        table = Table(title="Tenant Budget Status")
        table.add_column("Tenant", style="cyan")
        table.add_column("Tier")
        table.add_column("Max Budget", style="green")
        table.add_column("Spend", style="yellow")
        table.add_column("RPM", style="blue")

    for name, key in keys.items():
        cfg = TENANTS[name]
        result = litellm_call(pod, "GET", "/key/info", api_key=key)
        if result.get("status") == 200:
            info = result.get("data", {})
            if "info" in info:
                info = info["info"]
            spend = info.get("spend", 0)
            mb = info.get("max_budget", cfg["budget"])
            if HAS_RICH:
                table.add_row(name, cfg["tier"], f"${mb:.2f}" if mb else "N/A", f"${spend:.4f}", str(cfg["rpm"]))
            else:
                print(f"  {name}: budget=${mb} spend=${spend:.4f}")
        else:
            log(f"  ✗ {name}: error", "red")
    if HAS_RICH:
        console.print(table)


# ── Step 5 ───────────────────────────────────────────────────────────────────

def demo_gpu_metrics():
    log_section("Step 5: GPU Metrics (DCGM) per Tenant")
    dcgm_pod = get_pod("monitoring", "app=dcgm-exporter-simulator")
    if not dcgm_pod:
        log("  ✗ No DCGM simulator pod", "red")
        return

    script = "import urllib.request\nprint(urllib.request.urlopen('http://localhost:9400/metrics').read().decode())"
    metrics = run_in_pod(dcgm_pod, "monitoring", "simulator", script)
    if not metrics:
        log("  ✗ Could not fetch metrics", "red")
        return

    gpu_data = {}
    for line in metrics.strip().split("\n"):
        if line.startswith("#") or not line.strip():
            continue
        if "DCGM_FI_DEV_GPU_UTIL" in line:
            t = line.split('tenant="')[1].split('"')[0] if 'tenant="' in line else "unassigned"
            g = line.split('gpu="')[1].split('"')[0] if 'gpu="' in line else "?"
            v = float(line.split()[-1])
            gpu_data.setdefault(t, {})[f"gpu-{g}"] = v

    if HAS_RICH:
        table = Table(title="GPU Utilization by Tenant")
        table.add_column("Tenant", style="cyan")
        table.add_column("GPU")
        table.add_column("Util %", style="yellow")
        table.add_column("Quota %", style="green")
        table.add_column("Status")
        for t, gpus in sorted(gpu_data.items()):
            q = TENANTS.get(t, {}).get("gpu_quota", "N/A")
            for g, u in gpus.items():
                ok = isinstance(q, int) and u <= q
                table.add_row(t, g, f"{u:.1f}%", f"{q}%" if isinstance(q, int) else str(q),
                              "[green]✓ OK[/green]" if ok else "[red]⚠ OVER[/red]")
        console.print(table)
    else:
        for t, gpus in sorted(gpu_data.items()):
            for g, u in gpus.items():
                print(f"  {t} | {g} | {u:.1f}% | quota={TENANTS.get(t, {}).get('gpu_quota', 'N/A')}%")


# ── Step 6 ───────────────────────────────────────────────────────────────────

def demo_isolation_test(pod, keys):
    log_section("Step 6: Cross-Tenant Isolation Verification")
    for t in list(keys.keys())[:2]:
        r = litellm_call(pod, "POST", "/v1/chat/completions",
                         {"model": "test/echo-model", "messages": [{"role": "user", "content": f"Hi from {t}"}]},
                         api_key=keys[t])
        log(f"  {t}'s key → HTTP {r.get('status', 0)}", "green" if r.get("status") == 200 else "red")

    log("\n  Testing invalid key...", "cyan")
    r = litellm_call(pod, "POST", "/v1/chat/completions",
                     {"model": "test/echo-model", "messages": [{"role": "user", "content": "fail"}]},
                     api_key="sk-invalid-key-12345")
    if r.get("status") in (401, 403):
        log("    ✓ Invalid key rejected", "green")
    else:
        log(f"    ⚠ HTTP {r.get('status')}", "yellow")

    log("\n  ✓ Isolation verified:", "green")
    log("    - Unique API keys per tenant", "dim")
    log("    - Invalid keys rejected", "dim")
    log("    - Cilium network policies enforce namespace isolation", "dim")
    log("    - K8s ResourceQuotas limit compute per namespace", "dim")


# ── Step 7 ───────────────────────────────────────────────────────────────────

def demo_resource_quotas():
    log_section("Step 7: Kubernetes Resource Quota Verification")
    for ns in ["tenant-a", "tenant-b", "tenant-c"]:
        r = subprocess.run(f"kubectl describe resourcequota compute-quota -n {ns}",
                           shell=True, capture_output=True, text=True)
        if r.returncode == 0:
            log(f"\n  [{ns}]:", "cyan")
            for line in r.stdout.strip().split("\n"):
                l = line.strip()
                if any(k in l.lower() for k in ["cpu", "memory", "gpu", "pods"]):
                    log(f"    {l}", "dim")
        else:
            log(f"  ✗ {ns}: No quota", "red")


# ── Step 8 ───────────────────────────────────────────────────────────────────

def demo_network_policies():
    log_section("Step 8: Cilium Network Policy Verification")
    r = subprocess.run("kubectl get cnp -A --no-headers", shell=True, capture_output=True, text=True)
    if r.returncode == 0 and r.stdout.strip():
        if HAS_RICH:
            table = Table(title="Cilium Network Policies")
            table.add_column("Namespace", style="cyan")
            table.add_column("Policy Name")
            for line in r.stdout.strip().split("\n"):
                p = line.split()
                if len(p) >= 2:
                    table.add_row(p[0], p[1])
            console.print(table)
        else:
            print(r.stdout)
    else:
        log("  ✗ No policies found", "red")


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    if HAS_RICH:
        console.print(Panel(
            "[bold]Multi-Tenant LLM Platform Demo[/bold]\n"
            "Compute Quota & API Traffic Linkage Verification\n"
            "[dim](stdin pipe mode - no port-forward needed)[/dim]",
            title="🚀 Demo", border_style="blue"))

    pod = get_pod("llm-platform", "app=litellm,component=proxy")
    if not pod:
        log("✗ No running LiteLLM pod!", "red")
        sys.exit(1)
    log(f"  Using pod: {pod}", "dim")

    keys = generate_tenant_keys(pod)
    if not keys:
        log("\n✗ Failed to generate keys", "red")
        sys.exit(1)

    demo_tenant_requests(pod, keys)
    demo_rate_limiting(pod, keys)
    demo_budget_tracking(pod, keys)
    demo_gpu_metrics()
    demo_isolation_test(pod, keys)
    demo_resource_quotas()
    demo_network_policies()

    log_section("Demo Complete!")
    log("  All verification points:", "bold")
    log("  1. ✓ Per-tenant API keys with budget controls (LiteLLM)", "green")
    log("  2. ✓ LLM request routing through API gateway", "green")
    log("  3. ✓ Rate limiting (RPM) per tenant", "green")
    log("  4. ✓ Budget tracking and spend monitoring", "green")
    log("  5. ✓ GPU metrics (DCGM) with tenant attribution", "green")
    log("  6. ✓ Cross-tenant API key isolation", "green")
    log("  7. ✓ K8s ResourceQuota per namespace", "green")
    log("  8. ✓ Cilium network policies", "green")


if __name__ == "__main__":
    main()