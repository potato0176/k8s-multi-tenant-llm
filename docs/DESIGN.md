# Multi-Tenant LLM Platform - Design Document

## 1. Problem Statement

In a multi-tenant Kubernetes environment serving LLM workloads, organizations need to:

1. **Isolate tenants** at the network, compute, and API layers
2. **Control GPU resource consumption** per tenant
3. **Rate-limit and budget-cap** API access to LLM services
4. **Monitor and correlate** GPU usage (DCGM) with API traffic (LiteLLM)
5. **Alert** when tenants exceed their allocated quotas

This prototype demonstrates a complete solution integrating Cilium, LiteLLM, and DCGM.

## 2. Architecture Design

### 2.1 Isolation Layers

The platform implements defense-in-depth with five isolation layers:

| Layer | Technology | Function |
|-------|-----------|----------|
| Namespace | K8s Namespaces | Logical boundary for all resources |
| Network | Cilium eBPF | L3/L4/L7 traffic isolation and policy |
| Compute | ResourceQuota + LimitRange | CPU/Memory/GPU hard limits |
| API | LiteLLM Proxy | Per-key rate limiting, budgets, model access |
| Observability | Prometheus + DCGM | Per-tenant metrics and alerting |

### 2.2 Traffic Flow

```
Tenant Pod → Cilium L7 Policy Check → LiteLLM Proxy → Model Backend (GPU)
                  ↓                         ↓                  ↓
            Hubble Metrics          Spend/Rate Tracking    DCGM Metrics
                  ↓                         ↓                  ↓
                  └─────── Prometheus ←──────┘──────────────────┘
                                ↓
                            Grafana (Unified Dashboard)
                                ↓
                          Alert Rules (GPU-API Linkage)
```

### 2.3 Compute Quota & API Traffic Linkage

The core innovation is the **linkage** between GPU resource consumption and API traffic:

1. **DCGM Exporter** tags GPU metrics with `tenant` labels
2. **LiteLLM** tracks per-key usage (RPM, TPM, spend) with tenant metadata
3. **Prometheus** collects both metric streams
4. **Alert Rules** detect anomalies:
   - High GPU usage + Low API traffic → Unauthorized GPU access
   - High API traffic + Low GPU usage → Requests bypassing GPU (cached/external)
   - Tenant GPU usage exceeding quota → Resource overcommit

## 3. Component Configuration

### 3.1 Cilium Network Policies

Three policy types are applied per tenant:

1. **Default Deny**: All inter-namespace traffic blocked by default
2. **Cross-Tenant Block**: Explicit deny rules between tenant namespaces
3. **L7 HTTP Policy**: Fine-grained API endpoint access control

Tenant tier determines which LiteLLM endpoints are accessible:

| Endpoint | Basic | Standard | Premium |
|----------|-------|----------|---------|
| `/v1/chat/completions` | ✓ | ✓ | ✓ |
| `/v1/embeddings` | ✗ | ✓ | ✓ |
| `/v1/completions` | ✗ | ✗ | ✓ |
| `/v1/images/generations` | ✗ | ✗ | ✓ |
| `/spend/logs` | ✗ | ✗ | ✓ |
| `/key/info` | ✗ | ✓ | ✓ |
| `/health` | ✓ | ✓ | ✓ |

### 3.2 LiteLLM Configuration

Each tenant receives an API key with:
- **Budget**: Monthly spending cap (USD)
- **RPM**: Requests per minute limit
- **TPM**: Tokens per minute limit
- **Model Access**: Allowed model list
- **Metadata**: Tenant name, tier, GPU quota for correlation

### 3.3 GPU Quota Enforcement

GPU quotas are enforced at multiple levels:

1. **K8s ResourceQuota**: Hard limit on `nvidia.com/gpu` per namespace
2. **DCGM Monitoring**: Real-time GPU utilization tracking with tenant labels
3. **Prometheus Alerts**: Fire when utilization exceeds quota percentage
4. **Grafana Dashboard**: Visual quota vs. actual usage comparison

## 4. Deployment Strategy

### Local Development (Kind)
- 3-node Kind cluster (1 control-plane + 2 workers)
- Simulated DCGM exporter for GPU metrics
- Mock LLM backend for testing without real models

### Production Considerations
- Replace Kind with managed K8s (EKS/GKE/AKS)
- Deploy real NVIDIA GPU Operator + DCGM
- Use PostgreSQL for LiteLLM spend tracking
- Enable Cilium Hubble UI for network visualization
- Configure AlertManager with PagerDuty/Slack integration

## 5. Monitoring & Alerting

### Key Metrics

| Metric | Source | Purpose |
|--------|--------|---------|
| `DCGM_FI_DEV_GPU_UTIL` | DCGM | GPU compute utilization |
| `DCGM_FI_DEV_FB_USED` | DCGM | GPU memory usage |
| `DCGM_FI_DEV_POWER_USAGE` | DCGM | Power consumption |
| `litellm_request_total` | LiteLLM | API request count |
| `litellm_remaining_budget_metric` | LiteLLM | Budget remaining |
| Hubble flow metrics | Cilium | Network traffic patterns |

### Alert Rules

| Alert | Condition | Severity |
|-------|-----------|----------|
| TenantGPUQuotaExceeded | GPU util > quota for 5min | Warning |
| GPUMemoryHigh | Memory > 90% for 5min | Critical |
| GPUTemperatureHigh | Temp > 85°C for 2min | Critical |
| TenantAPIRateLimitHit | 429 responses detected | Warning |
| TenantBudgetLow | Remaining < $10 | Warning |
| GPUAPILinkageAnomaly | High GPU + No API traffic for 10min | Warning |

## 6. Security Considerations

1. **Secrets Management**: LiteLLM master key and API keys stored in K8s Secrets
2. **RBAC**: Tenant namespaces should have dedicated ServiceAccounts
3. **Network Policies**: Zero-trust networking with explicit allow rules
4. **API Authentication**: All LLM access requires valid API key
5. **Audit Trail**: LiteLLM logs all requests with tenant attribution

## 7. Future Enhancements

- **Admission Controller**: Webhook to validate GPU requests against quota
- **Dynamic Scaling**: HPA based on GPU utilization per tenant
- **Cost Allocation**: Map DCGM power metrics to billing per tenant
- **MIG Support**: NVIDIA Multi-Instance GPU for hardware-level isolation
- **Istio Integration**: Service mesh for additional mTLS and traffic management
