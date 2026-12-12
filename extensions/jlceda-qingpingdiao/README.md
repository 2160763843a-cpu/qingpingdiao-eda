# 清平调（QingPingDiao）嘉立创EDA专业版插件

本扩展为 **嘉立创EDA专业版（JLCEDA Pro）** 顶部菜单栏新增 **「清平调」** 专属菜单，通过本机回环安全桥接（`http://127.0.0.1:49630`）调用清平调真实 `ngspice` 仿真与多域分析引擎，并在编辑器内置窗口中直接展示中文 HTML 交互报告。

## 菜单功能一览

| 菜单项 | 说明 | 对应本地桥接接口 |
| --- | --- | --- |
| **一键全板体检** | 自动扫描原理图模拟/电源子模块，执行真实 DC/AC/SOA/EVA 仿真并生成中文体检报告 | `POST /api/audit` |
| **多域热/PDN/EMI分析** | 计算器件结温 $T_j$、全电源轨 PDN 阻抗 $Z(f)$ 与开关节点 EMI 频谱 | `POST /api/multidomain` |
| **环路稳定性波特图** | 自动识别运放/LDO 反馈环路并计算开环波特图、相位裕度（PM）与增益裕度（GM） | `POST /api/stability` |
| **工程改版对比** | 对比改版前后两份 `.eprj3`/`.epro2`/`.esch2` 的器件、网络、PCB 及仿真指标变化 | `POST /api/diff` |
| **打开最新中文报告** | 快速重新打开最近一次生成的离线中文 HTML 报告 | `GET /api/latest-report` |

## 安装与使用步骤

### 1. 打包 `.eext` 扩展包（无需安装 Node.js）

在项目根目录执行纯 Python 打包脚本：

```bash
python extensions/jlceda-qingpingdiao/build_eext.py
```

默认输出路径：`extensions/jlceda-qingpingdiao/dist/jlceda-qingpingdiao-0.9.0.eext`。

### 2. 在嘉立创EDA专业版中导入插件

1. 打开 **嘉立创EDA专业版**（v2.2.0 及以上）。
2. 进入顶部菜单 **设置 → 扩展管理器 → 导入扩展**。
3. 选择刚刚生成的 `jlceda-qingpingdiao-0.9.0.eext` 并启用插件。
4. 在原理图或 PCB 编辑器顶部菜单栏即可看到 **「清平调」** 菜单。

### 3. 启动清平调本地安全桥接服务

在终端中运行：

```bash
qpd serve-ext
```

服务默认仅监听本机回环地址 `http://127.0.0.1:49630`（不对外网暴露），所有报告文件严格限定在报告目录内访问。启动后即可在嘉立创EDA专业版中点击 **「清平调」** 菜单一键分析并查看中文报告。
