#!/usr/bin/env python3
"""
Multi-Tenant K8s LLM Platform - Deployment Orchestrator

This script automates the deployment of the entire multi-tenant LLM platform
including Cilium, LiteLLM, DCGM monitoring, and tenant configuration.

Usage:
    python scripts/deploy.py setup-all     # Full deployment
    python scripts/deploy.py setup-cluster # Create Kind cluster only
    python scripts/deploy.py setup-cilium  # Install Cilium only
    python scripts/deploy.py setup-litellm # Deploy LiteLLM only
    python scripts/deploy.py setup-dcgm    # Deploy DCGM exporter only
    python scripts/deploy.py setup-monitoring  # Deploy Prometheus + Grafana
    python scripts/deploy.py verify        # Verify deployment
    python scripts/deploy.py cleanup       # Tear down everything
"""

import subprocess
import sys
import time
import json
import os
from pathlib import Path

try:
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.progress import Progress, SpinnerColumn, TextColumn
    console = Console()
    HAS_RICH = True
except ImportError:
    HAS_RICH = False

# ──────────────────────────────────────────────────────────────────────────────
# Configuration
# ──────────────────────────────────────────────────────────────────────────────

PROJECT_ROOT = Path(__file__).parent.parent
MANIFESTS_DIR = PROJECT_ROOT / "manifests"
CLUSTER_NAME = "multi-tenant-llm"

TENANTS = {
    "tenant-a": {"budget": 100, "rpm": 10, "tpm": 10000, "tier": "standard", "gpu_quota": 25},
    "tenant-b": {"budget": 200, "rpm": 20, "tpm": 50000, "tier": "premium", "gpu_quota": 50},
    "tenant-c": {"budget": 50, "rpm": 5, "tpm": 5000, "tier": "basic", "gpu_quota": 25},
}

LITELLM_MASTER_KEY = os.getenv("LITELLM_MASTER_KEY", "sk-master-key-change-in-production")
LITELLM_BASE_URL = os.getenv("LITELLM_BASE_URL", "http://localhost:4000")


def log(msg: str, style: str = "bold green"):
    """Print a styled log message."""
    if HAS_RICH:
        console.print(f"[{style}]→ {msg}[/{style}]")
    else:
        print(f"→ {msg}")


def log_error(msg: str):
    """Print an error message."""
    if HAS_RICH:
        console.print(f"[bold red]✗ {msg}[/bold red]")
    else:
        print(f"✗ ERROR: {msg}")


def log_success(msg: str):
    """Print a success message."""
    if HAS_RICH:
        console.print(f"[bold green]✓ {msg}[/bold green]")
    else:
        print(f"✓ {msg}")


