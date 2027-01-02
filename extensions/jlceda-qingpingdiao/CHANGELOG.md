# 更新日志（CHANGELOG）

## 1.2.10 (2027-01-02)

### 静默启动预检、报告示波器级波形交互与 `.cir` 官方生态联动
- **无打扰启动预检（`onStartupFinished: true`）**：嘉立创EDA 启动完成后静默探测本地 `qpd serve-ext` `/health`；若桥接已在线则自动激活报告 ↔ 画布交叉探针轮询（后端低于推荐版本仅温和提示一次），若桥接未启动则 **100% 静默零弹窗打扰**。
- **同步主后端 `v1.2.10` 离线交互体验与生态联动**：
  - 离线 HTML 诊断报告升级为零 CDN 示波器级 Canvas2D 波形图（鼠标锚定缩放、左键拖拽平移、重置视图、双游标 `A/B` 差值测量 `ΔX / 1/|Δt| / ΔY`、一键导出 `.csv`）及真实 `ngspice` EVA 三曲线包络叠加（`Nominal` + `EVA_Worst_Low` + `EVA_Worst_High`）；
  - 全板体检卡片、诊断报告与 `qpd export-cir` 命令支持一键复制/下载独立子电路 `.cir` 网表（自动防范 `.ac` `1M`→`1Meg` 单位陷阱），可直接导入嘉立创官方「NGspice 仿真」联动细看波形。

## 1.2.9 (2027-01-02)

### 画布内 AI/MCU 零终端闭环、报告↔画布双向交叉探针与原生 DRC 实机认证
- **新增 2 项画布内一键闭环菜单（`home` / `sch` / `pcb`）**：
  - **「MCU数字控制整定(C99)」**（`runMcuControlTune` → `/api/mcu-control`）：一键提取当前工程 Buck LC / FOC 功率级，完成真实 `ngspice-47` 瞬态 + Bode 自动整定，弹出离线 HTML+SVG 报告并提供可编译 C99 `pid_cfg.h` / `foc_pi_cfg.h` 一键复制；
  - **「AI目标自动调优」**（`runAiGoalTune` → `/api/ai-tune`）：在弹窗输入自然语言工程目标，有 API Key 时调用 19 工具 AI Agent 在沙箱工程内自主仿真寻优，无 API Key 时自动回退本地确定性 `ngspice` E24 物理求解器，验证通过后可直接一键衔接「一键应用改参并对比」写回当前画布。
- **报告 ↔ 嘉立创EDA 画布交叉探针（Cross-Probe）**：在由 `qpd serve-ext` 打开的离线 HTML 报告中点击器件位号或 SVG 拓扑图中的器件/网络节点，插件自动调用 `eda.sch_SelectControl.doCrossProbeSelect` / `eda.pcb_SelectControl.doCrossProbeSelect` 在画布中实时高亮并选中对应元件或网络。
- **画布改参后原生 `eda.sch_Drc.check` 实时复验盖章**：点击「一键应用改参并对比」（`applyVerifiedEco`）写回参数并等待文档一致后，实时调用 `eda.sch_Drc.check(true, false, true)` 区分致命错误与非致命告警，并将官方 DRC 复验徽章写入改版对比报告（同步要求主后端版本 `>= v1.2.9`）。

## 1.2.8 (2026-12-29)

### 版本同步
- 同步主后端 `v1.2.8`：修复损坏 `.epro2` 写回时的 Windows 临时文件句柄泄漏、`ngspice` 子进程超时处理、MCU 控制器输入校验及优化器零下界 `log10` 域错误，全量测试跃升至 **868 项 / 90% 覆盖率**（并新增 4 块全新开源 `.epro2` 板卡盲测零崩溃通过）。

## 1.2.7 (2026-12-29)

### 版本同步
- 同步主后端 `v1.2.7`：新增 4 层 MCU 硬件/数字控制仿真与软硬协同能力（26+ 国产/主流 MCU 识别、`qpd mcu-pin` ADC/GPIO/掉电反灌仿真、MCU 最小系统自动体检、`qpd mcu-control` 数字 PID/滞环/软启动/FOC 电流环 + 1.5·Ts 延迟 + 全分辨率 PWM 量化 + Bode 闭环自动整定 + C99 头文件导出），MCP 扩展至 19 项工具，全量测试增至 854 项。

## 1.2.6 (2026-12-26)

### 版本同步
- 同步主后端 `v1.2.6`：修复多轨 PDN 寄生电感串联模型（将 PCB 上游馈电电感移入 VRM 支路并叠加局部封装安装电感）、新增 11 款高频国产芯片 Tier-1 行为级宏模型（`RT9013`/`SGM2019`/`XC6206`/`HT7333`/`SY8089`/`SY8113`/`MT3608`/`XL4015`/`GS8552`/`TP1542`/`SGM8552`）、上线 GitHub Pages 在线交互体验展厅（784 项测试 / 89% 覆盖率）。

