#!/usr/bin/env python3
"""
Integration Tests for Multi-Tenant LLM Platform (stdin pipe version)

Run with: pytest tests/test_multi_tenant.py -v
"""

import json
import subprocess
import time

import pytest

MASTER_KEY = "sk-master-key-change-in-production"
LITELLM_URL = "http://localhost:4000"


# ── Helpers ──────────────────────────────────────────────────────────────────

def kubectl(cmd):
    r = subprocess.run(f"kubectl {cmd}", shell=True, capture_output=True, text=True)
    return r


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


# ── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def llm_pod():
    pod = get_pod("llm-platform", "app=litellm,component=proxy")
    assert pod, "No running LiteLLM pod found"
    return pod


@pytest.fixture(scope="module")
def tenant_keys(llm_pod):
    configs = {
        "tenant-a": {"budget": 10, "rpm": 5},
        "tenant-b": {"budget": 20, "rpm": 10},
        "tenant-c": {"budget": 5,  "rpm": 3},
    }
    keys = {}
    for tenant, cfg in configs.items():
        result = litellm_call(llm_pod, "POST", "/key/generate", {
            "models": ["test/echo-model"],
            "max_budget": cfg["budget"],
            "budget_duration": "1d",
            "rpm_limit": cfg["rpm"],
            "metadata": {"tenant": tenant},
        })
        assert result.get("status") == 200, f"Failed to create key for {tenant}: {result}"
        keys[tenant] = result["data"]["key"]
    return keys


# ── Test: Namespace Isolation ────────────────────────────────────────────────

class TestNamespaceIsolation:
    def test_tenant_namespaces_exist(self):
        for ns in ["tenant-a", "tenant-b", "tenant-c"]:
            r = kubectl(f"get ns {ns}")
            assert r.returncode == 0, f"Namespace {ns} missing"

    def test_tenant_labels(self):
        for ns in ["tenant-a", "tenant-b", "tenant-c"]:
            r = kubectl(f"get ns {ns} -o jsonpath='{{.metadata.labels.tenant}}'")
            assert ns in r.stdout

    def test_resource_quotas(self):
        for ns in ["tenant-a", "tenant-b", "tenant-c"]:
            r = kubectl(f"get resourcequota -n {ns}")
            assert r.returncode == 0
            assert "compute-quota" in r.stdout

    def test_limit_ranges(self):
        for ns in ["tenant-a", "tenant-b", "tenant-c"]:
            r = kubectl(f"get limitrange -n {ns}")
            assert r.returncode == 0
            assert "default-limits" in r.stdout


# ── Test: Cilium ─────────────────────────────────────────────────────────────

class TestCilium:
    def test_cilium_running(self):
        r = kubectl("get pods -n kube-system -l k8s-app=cilium --no-headers")
        assert r.returncode == 0
        assert "Running" in r.stdout

    def test_network_policies_exist(self):
        for ns in ["tenant-a", "tenant-b", "tenant-c"]:
            r = kubectl(f"get cnp -n {ns} --no-headers")
            assert r.returncode == 0
            assert len([l for l in r.stdout.split("\n") if l.strip()]) >= 1

    def test_l7_policies(self):
        for ns in ["tenant-a", "tenant-b", "tenant-c"]:
            r = kubectl(f"get cnp l7-litellm-access -n {ns}")
            assert r.returncode == 0


# ── Test: LiteLLM ────────────────────────────────────────────────────────────

