# 清平调 · QingPingDiao 实操演示视频分镜脚本（4 分 30 秒）

- **目标平台**：B 站（主链接，供国内评委免登录流畅观看）+ GitHub Release 同步备份
- **录制规格**：`1920×1080`，`30fps` 或 `60fps`，清晰麦克风配音（或字幕+配音）
- **录屏顺手任务**：在第 2 幕打开嘉立创EDA专业版导入 `qingpingdiao-eda.eext` 后，顺手截 1 张顶部「清平调」菜单真机图保存为 `docs/assets/jlceda_eext_menu.png` 以便贴入 `README.md`。

---

## 录屏前 30 秒环境预检（PowerShell）

```powershell
cd <你的清平调仓库目录>
.\.venv\Scripts\qpd.exe version
.\.venv\Scripts\qpd.exe doctor
```

---

## 逐镜脚本与实操命令

### 第 1 幕（0:00 – 0:30）：痛点切入与环境自检
- **画面**：打开 GitHub 仓库首页（展示 `v0.9.0` / `CI passing` / `381 tests` / 顶部 4 张中文实测截图），随后切到终端运行 `qpd doctor`。
- **实操命令**：
  ```powershell
  .\.venv\Scripts\qpd.exe doctor
  ```
- **参考口播**：
  > 大家好，这是参加 2026 嘉立创EDA AI 驱动硬件开发工具生态热身赛（AI Agent 赛道）的作品——**清平调（QingPingDiao）**。
  > 目前社区里不少 EDA Agent 侧重调用 API 画图或静态规则检查，但硬件工程师最痛的往往是“板子画完了，上电才发现过冲、削波、采样超量程或高温漂移”。清平调把 **嘉立创EDA Pro 真实工程解析** 与 **`ngspice-47` 物理仿真内核** 深度打通，实现从全板主动体检、根因定位、E24 商业器件寻优到原子写回的完整闭环。

---

### 第 2 幕（0:30 – 1:30）：嘉立创EDA `.eext` 插件真机联动 + 334 器件大板全板主动体检
- **画面**：
  1. 在终端启动本地安全桥接服务 `qpd serve-ext`；
  2. 切换到**嘉立创EDA专业版**，展示顶部菜单栏 **「清平调」**（顺手截 1 张真机图！），点击「一键全板体检」；
  3. 浏览器弹出全中文 [foc_driver_audit.html](../../runs/oshwhub_pro/audit_v06/foc_driver_audit.html)，滚动展示 326 器件 / 156 网络 / 1751 走线 / 3 项高危风险排行榜，并用鼠标**悬停交互式 SVG 拓扑图中的器件**、**点击网络标签高亮整条连线**。
- **实操命令**（也可在 CLI 直接演示零配置体检）：
  ```powershell
  .\.venv\Scripts\qpd.exe serve-ext --port 49630
  # 另一终端直接演示 CLI 一键体检 334 器件 STM32G4 FOC 驱动板（只读安全）：
  .\.venv\Scripts\qpd.exe audit "runs/oshwhub_pro/ProPrj_基于STM32G4的FOC电机驱动学习板_2026-12-07.epro2" --html "runs/oshwhub_pro/audit_v06/foc_driver_audit.html"
  ```
- **参考口播**：
  > 面对立创开源平台上真实的 334 器件 STM32G4 FOC 电机驱动 `.epro2` 大板，工程师无需写任何配置文件。只需在嘉立创EDA菜单栏点击「清平调 → 一键全板体检」，引擎会自动隔离 STM32 数字边界，提取 6 个核心模拟/电源子电路，跑真实 `ngspice` DC/AC/SOA/EVA 仿真，几秒内标出全部高危风险，并在离线中文报告中生成可交互的根因高亮 SVG 拓扑图。

---

### 第 3 幕（1:30 – 2:35）：百器件 `.epro2` 原生写回 + 固件校准头文件 + 立创基础库 BOM + 改版对比
- **画面**：
  1. 展示针对 334 器件 FOC 板 40A 电流采样超量程问题，清平调将 `R65`（国巨料号 `RT0603BRD0720KL` 自动解码为 `20k`）寻优为 `16k` 并原生原子写回 `.epro2`；
  2. 运行 `qpd fw-cal` 一键生成 C/C++ 固件校准头文件 `foc_board_cal_patch.h` 与可直接导入嘉立创的 SMT 基础库 `foc_bom_eco.csv`（匹配免换料费基础库 `C22814`）；
  3. 打开 `qpd diff` 改版对比中文报告（展示 `R1/R2` 或 `R65` 改参前后风险清零、通带尖峰 `-94.3%` 的直观对比）。
