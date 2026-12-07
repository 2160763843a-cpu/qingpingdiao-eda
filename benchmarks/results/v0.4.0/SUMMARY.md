# 清平调 v0.4.0 Pro 旗舰复杂压测集实测报告（Case 6～9）

- **测试版本**：`v0.4.0`（28～40 器件 + 2/4 层已布线 `.epcb2` + 真机 `BREATH-555`）
- **接入通道**：DeepSeek 官方直连 API（`https://api.deepseek.com/v1`，模型 `deepseek-chat`）
- **通过率**：**4 / 4（100.0% PASS）**

| 案例 ID | 接入通道 | 模型 | 结果 | 轮次 | 耗时 | 脱敏轨迹 |
| :--- | :--- | :--- | :---: | :---: | :---: | :--- |
| `case6_buck_pdn_4layer` | 官方直连 | `deepseek-chat` | **PASS** | 11 | 43.72s | `traces/deepseek__case6_buck_pdn_4layer.trace.json` |
| `case7_bridge_ina_adc` | 官方直连 | `deepseek-chat` | **PASS** | 7 | 64.12s | `traces/deepseek__case7_bridge_ina_adc.trace.json` |
| `case8_hbridge_motor_drv` | 官方直连 | `deepseek-chat` | **PASS** | 7 | 89.99s | `traces/deepseek__case8_hbridge_motor_drv.trace.json` |
| `case9_breath555_real_board` | 官方直连 | `deepseek-chat` | **PASS** | 9 | 39.45s | `traces/deepseek__case9_breath555_real_board.trace.json` |
