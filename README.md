# K8s Multi-Tenant LLM Platform

Kubernetes 多租戶 LLM 平台，整合 Cilium eBPF 網路、LiteLLM API Gateway、DCGM GPU 監控。

```
[租戶 Pod] ── Cilium L3/L4/L7 ── LiteLLM Proxy ── LLM Backend ── GPU
                    │                    │                 │
              Hubble 指標          花費/限速追蹤       DCGM Exporter
                    └──────── Prometheus + Grafana ───────┘
```

---

## 環境需求

| 工具 | 安裝指令 | 用途 |
|------|----------|------|
| Docker Desktop | [下載安裝](https://www.docker.com/products/docker-desktop/) | 容器運行（需啟用 WSL2 後端） |
| kubectl | `winget install Kubernetes.kubectl` | K8s CLI |
| Helm | `winget install Helm.Helm` | 套件管理 |
| Kind | `winget install Kubernetes.kind` | 本地 K8s 叢集 |
| Python 3.11+ | [下載安裝](https://www.python.org/downloads/) | 腳本與測試 |

安裝 Python 依賴：

```powershell
pip install rich pytest requests pyyaml
```

> **⚠️ Windows 注意事項**
> - Docker Desktop 必須使用 **WSL2 後端**（Windows Home 不支援 Hyper-V）
> - 專案路徑**不能包含中文**，Kind 無法處理非 ASCII 路徑
> - 推薦路徑：`D:\work_shop\k8s-multi-tenant-llm`

---

## 快速開始

### 1. 取得專案

```powershell
git clone https://github.com/<your-username>/k8s-multi-tenant-llm.git
cd k8s-multi-tenant-llm
```

### 2. 一鍵部署

```powershell
python scripts/deploy.py setup-all
```

此命令依序執行：建立 Kind 叢集 → 建立命名空間 → 安裝 Cilium → 套用資源配額 → 部署 LiteLLM（含 PostgreSQL）→ 部署 DCGM Exporter → 部署監控堆疊

### 3. 確認 Pod 狀態

```powershell
kubectl get pods -A
```

預期結果（所有 Pod 為 Running）：

```
llm-platform   litellm-db-xxx          1/1   Running
llm-platform   litellm-proxy-xxx       1/1   Running
llm-platform   litellm-proxy-xxx       1/1   Running
llm-platform   mock-llm-service-xxx    1/1   Running
monitoring     dcgm-exporter-sim-xxx   1/1   Running
kube-system    cilium-xxx              1/1   Running
```

### 4. 執行 Demo

```powershell
python scripts/tenant_demo.py
```

Demo 會自動執行 8 項驗證：API Key 生成、LLM 請求、限速測試、預算追蹤、GPU 指標、隔離驗證、資源配額、網路策略。

### 5. 執行測試

```powershell
python scripts/validate.py
python -m pytest tests/test_multi_tenant.py -v
```

預期結果：19 項測試全部通過。

---

## 專案結構

```
k8s-multi-tenant-llm/
├── manifests/
│   ├── base/           cluster-config.yaml（Kind 叢集配置）
│   ├── namespaces/     tenants.yaml（租戶命名空間）
│   ├── cilium/         cilium-values.yaml, network-policies.yaml, l7-policies.yaml
│   ├── litellm/        deployment.yaml, configmap.yaml, service.yaml
│   ├── dcgm/           dcgm-exporter.yaml, gpu-quota-configmap.yaml
│   ├── monitoring/     prometheus-values.yaml, grafana-dashboards.yaml
│   └── quotas/         resource-quotas.yaml, limit-ranges.yaml
├── scripts/
│   ├── deploy.py           部署編排器
│   ├── tenant_demo.py      多租戶 Demo（stdin pipe 版）
│   └── validate.py         驗證腳本
├── tests/
│   └── test_multi_tenant.py    Pytest 整合測試（19 項）
├── configs/
│   ├── litellm_config.yaml     LiteLLM 配置
│   └── tenant_keys.json        生成的租戶金鑰
└── docs/
    └── DESIGN.md               設計文件
```

---

## 租戶配置

| 租戶 | 層級 | GPU 配額 | RPM 限制 | 月預算 | API 權限 |
|------|------|----------|----------|--------|----------|
| tenant-a | 標準版 | 25% | 10 | $100 | 對話、嵌入 |
| tenant-b | 進階版 | 50% | 20 | $200 | 對話、嵌入、圖像、花費日誌 |
| tenant-c | 基本版 | 25% | 5 | $50 | 僅對話 |

---

## 手動操作指南

> **重要：** 在 Windows + Kind + WSL2 環境下，`port-forward` 無法正常運作。所有 API 操作請使用 `kubectl exec` stdin pipe 方式。

### 查看 LiteLLM 健康狀態

```powershell
echo "import urllib.request; print(urllib.request.urlopen('http://localhost:4000/health').read().decode())" | kubectl exec -i -n llm-platform deploy/litellm-proxy -c litellm -- python -u
```

### 手動產生 API Key

```powershell
echo "import urllib.request,json; req=urllib.request.Request('http://localhost:4000/key/generate',headers={'Authorization':'Bearer sk-master-key-change-in-production','Content-Type':'application/json'},data=json.dumps({'models':['test/echo-model'],'max_budget':100,'rpm_limit':10,'metadata':{'tenant':'tenant-x'}}).encode()); print(urllib.request.urlopen(req).read().decode())" | kubectl exec -i -n llm-platform deploy/litellm-proxy -c litellm -- python -u
```

### 查看資源配額

```powershell
kubectl describe resourcequota compute-quota -n tenant-a
kubectl describe resourcequota compute-quota -n tenant-b
kubectl describe resourcequota compute-quota -n tenant-c
```

### 查看網路策略

```powershell
kubectl get cnp -A
```

### 查看 GPU 指標

```powershell
echo "import urllib.request; print(urllib.request.urlopen('http://localhost:9400/metrics').read().decode())" | kubectl exec -i -n monitoring deploy/dcgm-exporter-simulator -c simulator -- python -u
```

---

## Windows 已知問題與解法

| 問題 | 原因 | 解法 |
|------|------|------|
| Kind 建立叢集失敗 | 路徑含中文字元 | 專案放在純英文路徑 |
| `port-forward` 回傳空白 | Kind + WSL2 網路限制 | 改用 `kubectl exec -i` stdin pipe |
| `kubectl cp` 失敗 | Windows 反斜線路徑不支援 | 改用 stdin pipe 傳送腳本 |
| PowerShell 引號錯誤 | 嵌套引號被 PowerShell 破壞 | 用 Python `subprocess(input=...)` |
| Cilium 安裝失敗 | Helm 參數已棄用 | 移除 `proxy.prometheus`，改 `kubeProxyReplacement: "true"` |
| LiteLLM CrashLoop | 需要 PostgreSQL | 加入 PostgreSQL 16 Sidecar 部署 |

---

## 清除環境

```powershell
# 刪除整個叢集
kind delete cluster --name multi-tenant-llm

# 或透過腳本
python scripts/deploy.py cleanup
```

---

## 測試結果

```
tests/test_multi_tenant.py::TestNamespaceIsolation::test_tenant_namespaces_exist    PASSED
tests/test_multi_tenant.py::TestNamespaceIsolation::test_tenant_labels              PASSED
tests/test_multi_tenant.py::TestNamespaceIsolation::test_resource_quotas            PASSED
tests/test_multi_tenant.py::TestNamespaceIsolation::test_limit_ranges               PASSED
tests/test_multi_tenant.py::TestCilium::test_cilium_running                         PASSED
tests/test_multi_tenant.py::TestCilium::test_network_policies_exist                 PASSED
tests/test_multi_tenant.py::TestCilium::test_l7_policies                            PASSED
tests/test_multi_tenant.py::TestLiteLLM::test_health                                PASSED
tests/test_multi_tenant.py::TestLiteLLM::test_key_generation                        PASSED
tests/test_multi_tenant.py::TestLiteLLM::test_chat_completion                       PASSED
tests/test_multi_tenant.py::TestLiteLLM::test_invalid_key_rejected                  PASSED
tests/test_multi_tenant.py::TestLiteLLM::test_budget_tracking                       PASSED
tests/test_multi_tenant.py::TestRateLimiting::test_rate_limit_enforcement           PASSED
tests/test_multi_tenant.py::TestDCGM::test_dcgm_pod_running                         PASSED
tests/test_multi_tenant.py::TestDCGM::test_gpu_metrics                              PASSED
tests/test_multi_tenant.py::TestDCGM::test_tenant_labels_in_metrics                 PASSED
tests/test_multi_tenant.py::TestComputeAPILinkage::test_gpu_tenant_attribution      PASSED
tests/test_multi_tenant.py::TestComputeAPILinkage::test_api_requests_tenant_scoped  PASSED
tests/test_multi_tenant.py::TestComputeAPILinkage::test_independent_budgets         PASSED

========================= 19 passed in 32.12s =========================
```

## License

MIT