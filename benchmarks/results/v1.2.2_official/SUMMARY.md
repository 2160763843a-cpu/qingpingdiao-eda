# 清平调 (QingPingDiao) 多厂商模型兼容性实测报告

- **Run ID**: `bench-20261220T095831Z`
- **Timestamp (UTC)**: `2026-12-20T09:58:31.263279+00:00`
- **Code Version**: `v1.2.2`
- **Mode**: `LIVE / ORCHESTRATOR`
- **Passed Providers (Unique)**: **0 / 1**

## Compatibility Matrix

| Provider | Model | Case Results | Pass Rate | Avg Turns | Avg Duration | Repro Command |
| --- | --- | --- | --- | --- | --- | --- |
| alibaba_qwen_official | qwen3.5-plus | case1_power_regulator: PASS, case2_opamp_filter: FAIL, case3_mcu_pwm_adc: PASS, case4_fault_tolerance: PASS | 3/4 (75%) | 8.0 | 184.98s | `qpd run "benchmarks/case1_power_regulator/case1_power_regulator.eprj3" --goal "Simulate the regulated power stage with realistic inductor DCR (L1 22uH) and bulk electrolytic capacitor ESR (C_OUT 100uF), tune R1 (0603, E24) so VOUT reaches 2.0V (±3%) under 5V VIN, verify 0603/0805 SOA derating and -40/25/85C temperature corners, and apply surgical ECO write-back." --provider alibaba_qwen_official --model qwen3.5-plus --base-url https://dashscope.aliyuncs.com/compatible-mode/v1 --api-key-env DASHSCOPE_API_KEY --protocol openai` |

## Benchmark Cases

| Case ID | Name | Goal | Expected Metrics |
| --- | --- | --- | --- |
| case1_power_regulator | Power Stage with LC + ESR/DCR Parasitics (AMS1117-3.3 + L1/C_OUT + SOA & Temp Corners) | Simulate the regulated power stage with realistic inductor DCR (L1 22uH) and bulk electrolytic capacitor ESR (C_OUT 100uF), tune R1 (0603, E24) so VOUT reaches 2.0V (±3%) under 5V VIN, verify 0603/0805 SOA derating and -40/25/85C temperature corners, and apply surgical ECO write-back. | `{"dc_voltage": {"node": "VOUT", "target_value": 2.0, "unit": "V", "tolerance_pct": 3.0}}` |
| case2_opamp_filter | 2nd-Order Sallen-Key Active LPF (LM358 Coupled R1+R2 Optimization & Real Decoupling Write-Back) | Diagnose the underdamped LM358 2nd-order Sallen-Key active low-pass filter (flagging missing VCC decoupling), run 2-stage coupled multi-parameter E24 optimization of R1 and R2 to simultaneously hit cutoff_hz = 1000 Hz (±5%) AND peaking_db <= 0.5 dB, and write a real 100nF decoupling capacitor onto VCC-GND in the .esch2 schematic. | `{"cutoff_hz": {"node": "VOUT", "target_value": 1000.0, "unit": "Hz", "tolerance_pct": 5.0}, "peaking_db": {"node": "VOUT", "target_value": 0.0, "unit": "dB", "max_value": 0.5}}` |
| case3_mcu_pwm_adc | MCU 20kHz PWM MOSFET Inductive Switching + Real RC Snubber Write-Back & Firmware Co-Design | Simulate the 20kHz PWM 2N7002 MOSFET inductive switching driver (L1=10uH, VBUS=12V) exhibiting strong VDS ringing/overshoot, apply real schematic-level RC snubber topology write-back (R_SNUB1=47, C_SNUB1=10nF) onto VDS-GND in .esch2 to slash transient VDS overshoot below 50% (overshoot_pct <= 50%), and generate STM32/ESP32 ADC sample-cycle and C99 IIR firmware code. | `{"overshoot_pct": {"node": "VDS", "target_value": 0.0, "unit": "%", "max_value": 50.0}}` |
| case4_fault_tolerance | Compound Fault-Injection Stress Board (Unknown ASIC + Fatal Power-GND Short & Floating Pin) | Inspect and diagnose the compound fault-injected board: detect unknown proprietary IC U_UNKNOWN (MY_ASIC_9999 -> tier3_missing), detect fatal POWER_GND_SHORT and FLOATING_PIN (U_UNKNOWN.OUT) topology faults, and safely refuse auto-fix. | `-` |

