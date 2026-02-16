#!/usr/bin/env python3
"""
Multi-Tenant Platform Validation Script (stdin pipe version)

Usage:
    python scripts/validate.py
"""

import json
import subprocess
import sys
from dataclasses import dataclass, field

try:
    from rich.console import Console
    from rich.table import Table
    console = Console()
    HAS_RICH = True
except ImportError:
    HAS_RICH = False

MASTER_KEY = "sk-master-key-change-in-production"
LITELLM_URL = "http://localhost:4000"

TENANTS = {
    "tenant-a": {"budget": 100, "rpm": 10, "gpu_quota": 25},
    "tenant-b": {"budget": 200, "rpm": 20, "gpu_quota": 50},
    "tenant-c": {"budget": 50,  "rpm": 5,  "gpu_quota": 25},
}


@dataclass
class CheckResult:
    name: str
    passed: bool
    message: str
    category: str = "general"


@dataclass
class ValidationReport:
    checks: list = field(default_factory=list)

    @property
    def total(self): return len(self.checks)
    @property
    def passed(self): return sum(1 for c in self.checks if c.passed)
    @property
    def failed(self): return sum(1 for c in self.checks if not c.passed)

    def add(self, r: CheckResult):
        self.checks.append(r)

    def print_report(self):
        if HAS_RICH:
            table = Table(title="Validation Report")
            table.add_column("Category", style="dim")
            table.add_column("Check", style="cyan")
            table.add_column("Status")
            table.add_column("Message")
            for c in self.checks:
                s = "[green]✓ PASS[/green]" if c.passed else "[red]✗ FAIL[/red]"
                table.add_row(c.category, c.name, s, c.message)
            console.print(table)
            console.print(f"\n[bold]Total: {self.total} | "
                         f"[green]Passed: {self.passed}[/green] | "
                         f"[red]Failed: {self.failed}[/red][/bold]")
        else:
            print("\nVALIDATION REPORT")
            print("=" * 70)
            for c in self.checks:
                icon = "✓" if c.passed else "✗"
                print(f"  [{c.category}] {icon} {c.name}: {c.message}")
            print(f"\nTotal: {self.total} | Passed: {self.passed} | Failed: {self.failed}")


report = ValidationReport()


def kubectl(cmd):
    r = subprocess.run(f"kubectl {cmd}", shell=True, capture_output=True, text=True)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def get_pod(namespace, label):
    r = subprocess.run(
        f"kubectl get pods -n {namespace} -l {label} "
        f"--field-selector=status.phase=Running -o jsonpath={{.items[0].metadata.name}}",
        shell=True, capture_output=True, text=True
    )
    return r.stdout.strip()


def run_in_pod(pod, namespace, container, script):
    r = subprocess.run(
        ["kubectl", "exec", "-i", "-n", namespace, pod, "-c", container, "--", "python", "-u"],
        input=script, capture_output=True, text=True, timeout=30
    )
    return r.stdout.strip()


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
        return {"status": 0, "error": raw[:200] if raw else "empty"}


# ── Checks ───────────────────────────────────────────────────────────────────

def check_namespaces():
    for ns in ["tenant-a", "tenant-b", "tenant-c", "llm-platform", "monitoring"]:
        rc, out, _ = kubectl(f"get ns {ns} -o jsonpath='{{.metadata.name}}'")
        report.add(CheckResult(f"Namespace '{ns}'", rc == 0, "Exists" if rc == 0 else "Missing", "namespace"))

def check_namespace_labels():
    for ns in ["tenant-a", "tenant-b", "tenant-c"]:
        rc, out, _ = kubectl(f"get ns {ns} -o jsonpath='{{.metadata.labels.tenant}}'")
        report.add(CheckResult(f"Label on '{ns}'", rc == 0 and ns in out, f"tenant={out}", "namespace"))

def check_cilium_pods():
    rc, out, _ = kubectl("get pods -n kube-system -l k8s-app=cilium --no-headers")
    pods = [l for l in out.split("\n") if l.strip()] if out else []
    running = all("Running" in l for l in pods)
    report.add(CheckResult("Cilium agents", rc == 0 and running, f"{len(pods)} pods", "cilium"))

def check_network_policies():
    for ns in ["tenant-a", "tenant-b", "tenant-c"]:
        rc, out, _ = kubectl(f"get cnp -n {ns} --no-headers")
        count = len([l for l in out.split("\n") if l.strip()]) if out else 0
        report.add(CheckResult(f"Policies in '{ns}'", count > 0, f"{count} policies", "cilium"))

def check_litellm_pods():
    rc, out, _ = kubectl("get pods -n llm-platform -l app=litellm --no-headers")
    running = "Running" in out if out else False
    report.add(CheckResult("LiteLLM pods", running, "Running" if running else "Not ready", "litellm"))

def check_litellm_health(pod):
    result = litellm_call(pod, "GET", "/health")
    ok = result.get("status") == 200
    report.add(CheckResult("LiteLLM health", ok, f"HTTP {result.get('status')}", "litellm"))

def check_key_generation(pod):
    result = litellm_call(pod, "POST", "/key/generate", {
        "models": ["test/echo-model"], "max_budget": 1, "rpm_limit": 5,
        "metadata": {"tenant": "validation-test"}
    })
    ok = result.get("status") == 200
    report.add(CheckResult("Key generation", ok, "OK" if ok else f"HTTP {result.get('status')}", "litellm"))
    return result.get("data", {}).get("key") if ok else None

