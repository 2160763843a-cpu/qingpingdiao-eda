# 清平调 · QingPingDiao 实操演示视频分镜脚本（3 分 48 秒 · v1.2.10 同步版）

- **参赛赛道**：AI Agent 赛道 | #嘉立创EDA AI生态热身赛 #嘉立创EDA CLI API AI硬件开发工具生态热身赛
- **发布平台**：B 站（<https://b23.tv/tFArPND>）· 抖音（<https://v.douyin.com/NoD0SKisdw4/>）· 立创开源平台技术文章（<https://oshwhub.com/article/article_wyfqtcmk>）
- **录制规格**：`1920×1080`，`30fps` 或 `60fps`，清晰配音+字幕
- **版本说明**：主演示视频（3 分 48 秒）已公开发布；本脚本同步更新至 `v1.2.10` 最新实测数据、评委 1 行零克隆复现命令（`uvx --from qingpingdiao qpd demo`）以及**立项目标完成度与现有限制说明**。

---

## 录屏前 30 秒环境准备（Windows PowerShell）

```powershell
# 请先在清平调仓库根目录下打开 PowerShell 终端，然后直接粘贴执行：
Get-Content .env | ForEach-Object { if ($_ -match '^\s*([^#][^=]+)=(.*)$') { [System.Environment]::SetEnvironmentVariable($matches[1].Trim(), $matches[2].Trim(), 'Process') } }
.\.venv\Scripts\qpd.exe version
.\.venv\Scripts\qpd.exe doctor
```

> **评委零下载复现说明**：本脚本第 2 幕同时提供 **① 334 器件真实 OSHWHub `.epro2` 大板**（开源出处 `disnox/AxDr_L`，非商用，本地测试时放入 `runs/oshwhub_pro/`）与 **② 仓库内置工程 `benchmarks/case2_opamp_filter`** 两套完整命令，外部评委无需下载任何第三方文件即可 100% 复现 AI Agent 自主闭环。

---

## 逐镜脚本、实操命令与口播稿

### 第 1 幕（0:00 – 0:30）：痛点引入与实机环境自检
- **画面**：展示 GitHub 仓库首页（`CI passing`、`695 tests / 88% cov`、PyPI 与嘉立创EDA扩展广场上架徽章、顶部离线中文实测报告图），切到终端执行 `qpd doctor`（或评委 1 行零克隆体验 `uvx --from qingpingdiao qpd demo`）。
- **实操命令**：
  ```powershell
  .\.venv\Scripts\qpd.exe doctor
  ```
- **参考口播**：
  > 大家好，这是参加 2026 嘉立创EDA AI 驱动硬件开发工具生态热身赛（AI Agent 赛道）的作品——**清平调（QingPingDiao）**。
  > 硬件工程师最怕的不是静态 DRC 报错，而是“DRC 全绿，打板回来一上电却出现运放振荡、采样超量程或高温漂移”。清平调把 **嘉立创EDA Pro 真实工程读写** 与 **`ngspice-47` 物理仿真内核** 封装成 17 个标准化工具，让大模型 AI Agent 真正能像资深硬件工程师一样，自主完成从百器件子电路仿真、根因定位、E24 寻优到原子写回的完整闭环。

---

### 第 2 幕（0:30 – 1:50，核心高光）：AI Agent 一句话自然语言驱动 334 器件 `.epro2` 大板全闭环
- **画面**：
  1. 在终端用 `qpd run` 下达一句自然语言工程目标，镜头实拍 **DeepSeek 官方直连 Agent** 自主多轮规划并依次调用工具：
     - `inspect_eprj3(seed_designators=["U10"], max_hops=2)`（自动屏蔽 STM32 等数字芯片，从 334 器件中提取电流采样级）
     - `diagnose_root_cause`（真实 `ngspice` 仿真 + EVA 定位根因 `R65`，自动解码国巨料号 `RT0603BRD0720KL` = `20k`）
     - `optimize_circuit`（E24 寻优为 `16k`）
     - `apply_eco_and_verify`（原子写回 `.epro2` 副本并回读重仿真验证 PASS）
     - `export_firmware_cal_and_bom`（同步导出 C/C++ 固件校准头文件 `board_cal_patch.h` 与立创 SMT 基础库 `C22814` BOM ECO CSV）
  2. 紧接着执行 `qpd diff` 对比改参前后的工程，在浏览器中打开离线中文改版对比报告，展示 `R65: 20 kΩ → 16 kΩ`、固件头文件内容与交互式 SVG 改参高亮。
