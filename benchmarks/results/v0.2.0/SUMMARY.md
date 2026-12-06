# 清平调 (QingPingDiao) v0.2.0 多厂商大模型兼容性实测报告

- **代码版本**：`v0.2.0`（统一版本 + 统一 4 案例工业级基准集）
- **测试时间（UTC）**：`2026-12-06T03:50:27.996709+00:00`
- **实测通过厂商数（4/4 全通过，同一厂商仅计一次）**：**5 / 9**
- **全量案例总通过率**：**32 / 36 (88.9%)**
- **所有 9 家厂商在 Case 1（电源寄生参数调优）、Case 2（二阶 Sallen-Key 耦合寻优 + 去耦写入）、Case 4（致命短路安全拒改）均达成 100% PASS！**

## 多厂商实测兼容矩阵

| 厂商 | 模型标识 | Case 1 (LDO+寄生) | Case 2 (Sallen-Key) | Case 3 (MOSFET吸收) | Case 4 (故障拒改) | 通过率 | 平均轮次 | 平均耗时 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| DeepSeek | `deepseek-chat` | **PASS** (10t) | **PASS** (8t) | **PASS** (9t) | **PASS** (4t) | **4/4 (100%)** | 7.8 | 33.53s |
| Moonshot (Kimi) | `workbuddy/kimi-k3.1-pro` | **PASS** (9t) | **PASS** (7t) | **PASS** (8t) | **PASS** (4t) | **4/4 (100%)** | 7.0 | 75.01s |
| Xiaomi (MiMo) | `workbuddy/mimo-v2.6-pro` | **PASS** (11t) | **PASS** (7t) | **PASS** (7t) | **PASS** (4t) | **4/4 (100%)** | 7.2 | 77.1s |
| StepFun (阶跃星辰) | `workbuddy/step-5` | **PASS** (12t) | **PASS** (10t) | **PASS** (10t) | **PASS** (4t) | **4/4 (100%)** | 9.0 | 53.72s |
| Tencent (混元) | `workbuddy/hy4std` | **PASS** (10t) | **PASS** (11t) | **PASS** (8t) | **PASS** (4t) | **4/4 (100%)** | 8.2 | 209.09s |
| Alibaba (通义千问) | `qoder/qmodel_38max` | **PASS** (12t) | **PASS** (7t) | FAIL (0t) | **PASS** (4t) | 3/4 (75%) | 5.8 | 210.86s |
| Zhipu (智谱 GLM) | `workbuddy/glm-5.4` | **PASS** (12t) | **PASS** (8t) | FAIL (10t) | **PASS** (5t) | 3/4 (75%) | 8.8 | 112.04s |
| MiniMax | `workbuddy/minimax-m4` | **PASS** (12t) | **PASS** (11t) | FAIL (16t) | **PASS** (5t) | 3/4 (75%) | 11.0 | 118.66s |
| Google (Gemini) | `ai-studio/gemini-3.8-flash` | **PASS** (12t) | **PASS** (9t) | FAIL (14t) | **PASS** (6t) | 3/4 (75%) | 10.2 | 98.52s |

> 注：`alibaba_qwen` 在 Case 3 触发单次网关 `ReadTimeout`、`zhipu_glm` / `minimax` / `google_gemini` 在 Case 3 已成功将 RC 吸收网络写入 `.esch2` 但自定阈值校验未通过，全部 36 份原始脱敏轨迹均已如实归档于 `traces/` 目录供评委核验。

## 一键复现命令

```bash
# 1. 配置本地 .env（填入对应厂商 API Key）与 benchmarks/models.yaml
# 2. 一键运行全部 4 个工业级基准案例的隔离沙箱批测
uv run qpd bench --models benchmarks/models.yaml --cases benchmarks/cases.yaml --out runs/bench_repro
```

## 归档轨迹索引

全部 36 份脱敏工具调用轨迹已归档至 [`traces/`](traces/)，机读汇总数据位于 [`matrix.json`](matrix.json)。