def run_cmd(cmd: str, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    """Run a shell command with logging."""
    log(f"Running: {cmd}", "dim")
    result = subprocess.run(
        cmd, shell=True, check=check,
        capture_output=capture, text=True
    )
    return result


def wait_for_pods(namespace: str, label: str = "", timeout: int = 300):
    """Wait for all pods in a namespace to be ready."""
    log(f"Waiting for pods in {namespace} to be ready...")
    selector = f"-l {label}" if label else ""
    cmd = (
        f"kubectl wait --for=condition=ready pod {selector} "
        f"-n {namespace} --timeout={timeout}s"
    )
    try:
        run_cmd(cmd)
        log_success(f"All pods in {namespace} are ready")
    except subprocess.CalledProcessError:
        log_error(f"Timeout waiting for pods in {namespace}")
        run_cmd(f"kubectl get pods -n {namespace}", check=False)


# ──────────────────────────────────────────────────────────────────────────────
# Deployment Steps
# ──────────────────────────────────────────────────────────────────────────────

def check_prerequisites():
    """Check that required tools are installed."""
    log("Checking prerequisites...")
    tools = {
        "docker": "docker --version",
        "kubectl": "kubectl version --client -o json",
        "helm": "helm version --short",
        "kind": "kind version",
    }
    missing = []
    for tool, cmd in tools.items():
        try:
            run_cmd(cmd, capture=True)
            log_success(f"{tool} found")
        except (subprocess.CalledProcessError, FileNotFoundError):
            log_error(f"{tool} not found")
            missing.append(tool)

    if missing:
        log_error(f"Missing required tools: {', '.join(missing)}")
        log("Please install the missing tools before proceeding.")
        sys.exit(1)


def setup_cluster():
    """Create a Kind cluster with the custom configuration."""
    log("Creating Kind cluster...")

    # Check if cluster already exists
    result = run_cmd(f"kind get clusters", capture=True, check=False)
    if CLUSTER_NAME in result.stdout:
        log(f"Cluster '{CLUSTER_NAME}' already exists. Deleting...", "yellow")
        run_cmd(f"kind delete cluster --name {CLUSTER_NAME}")

    config_path = MANIFESTS_DIR / "base" / "cluster-config.yaml"
    run_cmd(f"kind create cluster --config {config_path}")
    run_cmd(f"kubectl cluster-info --context kind-{CLUSTER_NAME}")
    log_success("Kind cluster created successfully")


def setup_namespaces():
    """Create tenant namespaces and shared platform namespaces."""
    log("Creating namespaces...")
    run_cmd(f"kubectl apply -f {MANIFESTS_DIR / 'namespaces' / 'tenants.yaml'}")
    log_success("Namespaces created")


def setup_cilium():
    """Install Cilium CNI using Helm."""
    log("Installing Cilium...")

    # Add Cilium Helm repo
    run_cmd("helm repo add cilium https://helm.cilium.io/", check=False)
    run_cmd("helm repo update")

    values_path = MANIFESTS_DIR / "cilium" / "cilium-values.yaml"
    run_cmd(
        f"helm install cilium cilium/cilium "
        f"--namespace kube-system "
        f"--values {values_path} "
        f"--wait --timeout 5m"
    )

    # Wait for Cilium to be ready
    log("Waiting for Cilium to be ready...")
    time.sleep(10)

    # Check Cilium status
    run_cmd("cilium status --wait", check=False)
    log_success("Cilium installed")

    # Apply network policies
    log("Applying Cilium network policies...")
    run_cmd(f"kubectl apply -f {MANIFESTS_DIR / 'cilium' / 'network-policies.yaml'}")
    run_cmd(f"kubectl apply -f {MANIFESTS_DIR / 'cilium' / 'l7-policies.yaml'}")
    log_success("Cilium network policies applied")


def setup_resource_quotas():
    """Apply ResourceQuotas and LimitRanges to tenant namespaces."""
    log("Applying resource quotas...")
    run_cmd(f"kubectl apply -f {MANIFESTS_DIR / 'quotas' / 'resource-quotas.yaml'}")
    run_cmd(f"kubectl apply -f {MANIFESTS_DIR / 'quotas' / 'limit-ranges.yaml'}")
    log_success("Resource quotas applied")


def setup_litellm():
    """Deploy LiteLLM proxy and mock LLM backend."""
    log("Deploying LiteLLM...")

    # Apply ConfigMap and Secrets
    run_cmd(f"kubectl apply -f {MANIFESTS_DIR / 'litellm' / 'configmap.yaml'}")
    # Apply Deployment
    run_cmd(f"kubectl apply -f {MANIFESTS_DIR / 'litellm' / 'deployment.yaml'}")
    # Apply Service
    run_cmd(f"kubectl apply -f {MANIFESTS_DIR / 'litellm' / 'service.yaml'}")

    # Wait for pods
    wait_for_pods("llm-platform", "app=litellm", timeout=180)
    wait_for_pods("llm-platform", "app=mock-llm", timeout=120)
    log_success("LiteLLM deployed")


def setup_dcgm():
    """Deploy DCGM exporter (simulated for non-GPU environments)."""
    log("Deploying DCGM exporter...")
    run_cmd(f"kubectl apply -f {MANIFESTS_DIR / 'dcgm' / 'dcgm-exporter.yaml'}")
    run_cmd(f"kubectl apply -f {MANIFESTS_DIR / 'dcgm' / 'gpu-quota-configmap.yaml'}")
    wait_for_pods("monitoring", "app=dcgm-exporter-simulator", timeout=120)
    log_success("DCGM exporter deployed")


def setup_monitoring():
    """Deploy Prometheus and Grafana via kube-prometheus-stack."""
    log("Deploying monitoring stack...")

    # Add Prometheus Helm repo
    run_cmd("helm repo add prometheus-community https://prometheus-community.github.io/helm-charts", check=False)
    run_cmd("helm repo update")

    values_path = MANIFESTS_DIR / "monitoring" / "prometheus-values.yaml"
    run_cmd(
        f"helm install monitoring prometheus-community/kube-prometheus-stack "
        f"--namespace monitoring "
        f"--values {values_path} "
        f"--wait --timeout 5m"
    )

    # Apply alerting rules
    run_cmd(f"kubectl apply -f {MANIFESTS_DIR / 'monitoring' / 'alerting-rules.yaml'}")
    # Apply Grafana dashboards
    run_cmd(f"kubectl apply -f {MANIFESTS_DIR / 'monitoring' / 'grafana-dashboards.yaml'}")

    log_success("Monitoring stack deployed")


def create_tenant_api_keys():
    """Create LiteLLM API keys for each tenant."""
    log("Creating tenant API keys...")

    import requests

    api_keys = {}
    for tenant_name, config in TENANTS.items():
        payload = {
            "models": ["test/echo-model", "local/llama2", "gpt-3.5-turbo"],
            "max_budget": config["budget"],
            "budget_duration": "30d",
            "max_parallel_requests": config["rpm"],
            "tpm_limit": config["tpm"],
            "rpm_limit": config["rpm"],
            "metadata": {
                "tenant": tenant_name,
                "tier": config["tier"],
                "gpu_quota_percent": config["gpu_quota"],
            },
        }

        try:
            resp = requests.post(
                f"{LITELLM_BASE_URL}/key/generate",
                headers={
                    "Authorization": f"Bearer {LITELLM_MASTER_KEY}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=10,
            )
            if resp.status_code == 200:
                key_data = resp.json()
                api_key = key_data.get("key", "unknown")
                api_keys[tenant_name] = api_key
                log_success(f"  {tenant_name}: key={api_key[:20]}... budget=${config['budget']} rpm={config['rpm']}")
            else:
                log_error(f"  {tenant_name}: Failed ({resp.status_code}): {resp.text}")
        except requests.exceptions.ConnectionError:
            log_error(f"  Cannot connect to LiteLLM at {LITELLM_BASE_URL}")
            log("  Make sure LiteLLM is running and port-forwarding is active")
            break

    # Save keys to file
    keys_file = PROJECT_ROOT / "configs" / "tenant_keys.json"
    with open(keys_file, "w") as f:
        json.dump(api_keys, f, indent=2)
    log_success(f"Tenant API keys saved to {keys_file}")
    return api_keys


# ──────────────────────────────────────────────────────────────────────────────
# Verification
# ──────────────────────────────────────────────────────────────────────────────

def verify_deployment():
    """Verify all components are running correctly."""
    log("Verifying deployment...\n")

    checks = [
        ("Namespaces", "kubectl get ns tenant-a tenant-b tenant-c llm-platform monitoring -o name"),
        ("Cilium", "kubectl get pods -n kube-system -l k8s-app=cilium -o wide"),
        ("LiteLLM", "kubectl get pods -n llm-platform -l app=litellm"),
        ("Mock LLM", "kubectl get pods -n llm-platform -l app=mock-llm"),
        ("DCGM Exporter", "kubectl get pods -n monitoring -l app=dcgm-exporter-simulator"),
        ("Network Policies", "kubectl get cnp -A"),
        ("Resource Quotas", "kubectl get resourcequota -A"),
        ("Limit Ranges", "kubectl get limitrange -A"),
    ]

    if HAS_RICH:
        table = Table(title="Deployment Verification")
        table.add_column("Component", style="cyan")
        table.add_column("Status", style="green")
        table.add_column("Details", style="dim")

    for name, cmd in checks:
        result = run_cmd(cmd, check=False, capture=True)
        status = "✓ OK" if result.returncode == 0 else "✗ FAILED"
        details = result.stdout.strip()[:80] if result.stdout else result.stderr.strip()[:80]

        if HAS_RICH:
            style = "green" if result.returncode == 0 else "red"
            table.add_row(name, f"[{style}]{status}[/{style}]", details)
        else:
            print(f"  {name}: {status} - {details}")

    if HAS_RICH:
        console.print(table)

    # Print access information
    print("\n" + "=" * 60)
    print("ACCESS INFORMATION")
    print("=" * 60)
    print(f"  LiteLLM Proxy:  http://localhost:4000")
    print(f"  LiteLLM UI:     http://localhost:4000/ui")
    print(f"  Grafana:        http://localhost:3000 (admin/admin)")
    print(f"  Prometheus:     http://localhost:9090")
    print(f"  DCGM Metrics:   http://localhost:9400/metrics")
    print("=" * 60)


# ──────────────────────────────────────────────────────────────────────────────
# Cleanup
# ──────────────────────────────────────────────────────────────────────────────

def cleanup():
    """Delete the Kind cluster and clean up all resources."""
    log("Cleaning up...")
    run_cmd(f"kind delete cluster --name {CLUSTER_NAME}", check=False)

    # Remove generated files
    keys_file = PROJECT_ROOT / "configs" / "tenant_keys.json"
    if keys_file.exists():
        keys_file.unlink()

    log_success("Cleanup complete")


# ──────────────────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────────────────

def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    command = sys.argv[1]

    commands = {
        "setup-all": lambda: (
            check_prerequisites(),
            setup_cluster(),
            setup_namespaces(),
            setup_cilium(),
            setup_resource_quotas(),
            setup_litellm(),
            setup_dcgm(),
            setup_monitoring(),
            create_tenant_api_keys(),
            verify_deployment(),
        ),
        "setup-cluster": lambda: (check_prerequisites(), setup_cluster()),
        "setup-namespaces": setup_namespaces,
        "setup-cilium": setup_cilium,
        "setup-quotas": setup_resource_quotas,
        "setup-litellm": setup_litellm,
        "setup-dcgm": setup_dcgm,
        "setup-monitoring": setup_monitoring,
        "create-keys": create_tenant_api_keys,
        "verify": verify_deployment,
        "cleanup": cleanup,
    }

    if command not in commands:
        log_error(f"Unknown command: {command}")
        print(f"Available commands: {', '.join(commands.keys())}")
        sys.exit(1)

    if HAS_RICH:
        console.print(Panel(
            f"[bold]Multi-Tenant LLM Platform[/bold]\n"
            f"Command: [cyan]{command}[/cyan]",
            title="K8s Deploy",
            border_style="blue",
        ))

    commands[command]() if callable(commands[command]) else commands[command]


if __name__ == "__main__":
    main()