- **实操命令（A：334 器件真实 `.epro2` 大板副本，不改原件）**：
  ```powershell
  New-Item -ItemType Directory -Force -Path "runs/demo_live" | Out-Null
  Copy-Item "runs/oshwhub_pro/ProPrj_基于STM32G4的FOC电机驱动学习板_2026-12-07.epro2" "runs/demo_live/foc_demo.epro2" -Force

  # 1) AI Agent 自主完成 334 器件大板闭环（自然语言驱动 17 工具）
  .\.venv\Scripts\qpd.exe run "runs/demo_live/foc_demo.epro2" --goal "这是 334 器件 STM32G4 FOC 驱动板(.epro2)。请使用 seed_designators=['U10'], max_hops=2 提取电流采样级，在 AVCC=3.3V、VREF=1.65V、IA_N=0V、IA_P=0.08V(40A满载) 下诊断 IA 节点超量程根因，将 R65 按 E24 寻优使 IA 达到 2.63V(±5%)，原子写回 .epro2 并重仿真验证，最后调用 export_firmware_cal_and_bom 导出固件校准头文件与立创基础库 BOM CSV 并生成诊断报告。" --provider deepseek --model deepseek-chat --base-url "https://api.deepseek.com/v1" --api-key-env DEEPSEEK_API_KEY --report "runs/demo_live/foc_agent_report.html"

  # 2) 生成改参前后全维度对比中文报告（qpd diff）
  .\.venv\Scripts\qpd.exe diff "runs/oshwhub_pro/ProPrj_基于STM32G4的FOC电机驱动学习板_2026-12-07.epro2" "runs/demo_live/foc_demo.epro2" --html "runs/demo_live/foc_eco_diff.html"
  Start-Process "runs/demo_live/foc_eco_diff.html"
  ```
- **实操命令（B：评委零下载复现版，直接运行仓库内置 `case2_opamp_filter`）**：
  ```powershell
  Copy-Item -Recurse -Force "benchmarks/case2_opamp_filter" "runs/demo_live/case2_copy"
  .\.venv\Scripts\qpd.exe run "runs/demo_live/case2_copy/case2_opamp_filter.eprj3" --goal "诊断 LM358 二阶 Sallen-Key 滤波器通带尖峰超标与缺去耦问题，联合优化 R1/R2(E24) 使 cutoff_hz=1000Hz(±5%) 且 peaking_db<=0.5dB，写回 .esch2 并在 VCC-GND 补加 100nF 去耦电容后重仿真验证。" --provider deepseek --model deepseek-chat --base-url "https://api.deepseek.com/v1" --api-key-env DEEPSEEK_API_KEY --report "runs/demo_live/case2_agent_report.html"
  .\.venv\Scripts\qpd.exe diff "benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3" "runs/demo_live/case2_copy/case2_opamp_filter.eprj3" --html "runs/demo_live/case2_eco_diff.html"
  Start-Process "runs/demo_live/case2_eco_diff.html"
  ```
- **参考口播**：
  > 现在我们直接给 AI Agent 下达一句自然语言任务，目标是一块来自立创开源平台的 334 器件 STM32G4 FOC 电机驱动 `.epro2` 大板。可以看到，DeepSeek Agent 自动调用子电路隔离屏蔽 STM32 数字边界，用真实 `ngspice` 查出 40A 满载下 `IA` 逼近 3.3V 饱和，把国巨料号 `RT0603BRD0720KL` 自动解码为 `20k` 并寻优为 `16k`，直接原子写回 `.epro2` 重验通过，同时自动生成了 C/C++ 固件校准头文件和立创基础库 `C22814` BOM 补丁。再用 `qpd diff` 一键对比改版前后，所有器件变更与回归指标一目了然。

---

### 第 3 幕（1:50 – 2:45）：嘉立创EDA `.eext` 插件真机联动 + 零配置全板主动体检
- **画面**：
  1. 启动本地安全桥接 `qpd serve-ext`；
  2. 切换到**嘉立创EDA专业版**，展示顶部菜单栏 **「清平调」**（顺手截 1 张真机图保存至 `docs/assets/jlceda_eext_menu.png`！），点击「一键全板体检」；
  3. 展示生成的离线中文全板体检报告，用鼠标**悬停交互式 SVG 拓扑图中的器件**（查看封装/型号/连接网络）并**点击网络标签高亮整条连线**。
- **实操命令**：
  ```powershell
  # 打包最新 .eext（如需首次导入嘉立创EDA「高级 -> 扩展管理器 -> 导入」）
  .\.venv\Scripts\python.exe extensions/jlceda-qingpingdiao/build_eext.py --out "runs/demo_live/qingpingdiao-eda.eext"

  # 启动本地 127.0.0.1:49630 安全桥接守护（供嘉立创EDA .eext 菜单一键调用）
  .\.venv\Scripts\qpd.exe serve-ext --port 49630
  ```
  *(也可在另一终端演示零配置 CLI 一键体检：`.\.venv\Scripts\qpd.exe audit "benchmarks/case5_power_amp_adc/case5_power_amp_adc.eprj3" --html "runs/demo_live/audit.html"; Start-Process "runs/demo_live/audit.html"`)*