## 1.2.3 (2026-12-20)

### 版本同步
- 同步主后端 `v1.2.3`（新增 10 家官方渠道多模型实测归档、百炼 JSON 规范化与 `HTTP 429` 限流重试加固）。

## 1.2.2 (2026-12-20)

### `.epro2` 拓扑整改指引卡与零克隆体验同步
- **全板体检报告新增「`.epro2` 拓扑整改指引卡」**：对 `.epro2`/`.epru` 工程检出缺去耦电容、开关节点振铃或致命连线缺陷时，在离线中文报告中自动列出推荐位号、参数、立创 SMT 基础库料号与画布 `Ctrl+F` 高亮定位步骤。
- **同步 `v1.2.2` 版本号与 `qpd demo` 体验指引**。

## 1.2.1 (2026-12-19)

### 零门槛首次启动与文档同步
- **开箱自动配置 `ngspice-47`**：配合 `qingpingdiao v1.2.1` 后端，Windows 用户安装后直接运行 `qpd serve-ext` 即可自动检测并首次下载内置 `ngspice-47`（持久化至 `~/.qingpingdiao/tools/ngspice`，升级后端无需重装）。
- **缺内核提示优化与文档同步**：插件在 `/health` 检测到 `ngspice_ready=false` 时直接引导运行 `qpd setup-ngspice` 或重启 `qpd serve-ext`；同步更新插件安装文档与版本号。

## 1.2.0 (2026-12-18)

### 大板仿真收敛、坐标系精准解析、双电源与多通道运放加固、画布一键改参闭环
- **电源域分区并行热-电结温仿真（`run_partitioned_thermal_audit`）与长表折叠**：大板全板 DC OP 未收敛时自动按电源轨提取独立模拟/功率子电路并 4 线程并行求解，支持正/负电源轨电压自动推断（`8V`、`15V`、`48V`、`5V+`/`5V-`、`-12V`、`VEE_15V`、`AVEE` 等），单轨含非线性器件未收敛时降级为无源/线性模型真实重算并绝不伪造结温；超过 25 颗器件时自动保留全部 `FAIL`/`WARN` 与 Top 20 高温器件并将低功耗 `PASS` 长尾行收起至 `<details>` 折叠块（`XM_POWER_KIT` 385 器件 8/8 轨收敛 `Tj = 92.0°C`、`FOC` 326 器件 7/7 轨收敛 `Tj = 90.3°C`、`HiFi` 200 器件 8/8 轨收敛 `Tj = 85.7°C`）。
- **纯原理图 `.epro2` Y-DOWN 坐标系与旋转镜像修复**：精确追踪图页与符号各自的 `yAxisDirection`，忽略无坐标 `WIRE` 包装对象残留的旧方向标记，修正 Y-DOWN 顺时针旋转与世界 X 镜像；真实开源大板纯原理图引脚匹配率大幅跃升（`HiFi` `16.7% → 100.0%`、`PWM-Fan-Controlx4` `53.9% → 98.7%`、`XM_POWER_KIT` `52.4% → 92.8%`、`FOC` `26.2% → 91.2%`），并准确回填 `.epro2` 图页数量。
- **双电源激励源防冲突 + 多通道运放稳定性全面通过**：正负电源激励源名按 `+ → _P` / `- → _N` 清洗并强去重，彻底消除 `5V+`/`5V-` 重名导致的 ngspice 报错（`XM_POWER_KIT` 全板体检 `1/6 → 6/6 PASS`）；新增 8 脚双运放（`NE5532`/`LM358`）与 14 脚四运放（`RS624`/`TLV2374`）通道宏模型与闭环目标择优，`FOC`（`U10 PM=90.0°`）、`HiFi`（`U8 PM=90.0°`）、`XM_POWER_KIT`（`U25 PM=90.0°`）与 `case2`（`U1 PM=90.1°`）4 套工程 AC 断环稳定性全部 `PASS`。
- **拓扑语义电源轨过滤、分层 PDN 工程建议与 Buck `FB` 防误报**：结合拓扑语义排除运放信号链 `VIN`/`VOUT` 与 `PWRKEY`/`PWR_EN`/`*_DET`/`*_PG` 控制信号误判电源轨；区分 DC-DC Buck `FB` 反馈分压与 MCU ADC 采样节点消除误报；PDN 电容优化建议按容值分层输出合理封装方案（杜绝 `>47µF`/`mF` 配 `0402/0603 MLCC`）。
- **MPN 料号解码补全 + 离线 BOM CSV 增强（`--bom` / `bom_csv_path`）**：新增风华 `FRH`、合金毫欧 `mR`、功率电感 `FTC`/`CMI`、铝电解电容（`TZV`/`YXJ`/`PX`/`KM`/`RC`）解码、0 欧跳线安全处理（`1mΩ`）与接插件/LED 非无源过滤（`FOC` 跳过器件 `9 → 0`）；新增 `enrich_schematic_from_bom_csv` 支持 UTF-16/UTF-8/GB18030 CSV/TSV 离线补全。
- **确定性磁盘 SPICE 仿真缓存（`SimulationCache`）**：基于 `ngspice` 版本、完整网表、外部 `.include`/`.lib` 哈希与仿真参数计算 SHA-256 缓存键，支持原子写入与 LRU 清理（`QPD_SIM_CACHE=0` 可关闭），实测重复分析提速 `4×–5×`。
- **免输路径自动读取当前工程 + 精简菜单 + 「一键应用改参并对比」闭环**：
  - 自动通过 `eda.sys_FileManager.getProjectFile()` 流式上传当前打开工程快照（支持 `Transfer-Encoding: chunked`），并在报告中将 `_snapshots/` 友好展示为「嘉立创EDA当前打开工程（实时快照）」；
  - 精简顶部菜单：移除冗余项，将改版对比直接融入原理图专属 **「一键应用改参并对比」**（`applyVerifiedEco`）——按当前工程名精准匹配已验证 ECO（`?project_name=`），先采改前快照 → 智能双轨 `name`/`Value` + 多图页无损写回画布（支持 `Ctrl+Z` 撤销） → 采改后快照并仅打开 **1 份** 改版前后真实仿真对比报告；
  - 全面打磨 PDN 左右纵轴/图例间距、波特图子图标题与 `0 dB`/`-180°` 标签防遮挡、体检 KPI 卡片与命令折行及中文错误提示。
