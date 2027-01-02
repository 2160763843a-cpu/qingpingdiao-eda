# 清平调（QingPingDiao）嘉立创EDA专业版插件

本扩展为 **嘉立创EDA专业版（JLCEDA Pro）** 顶部菜单栏新增 **「清平调」** 专属菜单，通过本机回环安全桥接（`http://127.0.0.1:49630`）调用清平调真实 `ngspice-47` 物理仿真与多域分析引擎，并在浏览器中自动打开 100% 离线中文交互式分析报告（零预设、零 Mock）。

---

## 一、功能演示 GIF（嘉立创EDA真机实操）

> 展示从嘉立创EDA专业版顶部菜单点击 **「清平调 → 一键全板体检」**、自动触发本地真实 `ngspice-47` 仿真、生成离线中文体检报告，到在 **交互式 SVG 根因拓扑图** 中悬停查器件参数、点击网络标签高亮整条连线的完整流程：

![清平调嘉立创EDA真机功能演示GIF](./images/demo.gif)

- **完整高清实操演示视频（3 分 48 秒 · 中文配音 + 字幕）**：
  - B 站（Bilibili）：https://b23.tv/tFArPND
  - 抖音（Douyin）：https://v.douyin.com/NoD0SKisdw4/

---

## 二、核心功能演示截图

### 1. 嘉立创EDA专业版顶部「清平调」原生菜单
导入扩展后，在开始页、原理图与 PCB 编辑器顶部菜单栏直接出现 **「清平调」** 菜单，自动读取当前已打开工程（无需手动输入路径），提供全板体检、多域热/PDN/EMI 分析、环路稳定性波特图，以及原理图画布专属的 **「一键应用改参并对比」**（写回参数并自动弹出改版前后仿真对比报告）：

![嘉立创EDA专业版顶部清平调菜单](./images/menu_demo.png)

### 2. 一键全板主动体检 + 交互式 SVG 根因拓扑图
自动识别全板模拟与电源子模块，执行真实 DC/AC/SOA/EVA 仿真并按风险排序，支持鼠标悬停器件查参数、点击网络高亮整条连线：

![一键全板主动体检与交互式SVG拓扑图](./images/audit_demo.png)

### 3. 多域热-电结温（85°C）+ 多轨 PDN 阻抗 + 开关节点 EMI 频谱
自动评估 85°C 极限环境温度下器件结温 Tj、扫描全板电源轨 PDN 阻抗曲线 Z(f) 并对开关节点执行 FFT 频谱分析：

![多域热分析、多轨PDN阻抗与EMI频谱](./images/multidomain_demo.png)

### 4. 经典 `1GH/1TF` AC 断环环路稳定性波特图
在不破坏直流工作点的前提下自动识别运放/LDO 反馈环路，输出开环幅频/相频波特图、穿越频率 fc、相位裕度（PM）与增益裕度（GM）：

![AC断环环路稳定性波特图](./images/bode_demo.png)

### 5. 工程改版全维度对比报告（`qpd diff`）
对比改版前后两份 `.epro2` / `.eprj3` / `.esch2` 工程的器件变更、网络拓扑差异、PCB 走线过孔统计与真实仿真指标回归：

![工程改版全维度对比报告](./images/diff_demo.png)

---

## 三、菜单功能一览

| 菜单项 | 说明 | 对应本地桥接接口 |
| --- | --- | --- |
| **一键全板体检** | 自动读取当前打开工程，扫描模拟/电源/MCU 最小系统执行真实 DC/AC/SOA/EVA 仿真并在浏览器打开中文体检报告（支持报告点击位号/网络直接联动高亮嘉立创画布） | `POST /api/upload-project` + `POST /api/audit` + `POST /api/cross-probe` |
| **多域热/PDN/EMI分析** | 自动读取当前打开工程，按电源域分区计算结温 Tj、全轨 PDN 阻抗 Z(f) 与开关节点 EMI 频谱 | `POST /api/upload-project` + `POST /api/multidomain` |
| **环路稳定性波特图** | 自动识别运放/LDO 反馈环路并计算开环波特图、相位裕度（PM）与增益裕度（GM） | `POST /api/upload-project` + `POST /api/stability` |
| **MCU数字控制整定(C99)** | 自动提取工程 Buck / FOC 采样功率级，运行真实 `ngspice-47` 瞬态 + Bode 联合自动整定并一键复制 C99 `pid_cfg.h` / `foc_pi_cfg.h` | `POST /api/upload-project` + `POST /api/mcu-control` |
| **AI目标自动调优** | 编辑器内直接输入中文调优目标（零终端切换），调用 AI Agent 或本地物理寻优引擎生成已验证 E24 改参提案并直接联动写回画布 | `POST /api/upload-project` + `POST /api/ai-tune` |
| **一键应用改参并对比**（原理图专属） | 读取经真实 `ngspice` 验证 PASS 的改参提案，确认后先采集改前快照、无损回写原理图（支持 `Ctrl+Z` 撤销）、自动运行嘉立创原生 `eda.sch_Drc.check` 校验，并弹出改版前后真实仿真对比报告 | `GET /api/latest-eco` + `POST /api/diff` |

---

## 四、安装与使用步骤

### 1. 在嘉立创EDA专业版中启用插件
1. 在嘉立创EDA专业版（v2.2.0 及以上，已实测 v4.1.126）**扩展广场**直接搜索 **「清平调」** 安装并启用（官方扩展页：https://jlc-ext.com/item/mxhyc/jlceda-qingpingdiao ），或在「扩展管理器 → 导入」中选择最新 `jlceda-qingpingdiao-*.eext`。
2. 在插件配置中确保勾选 **「允许外部交互」** 与 **「显示在顶部菜单」**。

### 2. 安装并启动清平调本地安全桥接服务

**方式一：PyPI 一键安装（推荐，无需克隆仓库）**
```bash
pip install qingpingdiao
qpd serve-ext              # Windows 首次启动若缺 ngspice 将自动下载配置内置 ngspice-47
# 或免安装直接运行（需 uv）：
uvx --from qingpingdiao qpd serve-ext
```
PyPI 主页：https://pypi.org/project/qingpingdiao/

> Linux/macOS 请先安装系统 `ngspice`（`sudo apt install ngspice` / `brew install ngspice`）；也可随时手动执行 `qpd setup-ngspice`。

**方式二：从 GitHub 源码运行**
```bash
git clone https://github.com/2160763843a-cpu/qingpingdiao-eda.git
cd qingpingdiao-eda
uv sync
uv run qpd serve-ext
```

服务默认仅监听本机回环地址 `http://127.0.0.1:49630`（不对外网暴露），所有仿真与报告均在本地离线执行。如需启用额外令牌保护，可运行 `qpd serve-ext --token auto`（或 `--token <自定义令牌>`），插件前端将自动弹窗提示输入终端打印的访问令牌并自动缓存。启动后即可在嘉立创EDA专业版顶部点击 **「清平调」** 菜单一键运行分析、查看中文交互报告或一键应用已验证改参。

> **已安装用户升级后端至 v1.2.10**：
> ```bash
> pip install -U qingpingdiao
> qpd serve-ext
> ```