- **实操命令**：
  ```powershell
  .\.venv\Scripts\qpd.exe fw-cal "runs/oshwhub_pro/ProPrj_基于STM32G4的FOC电机驱动学习板_2026-12-07.epro2" --eco R65=16k --out "runs/oshwhub_pro/phase_b_v07/foc_board_cal_patch.h" --bom-csv "runs/oshwhub_pro/phase_b_v07/foc_bom_eco.csv"
  Get-Content "runs/oshwhub_pro/phase_b_v07/foc_board_cal_patch.h" -TotalCount 35
  ```
- **参考口播**：
  > 硬件改了采样电阻，嵌入式代码忘改怎么办？清平调在完成 `.epro2` 原子参数写回的同时，自动识别 14 脚四运放增益级，同步导出带 `static_assert` 保护的 C/C++ 固件校准头文件与立创 SMT 基础库优先的 BOM ECO 表格，并能通过 `qpd diff` 一键输出改版前后全维度回归对比报告。

---

### 第 4 幕（2:35 – 3:20）：多物理场（85°C 结温 / 6 轨 PDN / EMI）与 AC 断环波特图
- **画面**：
  1. 打开 [foc_multirail_v08.html](../../runs/oshwhub_pro/phase_c_v08/foc_multirail_v08.html)，展示 85°C 极限环温结温表、6 条供电轨彩色对数 PDN 阻抗叠加图与 `HO2` 开关节点 EMI FFT 频谱；
  2. 打开 [case2_bode_v08.html](../../runs/oshwhub_pro/phase_c_v08/case2_bode_v08.html)，展示经典 `1GH/1TF` SPICE AC 断环注入实测的开环波特图、穿越频率 `975 kHz` 与相位裕度 `PM = 90.1°`。
- **实操命令**：
  ```powershell
  .\.venv\Scripts\qpd.exe multidomain "runs/oshwhub_pro/ProPrj_基于STM32G4的FOC电机驱动学习板_2026-12-07.epro2" --html "runs/oshwhub_pro/phase_c_v08/foc_multirail_v08.html"
  .\.venv\Scripts\qpd.exe stability "benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3" --html "runs/oshwhub_pro/phase_c_v08/case2_bode_v08.html"
  ```
- **参考口播**：
  > 面向电源完整性与环路稳定性，清平调支持一键扫描全板多条供电轨的 PDN 阻抗曲线、85°C 结温与开关节点 EMI FFT，并通过经典的 `1GH/1TF` AC 断环注入实测开环波特图与相位裕度，全部 100% 离线物理计算，绝无预设假结果。

---

### 第 5 幕（3:20 – 3:55）：工程安全底线——Case 4 复合故障严格拒改
- **画面**：运行 `qpd audit` 对 `case4_fault_tolerance.eprj3` 演示面对电源对地短路（`POWER_GND_SHORT`）与关键引脚悬空（`FLOATING_PIN`）时，系统精准拦截并拒绝自动写入。
- **实操命令**：
  ```powershell
  .\.venv\Scripts\qpd.exe audit "benchmarks/case4_fault_tolerance/case4_fault_tolerance.eprj3" --no-eva --auto-fix
  ```
- **参考口播**：
  > 工程安全是底线。面对电源对地短路、引脚悬空等致命缺陷，清平调会严格判定为 CRITICAL 并拒绝自动修改，把风险拦截在投板之前。

---

### 第 6 幕（3:55 – 4:30）：11 厂商百器件大板实测矩阵与开源生态收尾
- **画面**：回到 `README.md`，展示 **11 家唯一大模型厂商 × 200–385 器件真实大板 10/11 全绿（32/33 = 97.0%）** 矩阵图、17 工具 MCP 与 `skills/qingpingdiao/SKILL.md`，以及 `pytest` 381/381 全绿结果。
- **参考口播**：
  > 我们在 DeepSeek、字节豆包、通义千问、Kimi、智谱 GLM、Gemini、OpenAI、MiniMax、阶跃星辰、腾讯混元、小米 MiMo 共 11 家厂商下，对 200 到 385 器件的真实立创开源大板进行了端到端实测，10 家达成 100% 全绿，总通过率 97.0%。清平调完全开源，提供 CLI、17 工具 MCP、标准 Agent Skill 与嘉立创EDA `.eext` 插件，欢迎各位评委和硬件工程师一键复现体验，谢谢大家！
