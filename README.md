# K8s Multi-Tenant LLM Platform with Cilium & LiteLLM

## 🏗️ Architecture Overview

A Kubernetes-based multi-tenant prototype environment integrating **Cilium** (eBPF networking & API gateway), **LiteLLM** (unified LLM proxy), and **DCGM** (GPU monitoring) to achieve **compute quota and API traffic linkage** verification.

```
┌─────────────────────────────────────────────────────────────────────┐
│                        K8s Cluster                                  │
│                                                                     │
│  ┌──────────────┐    ┌──────────────────┐    ┌──────────────────┐  │
│  │  Tenant-A NS │    │   Tenant-B NS    │    │  Tenant-C NS     │  │
│  │              │    │                  │    │                  │  │
│  │  Budget: 100 │    │  Budget: 200     │    │  Budget: 50      │  │
│  │  RPM: 10     │    │  RPM: 20         │    │  RPM: 5          │  │
│  │  GPU: 25%    │    │  GPU: 50%        │    │  GPU: 25%        │  │
│  └──────┬───────┘    └───────┬──────────┘    └───────┬──────────┘  │
│         │                    │                       │              │
│         └────────────┬───────┴───────────────────────┘              │
│                      ▼                                              │
│  ┌──────────────────────────────────────────────────────────────┐   │
│  │              Cilium API Gateway (eBPF)                       │   │
│  │  • L7 Policy Enforcement   • Rate Limiting                  │   │
│  │  • Network Isolation       • Traffic Observability           │   │
│  └──────────────────────────┬───────────────────────────────────┘   │
│                             ▼                                       │
│  ┌──────────────────────────────────────────────────────────────┐   │
│  │              LiteLLM Proxy (API Gateway)                     │   │
│  │  • Per-Tenant API Keys    • Budget Control                   │   │
│  │  • Model Routing          • Rate Limiting (RPM/TPM)          │   │
│  │  • Usage Tracking         • Spend Monitoring                 │   │
│  └──────────────────────────┬───────────────────────────────────┘   │
│                             ▼                                       │
│  ┌─────────────────┐  ┌─────────────────┐  ┌──────────────────┐    │
│  │   vLLM / Ollama │  │   vLLM / Ollama │  │  External LLM    │    │
│  │   (GPU Node 1)  │  │   (GPU Node 2)  │  │  (OpenAI, etc.)  │    │
│  └────────┬────────┘  └────────┬────────┘  └──────────────────┘    │
│           │                    │                                     │
│  ┌────────┴────────────────────┴──────────────────────────────┐     │
│  │          DCGM Exporter (GPU Metrics)                       │     │
│  │  • GPU Utilization    • Memory Usage                       │     │
│  │  • Power Consumption  • Per-Process Tracking               │     │
│  └────────────────────────┬───────────────────────────────────┘     │
│                           ▼                                         │
│  ┌──────────────────────────────────────────────────────────────┐   │
│  │      Prometheus + Grafana (Observability Stack)              │   │
│  │  • DCGM Metrics       • LiteLLM Metrics                    │   │
│  │  • Cilium Hubble      • Custom Alerts                       │   │
│  └──────────────────────────────────────────────────────────────┘   │
│                                                                     │
└─────────────────────────────────────────────────────────────────────┘
```

## 📋 Table of Contents