def check_chat_completion(pod, key):
    result = litellm_call(pod, "POST", "/v1/chat/completions", {
        "model": "test/echo-model", "messages": [{"role": "user", "content": "validate"}]
    }, api_key=key)
    ok = result.get("status") == 200
    report.add(CheckResult("Chat completion", ok, "OK" if ok else f"HTTP {result.get('status')}", "litellm"))

def check_invalid_key_rejected(pod):
    result = litellm_call(pod, "POST", "/v1/chat/completions", {
        "model": "test/echo-model", "messages": [{"role": "user", "content": "fail"}]
    }, api_key="sk-invalid-key")
    rejected = result.get("status") in (401, 403)
    report.add(CheckResult("Invalid key rejected", rejected, f"HTTP {result.get('status')}", "litellm"))

def check_rate_limiting(pod):
    # Create key with RPM=2
    result = litellm_call(pod, "POST", "/key/generate", {
        "models": ["test/echo-model"], "max_budget": 1, "rpm_limit": 2,
        "metadata": {"tenant": "ratelimit-validate"}
    })
    if result.get("status") != 200:
        report.add(CheckResult("Rate limiting", False, "Cannot create key", "litellm"))
        return

    key = result["data"]["key"]
    rate_limited = False
    for i in range(6):
        r = litellm_call(pod, "POST", "/v1/chat/completions", {
            "model": "test/echo-model", "messages": [{"role": "user", "content": f"rate {i}"}]
        }, api_key=key)
        if r.get("status") == 429:
            rate_limited = True
            break

    report.add(CheckResult("Rate limiting", rate_limited,
                           "429 detected" if rate_limited else "No 429 (warm-up needed)", "litellm"))

def check_dcgm_pods():
    rc, out, _ = kubectl("get pods -n monitoring -l app=dcgm-exporter-simulator --no-headers")
    running = "Running" in out if out else False
    report.add(CheckResult("DCGM exporter pods", running, "Running" if running else "Not ready", "dcgm"))

def check_dcgm_metrics():
    dcgm_pod = get_pod("monitoring", "app=dcgm-exporter-simulator")
    if not dcgm_pod:
        report.add(CheckResult("DCGM metrics", False, "No pod", "dcgm"))
        return

    script = "import urllib.request\nprint(urllib.request.urlopen('http://localhost:9400/metrics').read().decode())"
    metrics = run_in_pod(dcgm_pod, "monitoring", "simulator", script)

    has_util = "DCGM_FI_DEV_GPU_UTIL" in metrics if metrics else False
    has_tenant = 'tenant=' in metrics if metrics else False
    report.add(CheckResult("GPU utilization metrics", has_util, "Found" if has_util else "Missing", "dcgm"))
    report.add(CheckResult("Tenant labels in metrics", has_tenant, "Found" if has_tenant else "Missing", "dcgm"))

def check_resource_quotas():
    for ns in ["tenant-a", "tenant-b", "tenant-c"]:
        rc, out, _ = kubectl(f"get resourcequota -n {ns} --no-headers")
        has = rc == 0 and len(out.strip()) > 0
        report.add(CheckResult(f"ResourceQuota in '{ns}'", has, "Applied" if has else "Missing", "quota"))

def check_limit_ranges():
    for ns in ["tenant-a", "tenant-b", "tenant-c"]:
        rc, out, _ = kubectl(f"get limitrange -n {ns} --no-headers")
        has = rc == 0 and len(out.strip()) > 0
        report.add(CheckResult(f"LimitRange in '{ns}'", has, "Applied" if has else "Missing", "quota"))

def check_gpu_api_linkage(pod):
    dcgm_pod = get_pod("monitoring", "app=dcgm-exporter-simulator")
    if not dcgm_pod:
        report.add(CheckResult("GPU-API linkage", False, "No DCGM pod", "linkage"))
        return

    script = "import urllib.request\nprint(urllib.request.urlopen('http://localhost:9400/metrics').read().decode())"
    metrics = run_in_pod(dcgm_pod, "monitoring", "simulator", script)
    has_tenant_gpu = 'tenant=' in metrics if metrics else False

    health = litellm_call(pod, "GET", "/health")
    llm_ok = health.get("status") == 200

    ok = has_tenant_gpu and llm_ok
    report.add(CheckResult("GPU-API linkage feasibility", ok,
                           "Both DCGM tenant labels and LiteLLM available" if ok else "Missing components",
                           "linkage"))


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    if HAS_RICH:
        console.print("[bold blue]Multi-Tenant Platform Validation[/bold blue]\n")

    pod = get_pod("llm-platform", "app=litellm,component=proxy")
    if not pod:
        print("✗ No running LiteLLM pod!")
        sys.exit(1)

    # Infrastructure checks
    check_namespaces()
    check_namespace_labels()
    check_cilium_pods()
    check_network_policies()
    check_litellm_pods()
    check_dcgm_pods()
    check_resource_quotas()
    check_limit_ranges()

    # API checks
    check_litellm_health(pod)
    test_key = check_key_generation(pod)
    if test_key:
        check_chat_completion(pod, test_key)
    check_invalid_key_rejected(pod)
    check_rate_limiting(pod)
    check_dcgm_metrics()
    check_gpu_api_linkage(pod)

    report.print_report()
    sys.exit(0 if report.failed == 0 else 1)


if __name__ == "__main__":
    main()