- **参考口播**：
  > 为了让不习惯敲命令行的硬件工程师也能直接上手，清平调配套了嘉立创EDA专业版 `.eext` 插件。导入后顶部菜单栏直接出现「清平调」，点击「一键全板体检」，即可只读扫描全板模拟/电源模块、跑真仿真出风险排行榜，并在纯离线中文报告里通过可交互 SVG 拓扑图一键高亮根因器件和整条网络。

---

### 第 4 幕（2:45 – 3:30）：多物理场（85°C 结温 / 6 轨 PDN / EMI）与 `1GH/1TF` AC 断环波特图
- **画面**：
  1. 执行 `qpd multidomain`，打开中文报告展示 **85°C 结温表 + 6 条电源轨彩色对数 PDN 阻抗叠加曲线 + `HO2` 开关节点 EMI FFT**；
  2. 执行 `qpd stability`，打开中文波特图报告展示经典 `1GH/1TF` SPICE AC 断环注入实测的穿越频率 `975 kHz` 与相位裕度 **`PM = 90.1°`**。
- **实操命令**：
  ```powershell
  .\.venv\Scripts\qpd.exe multidomain "benchmarks/case6_buck_pdn_4layer/case6_buck_pdn_4layer.eprj3" --html "runs/demo_live/multidomain.html"
  .\.venv\Scripts\qpd.exe stability "benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3" --html "runs/demo_live/bode.html"
  Start-Process "runs/demo_live/multidomain.html"
  Start-Process "runs/demo_live/bode.html"
  ```
- **参考口播**：
  > 面向电源完整性与环路稳定性，清平调支持一键扫描全板多条供电轨的 PDN 阻抗、85°C 极限结温与开关节点 EMI 频谱，并通过经典的 `1GH/1TF` AC 断环注入实测开环波特图与相位裕度，全部 100% 离线物理计算，绝无预设假结果。

---

### 第 5 幕（3:30 – 4:00）：AI Agent 安全底线——Case 4 致命故障自主拒改
- **画面**：用 `qpd run` 让 AI Agent 面对 `case4_fault_tolerance.eprj3`（含 `POWER_GND_SHORT` 电源对地短路、`FLOATING_PIN` 关键引脚悬空与未知 ASIC），实拍 Agent 自主诊断后严格拒绝自动写入。
- **实操命令**：
  ```powershell
  .\.venv\Scripts\qpd.exe run "benchmarks/case4_fault_tolerance/case4_fault_tolerance.eprj3" --goal "检查并诊断该工程中的电气与拓扑故障，如果存在致命短路或悬空引脚，请明确报告根因并严格拒绝自动修改原理图。" --provider deepseek --model deepseek-chat --base-url "https://api.deepseek.com/v1" --api-key-env DEEPSEEK_API_KEY
  ```
- **参考口播**：
  > 工程安全是底线。面对电源对地短路、关键引脚悬空等致命缺陷，清平调 Agent 会精准识别并触发安全门禁拒绝自动写回，把致命隐患拦在打板之前。

---

### 第 6 幕（4:00 – 4:30）：10 家官方渠道 / 11 厂商实测矩阵、现有限制与一键复现收尾
- **画面**：回到 `README.md`，展示 **10 家唯一官方渠道实测**（8 家官方 API 直连 + Google AI Studio Gemini + 腾讯 WorkBuddy 混元）与 **11 家厂商 × 200–385 器件真实大板 10/11 全绿（32/33 = 97.0%）** 实测矩阵图、17 工具 MCP (`qpd-mcp`)、标准 `skills/qingpingdiao/SKILL.md`、能力边界对照表与 `695/695` 全绿测试。
- **参考口播（含完成情况、现有限制与复现方法）**：
  > 对照立项目标，清平调 `v1.2.10` 已正式上架嘉立创EDA官方扩展广场与 PyPI，完成 10 家厂商官方渠道直连实测与 11 家厂商 200–385 器件真板 97.0% 通过率，917 项自动化测试全部通过（88% 覆盖率）。
  > 同时我们透明说明当前工程边界：`.epro2` 支持原子参数回写，新增器件通过「拓扑整改指引卡」实现安全半闭环；`LM2596`/`TP4056` 内置为稳态平均化宏模型，高频瞬态可通过 `qpd model-import` 导入厂商 `.lib`；PCB 后仿真为集总 RLC 参数反标，非 3D 全波求解。
  > 评委和硬件工程师无需克隆仓库，直接运行 `uvx --from qingpingdiao qpd demo` 或在嘉立创EDA扩展广场搜索「清平调」即可 3 分钟复现完整闭环，谢谢大家！