- [Prerequisites](#prerequisites)
- [Quick Start](#quick-start)
- [Project Structure](#project-structure)
- [Component Details](#component-details)
- [Multi-Tenancy Design](#multi-tenancy-design)
- [Verification & Testing](#verification--testing)
- [API Reference](#api-reference)
- [Cleanup](#cleanup)

## Prerequisites

| Tool | Version | Purpose |
|------|---------|---------|
| Docker Desktop / Rancher Desktop | Latest | Container runtime |
| kubectl | >= 1.28 | K8s CLI |
| Helm | >= 3.12 | Package manager |
| kind / minikube | Latest | Local K8s cluster |
| Python | >= 3.10 | Scripts & testing |
| cilium-cli | >= 0.15 | Cilium management |

### Optional (for GPU testing)
| Tool | Version | Purpose |
|------|---------|---------|
| NVIDIA Driver | >= 535 | GPU support |
| nvidia-container-toolkit | Latest | GPU in containers |
| NVIDIA GPU Operator | Latest | K8s GPU management |

## Quick Start

```bash
# 1. Clone the repository
git clone https://github.com/<your-username>/k8s-multi-tenant-llm.git
cd k8s-multi-tenant-llm

# 2. Install Python dependencies
pip install -r requirements.txt

# 3. Create the cluster and deploy all components
python scripts/deploy.py setup-all

# 4. Verify the deployment
python scripts/deploy.py verify

# 5. Run the multi-tenant demo
python scripts/tenant_demo.py

# 6. Run validation tests
python scripts/validate.py
```

## Project Structure

```
k8s-multi-tenant-llm/
├── README.md                          # This file
├── requirements.txt                   # Python dependencies
├── .gitignore                         # Git ignore rules
├── manifests/
│   ├── base/
│   │   └── cluster-config.yaml        # Kind cluster configuration
│   ├── namespaces/
│   │   └── tenants.yaml               # Tenant namespace definitions
│   ├── cilium/
│   │   ├── cilium-values.yaml         # Cilium Helm values
│   │   ├── network-policies.yaml      # L3/L4 network policies
│   │   └── l7-policies.yaml           # L7 HTTP-aware policies
│   ├── litellm/
│   │   ├── deployment.yaml            # LiteLLM proxy deployment
│   │   ├── configmap.yaml             # LiteLLM configuration
│   │   ├── service.yaml               # LiteLLM service
│   │   └── virtualserver.yaml         # LiteLLM ingress config
│   ├── dcgm/
│   │   ├── dcgm-exporter.yaml         # DCGM GPU metrics exporter
│   │   └── gpu-quota-configmap.yaml   # Per-tenant GPU quota config
│   ├── monitoring/
│   │   ├── prometheus-values.yaml     # Prometheus configuration
│   │   ├── grafana-dashboards.yaml    # Grafana dashboard definitions
│   │   └── alerting-rules.yaml        # Prometheus alerting rules
│   └── quotas/
│       ├── resource-quotas.yaml       # K8s ResourceQuota per tenant
│       └── limit-ranges.yaml          # K8s LimitRange per tenant
├── scripts/
│   ├── deploy.py                      # Main deployment orchestrator
│   ├── tenant_demo.py                 # Multi-tenant demo script
│   └── validate.py                    # Validation & testing script
├── configs/
│   └── litellm_config.yaml            # LiteLLM proxy config file
├── tests/
│   └── test_multi_tenant.py           # Pytest-based integration tests
└── docs/
    └── DESIGN.md                      # Detailed design document
```

## Component Details

### 1. Cilium (eBPF Network & Security)

Cilium provides eBPF-based networking with:
- **Network Isolation**: Each tenant namespace is isolated via `CiliumNetworkPolicy`
- **L7 Policy**: HTTP-aware policies control API access patterns
- **Rate Limiting**: Per-tenant rate limits at the network level
- **Hubble**: Full network observability and flow logging

### 2. LiteLLM (Unified LLM Proxy)

LiteLLM acts as the API gateway for LLM access:
- **Per-Tenant API Keys**: Each tenant gets unique keys with budget limits
- **Rate Limiting**: Configurable RPM (requests per minute) and TPM (tokens per minute)
- **Model Routing**: Route different tenants to different model backends
- **Spend Tracking**: Real-time budget monitoring and enforcement

### 3. DCGM Exporter (GPU Monitoring)

NVIDIA DCGM provides GPU-level observability:
- **GPU Utilization**: Per-GPU and per-process utilization tracking
- **Memory Monitoring**: GPU memory allocation and usage
- **Power & Temperature**: Hardware health metrics
- **Prometheus Integration**: All metrics exposed for alerting

### 4. Monitoring Stack (Prometheus + Grafana)

Unified observability:
- **Prometheus**: Collects metrics from DCGM, LiteLLM, and Cilium
- **Grafana**: Pre-built dashboards for multi-tenant GPU & API monitoring
- **Alerting**: Rules that trigger when tenants exceed quotas

## Multi-Tenancy Design

### Tenant Isolation Layers

| Layer | Mechanism | Purpose |
|-------|-----------|---------|
| **Namespace** | K8s Namespaces | Logical isolation |
| **Network** | Cilium CiliumNetworkPolicy | Traffic isolation |
| **Compute** | ResourceQuota + LimitRange | CPU/Memory/GPU limits |
| **API** | LiteLLM API Keys + Budgets | LLM access control |
| **Observability** | Prometheus labels | Per-tenant metrics |

### Default Tenant Configuration

| Tenant | Namespace | GPU Quota | RPM Limit | Monthly Budget |
|--------|-----------|-----------|-----------|----------------|
| tenant-a | tenant-a | 25% (1 GPU) | 10 | $100 |
| tenant-b | tenant-b | 50% (2 GPU) | 20 | $200 |
| tenant-c | tenant-c | 25% (1 GPU) | 5 | $50 |

## Verification & Testing

### Automated Validation

```bash
# Run all validation checks
python scripts/validate.py

# Checks performed:
# ✅ Namespace isolation verification
# ✅ Cilium network policy enforcement
# ✅ LiteLLM rate limiting validation
# ✅ GPU quota monitoring verification
# ✅ Cross-tenant traffic blocked
# ✅ Budget enforcement testing
```

### Manual Verification

```bash
# Check Cilium status
cilium status
cilium hubble observe --namespace tenant-a

# Check LiteLLM health
curl http://localhost:4000/health

# Check DCGM metrics
curl http://localhost:9400/metrics | grep DCGM

# Check tenant quotas
kubectl describe resourcequota -n tenant-a
kubectl describe resourcequota -n tenant-b
```

## API Reference

### Create Tenant API Key
```bash
curl -X POST http://localhost:4000/key/generate \
  -H "Authorization: Bearer sk-master-key" \
  -H "Content-Type: application/json" \
  -d '{
    "models": ["gpt-3.5-turbo", "ollama/llama2"],
    "max_budget": 100,
    "budget_duration": "30d",
    "max_parallel_requests": 5,
    "tpm_limit": 10000,
    "rpm_limit": 10,
    "metadata": {"tenant": "tenant-a"}
  }'
```

### Query LLM as Tenant
```bash
curl -X POST http://localhost:4000/v1/chat/completions \
  -H "Authorization: Bearer <tenant-api-key>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-3.5-turbo",
    "messages": [{"role": "user", "content": "Hello!"}]
  }'
```

### Check Tenant Spend
```bash
curl http://localhost:4000/key/info \
  -H "Authorization: Bearer <tenant-api-key>"
```

## Cleanup

```bash
# Remove everything
python scripts/deploy.py cleanup

# Or manually
kind delete cluster --name multi-tenant-llm
```

## License

MIT License - See [LICENSE](LICENSE) for details.

## Contributing

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/amazing-feature`)
3. Commit your changes (`git commit -m 'Add amazing feature'`)
4. Push to the branch (`git push origin feature/amazing-feature`)
5. Open a Pull Request
