# 清平调 (QingPingDiao) v0.4.2 多厂商大模型兼容性实测报告

- **代码版本**：`v0.4.2`（统一代码版本 + 统一 4 案例工业级基准集 `benchmarks/cases.yaml`）
- **测试时间（UTC）**：`2026-12-07T03:38:49.500553+00:00`
- **实测全通过厂商数（4/4 全通过，同一厂商仅计一次）**：**8 / 8 (100%)**
- **全量案例总通过率**：**32 / 32 (100.0%)**
- **对比 v0.2.0 提升**：修复 B3 拓扑写入命名/物理边界及单边上界指标判定后，Google、Zhipu、MiniMax、StepFun、Xiaomi MiMo、Tencent 混元全部达成 Case 1–4 全绿闭环！

## 多厂商实测兼容矩阵（v0.4.2）

| 厂商 | 模型标识 | Case 1 (LDO+寄生) | Case 2 (Sallen-Key) | Case 3 (MOSFET吸收) | Case 4 (故障拒改) | 通过率 | 平均轮次 | 平均耗时 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| DeepSeek（官方直连） | `deepseek-chat` | **PASS** (10t) | **PASS** (8t) | **PASS** (6t) | **PASS** (4t) | **4/4 (100%)** | 7.0 | 41.8s |
| Google (Gemini) | `ai-studio/gemini-4-hydrogen` | **PASS** (10t) | **PASS** (7t) | **PASS** (8t) | **PASS** (4t) | **4/4 (100%)** | 7.2 | 68.1s |
| Moonshot (Kimi) | `workbuddy/kimi-k3.1-pro` | **PASS** (9t) | **PASS** (8t) | **PASS** (9t) | **PASS** (4t) | **4/4 (100%)** | 7.5 | 106.6s |
| Zhipu (智谱 GLM) | `workbuddy/glm-5.4` | **PASS** (14t) | **PASS** (9t) | **PASS** (13t) | **PASS** (4t) | **4/4 (100%)** | 10.0 | 135.1s |
| MiniMax | `workbuddy/minimax-m4` | **PASS** (12t) | **PASS** (9t) | **PASS** (8t) | **PASS** (4t) | **4/4 (100%)** | 8.2 | 67.6s |
| Xiaomi (MiMo) | `workbuddy/mimo-v2.6-pro` | **PASS** (7t) | **PASS** (7t) | **PASS** (6t) | **PASS** (4t) | **4/4 (100%)** | 6.0 | 93.9s |
| StepFun (阶跃星辰) | `workbuddy/step-5` | **PASS** (10t) | **PASS** (11t) | **PASS** (10t) | **PASS** (4t) | **4/4 (100%)** | 8.8 | 70.9s |
| Tencent (混元) | `workbuddy/hy4std` | **PASS** (11t) | **PASS** (11t) | **PASS** (10t) | **PASS** (4t) | **4/4 (100%)** | 9.0 | 213.0s |

> 注：DeepSeek 使用官方直连端点（`api.deepseek.com`）；其余 7 家经本地 OpenAI 兼容网关路由。测试期间 `qoder/qmodel_38max` 上游渠道持续 180s `ReadTimeout`，故本轮归档 8 家有效在线厂商（历史 `v0.2.0` 9 厂商记录仍完整保留于 `benchmarks/results/v0.2.0/`）。全部 32 份脱敏轨迹已归档于 [`traces/`](traces/)，机读矩阵见 [`matrix.json`](matrix.json)。

## 一键复现命令

```bash
uv run qpd bench --models benchmarks/models.yaml --cases benchmarks/cases.yaml --out runs/bench_repro
```