- **本地桥接可选令牌鉴权（`qpd serve-ext --token`）与架构质量升级**：支持 `--token auto|<secret>` 常量时间鉴权；5 个超大模块拆分为清晰子包；CI 接入 `pytest-cov`（**665 项全绿、覆盖率 87%**）与渐进式 `mypy` 静态类型检查，并完成 19 个测试文件语义化重命名与 `pytest` 隔离。

## 1.1.1 (2026-12-18)

### 安全加固、可观测性与自动化发布
- **本地桥接安全加固（`qpd serve-ext`）**：新增 `Host` 头回环白名单（防范 DNS 重绑定）、`Origin` 来源校验（拦截未授权第三方 `http(s)://` 网页跨域调用，保留嘉立创官方域名与桌面端无 `Origin` / `null` 沙箱请求，取消 `Access-Control-Allow-Origin: *` 泛放行），以及 `project_path` 文件后缀/工程目录白名单（仅允许 `.epro2` / `.epru` / `.eprj3` / `.esch2` 或合法工程目录）。
- **静默降级日志补齐**：为全板体检 SVG 渲染、伴随 PCB 解析与改版对比 SVG 渲染中的异常降级分支补充 `logging.warning`，便于排查问题。
- **自动化发布流水线**：新增 `.github/workflows/release.yml`，推送 `v*` 标签后自动构建 Python 包、打包 `.eext`、创建 GitHub Release，并通过 PyPI Trusted Publisher 发布的任务同步上线。

## 1.1.0 (2026-12-17)

### 正确性红线与后端版本同步
- **杜绝“未收敛却判 PASS”**：热分析在直流工作点未收敛或无有效发热器件时改为返回灰色 `N/A（未收敛 / 无数据）` 状态与 `max_junction_temp_c=None`，不再默认显示 `PASS` 与环境温度。
- **零静默猜值仿真**：移除 `ngspice` 网表生成器与灵敏度分析中对未解析无源阻容感的 `10k / 100n / 10u` 静默兜底，改为显式跳过并记录至 `SimulationResult.skipped_unparsed`。
- **优先读取官方明文参数 + 扩展 MPN 解码**：解析器优先从 `DEVICE` 的 `Value` / `LCSC Part Name` / `Resistance` / `Capacitance` / `Inductance` / `Description` 提取官方明文阻容值，再辅以贴片料号解码（新增华新/天二/风华 `FN`/`CAI`/`TCC`/`HGC` 与铝电解 `HV`/`MA` 等系列）。
- **PyPI 一键安装上线**：后端已正式发布至 PyPI（`pip install qingpingdiao` 或 `uvx --from qingpingdiao qpd serve-ext`），无需再手动 `git clone`。
- **插件前端自动检测后端版本**：调用 `/health` 后自动比对后端版本，若低于 `v1.1.0` 将弹出升级提示；断连提示补充 GitHub 安装指引链接。
- **Windows CI 与架构去重**：CI 新增 `windows-latest` 双平台矩阵与 `extensions` lint；抽取公共 `pipelines.py` 消除 CLI/MCP/桥接重复函数，并在 `rank_sensitivity` 中支持复用基准仿真 `base_sim`。

