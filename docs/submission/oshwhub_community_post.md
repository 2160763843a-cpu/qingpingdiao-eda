# 【开源参赛】清平调 (QingPingDiao) — 给嘉立创EDA补上 AI 原生仿真、百器件大板体检与参数闭环调优引擎

> **参赛赛道：AI Agent 赛道**  
> `#嘉立创EDA AI生态热身赛` `#嘉立创EDA CLI API AI硬件开发工具生态热身赛`

---

## 一、为什么要做「清平调」？

硬件工程师画完原理图和 PCB 后，最怕的往往不是 DRC 报错，而是**“DRC 全绿，打板回来一上电却出问题”**：运放通带振铃、感性开关过冲、40A 满载电流采样超出 3.3V ADC 量程、85°C 环温下器件过热、改了分压电阻却忘了改嵌入式校准系数……

**清平调（QingPingDiao）** 把 **嘉立创EDA专业版真实工程（`.eprj3`/`.esch2`/`.epcb2`/`.epro2`）** 与 **内置 `ngspice-47` 物理仿真引擎** 深度打通，让 AI Agent 真正做到：
- **零预设、零 Mock**：每一条电压、波形、波特图、PDN 曲线与风险排序全部来自真实 `ngspice` 物理计算；
- **能啃 200～400 器件真实大板**：自动屏蔽 STM32/ESP32/INA226 等数字边界芯片，切出独立模拟/电源子电路闭环调优并原生写回 `.epro2`；
- **全中文离线交付**：单文件离线 HTML 报告 + 可悬停/点击高亮网络的交互式 SVG 拓扑图 + C/C++ 固件校准头文件 + 立创 SMT 基础库优先 BOM ECO。

---

## 二、核心实测效果（100% 离线中文报告原图）

1. **334 器件 STM32G4 FOC 驱动板 `.epro2` 一键全板主动体检 + 交互式 SVG 根因拓扑图**  
   *(发布时插入仓库图片 `docs/assets/audit_svg_topology.png`)*
2. **85°C 结温审计 + 6 条电源轨 PDN 阻抗对数叠加曲线 + 开关节点 EMI FFT**  
   *(发布时插入仓库图片 `docs/assets/multirail_pdn_emi.png`)*
3. **经典 `1GH/1TF` SPICE AC 断环开环波特图与相位裕度（`PM = 90.1°`）**  
   *(发布时插入仓库图片 `docs/assets/bode_phase_margin.png`)*
4. **工程改版全维度对比报告 `qpd diff`（通带尖峰 `4.41 dB → 0.25 dB`，降幅 `-94.3%`）**  
   *(发布时插入仓库图片 `docs/assets/epro2_eco_diff.png`)*

---

## 三、11 家主流大模型 × 200–385 器件真实大板实测战绩

我们在 3 块来自立创开源硬件平台的真实复杂 `.epro2` 工程（200 器件 HiFi 功放、334 器件 STM32G4 FOC 驱动板、385 器件 6 层四合一电源）上，对 **11 家唯一大模型厂商**进行了端到端 Agent 闭环压测：
- **10 / 11 家厂商达成 3/3 全绿（90.9%）**：DeepSeek（官方直连）、字节豆包（官方直连）、通义千问、Moonshot Kimi、智谱 GLM、Google Gemini、OpenAI、MiniMax、阶跃星辰、腾讯混元；
- **总通过率 32 / 33（97.0%）**，33 份脱敏轨迹全部公开归档于 `benchmarks/results/v0.9.0/`；
- 全套代码 `pytest` **784 / 784 全部通过**，GitHub Actions Linux CI 持续绿色。

*(发布时插入仓库图片 `docs/assets/multi_vendor_matrix.svg`)*

---

## 四、四种接入方式 & 30 秒一键复现

清平调同时提供 **CLI (`qpd`) + 17 工具 MCP Server (`qpd-mcp`) + 标准 Agent Skill (`SKILL.md`) + 嘉立创EDA专业版 `.eext` 侧边栏插件**：

```bash
# 1. 克隆并安装（自动检查 ngspice 与 JLCEDA Pro 环境）
git clone https://github.com/2160763843a-cpu/qingpingdiao-eda.git
cd qingpingdiao-eda
uv sync --extra dev
uv run qpd doctor

# 2. 零配置一键全板体检（严格只读，输出全中文 HTML + SVG 报告）
uv run qpd audit benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 --html audit.html

# 3. 环路稳定性 AC 断环波特图 + 改版对比
uv run qpd stability benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 --html bode.html

# 4. 启动本地安全桥接，配合嘉立创EDA专业版 .eext 插件菜单一键触发
uv run qpd serve-ext
```

---

## 五、演示视频与开源地址

- **嘉立创EDA 官方扩展广场（一键安装）**：https://jlc-ext.com/item/mxhyc/jlceda-qingpingdiao
- **实操演示视频（B 站）**：https://bili2233.cn/c3elrwy
- **实操演示视频（抖音）**：https://v.douyin.com/qCpf5ML0fcs/
- **GitHub 开源仓库**：https://github.com/2160763843a-cpu/qingpingdiao-eda
- **开源测试工程致谢**：感谢立创开源社区优秀作者的开源贡献——`星火计划-桌面HiFi功放`（CC BY 3.0）、`disnox/AxDr_L`（GPL 3.0，商用禁止）、`XM_POWER_KIT`（CC BY-NC-SA 4.0）。本仓库仅归档脱敏仿真轨迹，不包含任何第三方原工程文件。

欢迎各位评委和硬件极客 Star、试用并提出宝贵建议！