class TestLiteLLM:
    def test_health(self, llm_pod):
        r = litellm_call(llm_pod, "GET", "/health")
        assert r.get("status") == 200

    def test_key_generation(self, llm_pod):
        r = litellm_call(llm_pod, "POST", "/key/generate", {
            "models": ["test/echo-model"], "max_budget": 1, "rpm_limit": 5,
            "metadata": {"tenant": "pytest-test"},
        })
        assert r.get("status") == 200
        assert "key" in r.get("data", {})

    def test_chat_completion(self, llm_pod, tenant_keys):
        key = tenant_keys["tenant-a"]
        r = litellm_call(llm_pod, "POST", "/v1/chat/completions", {
            "model": "test/echo-model",
            "messages": [{"role": "user", "content": "Hello test"}],
        }, api_key=key)
        assert r.get("status") == 200
        assert "choices" in r.get("data", {})

    def test_invalid_key_rejected(self, llm_pod):
        r = litellm_call(llm_pod, "POST", "/v1/chat/completions", {
            "model": "test/echo-model",
            "messages": [{"role": "user", "content": "fail"}],
        }, api_key="sk-invalid-key")
        assert r.get("status") in (401, 403)

    def test_budget_tracking(self, llm_pod, tenant_keys):
        key = tenant_keys["tenant-a"]
        r = litellm_call(llm_pod, "GET", "/key/info", api_key=key)
        assert r.get("status") == 200


# ── Test: Rate Limiting ──────────────────────────────────────────────────────

class TestRateLimiting:
    def test_rate_limit_enforcement(self, llm_pod):
        # Create key with RPM=2
        r = litellm_call(llm_pod, "POST", "/key/generate", {
            "models": ["test/echo-model"], "max_budget": 1, "rpm_limit": 2,
            "metadata": {"tenant": "ratelimit-pytest"},
        })
        assert r.get("status") == 200
        key = r["data"]["key"]

        statuses = []
        for i in range(6):
            res = litellm_call(llm_pod, "POST", "/v1/chat/completions", {
                "model": "test/echo-model",
                "messages": [{"role": "user", "content": f"rate {i}"}],
            }, api_key=key)
            statuses.append(res.get("status"))

        assert 429 in statuses, f"Expected 429 in: {statuses}"


# ── Test: DCGM ───────────────────────────────────────────────────────────────

class TestDCGM:
    def test_dcgm_pod_running(self):
        r = kubectl("get pods -n monitoring -l app=dcgm-exporter-simulator --no-headers")
        assert "Running" in r.stdout

    def test_gpu_metrics(self):
        pod = get_pod("monitoring", "app=dcgm-exporter-simulator")
        assert pod
        script = "import urllib.request\nprint(urllib.request.urlopen('http://localhost:9400/metrics').read().decode())"
        metrics = run_in_pod(pod, "monitoring", "simulator", script)
        assert "DCGM_FI_DEV_GPU_UTIL" in metrics

    def test_tenant_labels_in_metrics(self):
        pod = get_pod("monitoring", "app=dcgm-exporter-simulator")
        script = "import urllib.request\nprint(urllib.request.urlopen('http://localhost:9400/metrics').read().decode())"
        metrics = run_in_pod(pod, "monitoring", "simulator", script)
        assert 'tenant="tenant-a"' in metrics
        assert 'tenant="tenant-b"' in metrics


# ── Test: Linkage ────────────────────────────────────────────────────────────

class TestComputeAPILinkage:
    def test_gpu_tenant_attribution(self):
        pod = get_pod("monitoring", "app=dcgm-exporter-simulator")
        script = "import urllib.request\nprint(urllib.request.urlopen('http://localhost:9400/metrics').read().decode())"
        metrics = run_in_pod(pod, "monitoring", "simulator", script)
        tenant_lines = [l for l in metrics.split("\n") if "tenant=" in l and "DCGM_FI_DEV_GPU_UTIL" in l]
        assert len(tenant_lines) > 0

    def test_api_requests_tenant_scoped(self, llm_pod, tenant_keys):
        for tenant, key in tenant_keys.items():
            r = litellm_call(llm_pod, "POST", "/v1/chat/completions", {
                "model": "test/echo-model",
                "messages": [{"role": "user", "content": f"linkage from {tenant}"}],
            }, api_key=key)
            assert r.get("status") == 200, f"{tenant} failed: {r}"

    def test_independent_budgets(self, llm_pod, tenant_keys):
        budgets = {}
        for tenant, key in tenant_keys.items():
            r = litellm_call(llm_pod, "GET", "/key/info", api_key=key)
            assert r.get("status") == 200
            info = r.get("data", {})
            if "info" in info:
                info = info["info"]
            budgets[tenant] = info.get("max_budget", 0)
        assert len(set(budgets.values())) > 1, f"Same budgets: {budgets}"