## 1.0.2 (2026-12-17)

### 真板兼容与性能大幅加固（需同步更新本地后端 `git pull && uv sync`）
- **支持无 PCB 纯原理图 `.epro2` 工程**：画完原理图尚未转 PCB 时，自动回退解析 `.epru` 内 `SCH_PAGE` 页面与符号库，直接支持全板体检与真实仿真。
- **主流贴片阻容感 MPN 料号全量解码**：新增三星 MLCC（`CL`）、风华（`FCC`/`FH`/`CGA`/`FRC`）、国巨（`CC`/`RC`/`RT` 含连字符）、村田（`GRM`）、TDK（`C`）、厚声（`WAF`/`WGF`/`W8F`）及功率电感（`4R7`/`100`）自动解码，并支持 `Value` 留空时自动回退至 `Manufacturer Part` 与 `Device` 标题。
- **嘉立创EDA 动态属性展开**：自动展开 `={Manufacturer Part}` 等动态模板语法，消除报告与拓扑图中的原始占位符。
- **百器件大板 EVA 体检提速 78%**：在 `rank_sensitivity` 与 `board_audit` 中引入目标节点优先排序、最大扰动数上限与单次超时保护（172 器件 BMS 大板开启 EVA 体检从 >123 秒降至 27 秒）。
- **超大板多域热分析回退**：整板直流工作点不收敛时自动隔离数字 IC 回退至模拟/电源子电路重算结温。

## 1.0.1 (2026-12-17)

### 修复与提示
- **支持嘉立创EDA原理图 NC 非连接标识识别（需同步更新本地后端）**：响应社区反馈，配套后端（GitHub `main` `cc0c043`）已新增对 `.esch2` / `.eprj3` 中引脚级 `NO_CONNECT`（`X`）非连接标识 `ATTR`、以及 `NC` / `N.C.` / `DNC` 引脚名与电气类型的识别，彻底消除合法空置引脚被误报为 `FLOATING_PIN` 的问题；同时免除 `NC` / `DNP` / `DNI` 等空贴阻容的 `MISSING_VALUE` 误报，并继续严格拦截未标注的真实致命悬空引脚。
- **插件文档更新**：在 `README.md` 补充官方扩展广场直达链接与已安装用户的一键后端升级命令。

> **升级提示**：本次 NC 识别修复位于本地 Python 解析后端，已安装用户在更新插件后请同步在仓库目录执行 `git pull && uv sync` 并重启 `qpd serve-ext` 即可生效。

## 1.0.0 (2026-12-13)

### 新增与优化
- **正式发布 v1.0.0**：面向嘉立创EDA专业版（V2.2.0+，已真机实测 V4.1.126）的「清平调」AI 电路仿真与全板体检插件正式上线。
- **全场景顶部菜单联动**：在开始页（`home`）、原理图（`sch`）与 PCB（`pcb`）顶部菜单栏统一提供「清平调」专属菜单，一键触发：
  - 一键全板体检（自动识别模拟/电源子模块，执行真实 `ngspice-47` DC/AC/SOA/EVA 仿真与交互式 SVG 拓扑报告）；
  - 多域热/PDN/EMI 分析（85°C 结温评估、多轨 PDN 阻抗对比曲线、开关节点 EMI FFT 频谱）；
  - 环路稳定性波特图（经典 `1GH/1TF` AC 断环注入实测穿越频率 `fc`、相位裕度 `PM` 与增益裕度 `GM`）；
  - 工程改版对比（`qpd diff` 对比改版前后器件、网络、PCB 走线过孔与仿真指标回归）；
  - 打开最新中文报告。
- **真机兼容性强化**：采用标准 `edaEsbuildExportName` IIFE 入口格式，支持 `eda.sys_ClientUrl.request` 与本地安全回环桥接（`127.0.0.1:49630`）双通道参数透传，生成报告后自动在浏览器打开 100% 离线中文报告。
- **元数据与文档完善**：新增 1:1 专属插件 Logo、真机操作功能演示 GIF、5 张实机功能演示截图、完整开源仓库与反馈链接及 MIT 许可证声明。

## 0.9.0 (2026-12-12)

### 初始版本
- 完成嘉立创EDA专业版 `.eext` 插件基础架构、`qpd serve-ext` 本地回环安全桥接服务与纯 Python 无 Node 依赖打包脚本。
