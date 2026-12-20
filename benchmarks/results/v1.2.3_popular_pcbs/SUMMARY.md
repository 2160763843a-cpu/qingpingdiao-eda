# 热门开源 `.epro2` PCB 工程全链路实测报告（`v1.2.3`）

本报告记录清平调（`QingPingDiao v1.2.3`）在 **7 个来自 GitHub / 立创生态的热门真实开源嘉立创EDA专业版（`.epro2`）PCB 工程** 上的全链路实机测试结果，覆盖 **无 PCB 纯原理图、智能穿戴指环、四足机器狗、ESP32-S3 语音视觉机器人、4 路 PWM 风扇控制器、STM32H7 音频合成器主板、以及 172 器件 / 1218 铜线 / 387 过孔的 ESP32-S3 智能锂电 UPS/BMS**。

> **开源致谢与版权声明**：本仓库不随仓二次分发第三方开源 `.epro2` 二进制源文件；所有工程均从原作者公开 GitHub 仓库拉取并在本地只读沙箱执行实测，测试代码见 [`tests/test_popular_opensource_pcbs.py`](../../../tests/test_popular_opensource_pcbs.py)。

## 实测总览（7/7 零崩溃 · 引脚匹配率全部 100.0% · 23/24 子模块真实 `ngspice` 仿真成功）

| 开源项目 | 仓库来源 | 工程规模（器件 / 网络 / PCB 铜线 & 过孔） | 引脚匹配率 | 全板主动体检 (`qpd audit`) | 85°C 多物理域热 + PDN (`qpd multidomain`) |
| :--- | :--- | :--- | :---: | :--- | :--- |
| **MindPaw 四足机器狗** | [`ace-trump-tech/MindPaw`](https://github.com/ace-trump-tech/MindPaw) | 34 器件 · 19 网络 · 217 铜线 / 26 过孔 | **100.0%** | 3/3 模块真实仿真 PASS | 85°C 热 `PASS` · 3 轨 PDN 扫描（23.1 KB 离线报告） |
| **NERVA_Ring v2（纯原理图）** | [`NRG24/NERVA_Ring`](https://github.com/NRG24/NERVA_Ring) | 57 器件 · 75 网络 · 无 PCB 纯原理图 | **100.0%** | 6/6 模块真实仿真 · 检出 3 CRITICAL / 5 WARN · 8 张 `.epro2` 指引卡 | 85°C 热 `WARN` · 多轨 PDN 扫描（45.5 KB 离线报告） |
| **NERVA_Ring v2（含 PCB）** | [`NRG24/NERVA_Ring`](https://github.com/NRG24/NERVA_Ring) | 56 器件 · 34 网络 · 631 铜线 / 71 过孔 | **100.0%** | 3/3 模块真实仿真 PASS | 85°C 热 `WARN` · 4 轨 PDN 扫描（36.1 KB 离线报告） |
| **OpenUPS 智能锂电 UPS/BMS** | [`sayhellotojungle/openups`](https://github.com/sayhellotojungle/openups) | **172 器件 · 122 网络 · 1218 铜线 / 387 过孔** | **100.0%** | 5/6 模块真实仿真 PASS | 85°C 热 `WARN` (`R22 85.1°C`) · 4 轨 PDN 扫描（66.3 KB 离线报告） |
| **TinyBot32 语音视觉机器人** | [`ZhaoXingPeng/TinyBot32`](https://github.com/ZhaoXingPeng/TinyBot32) | 52 器件 · 121 网络 · 无 PCB 纯原理图 | **100.0%** | 1/1 模块真实仿真 · 66 张 `.epro2` 指引卡 | 85°C 热 `WARN` (`R_CC1 86.7°C`) · 6 轨 PDN 扫描（41.2 KB 离线报告） |
| **PIANO_H7 STM32H7 音频主板** | [`ScherbakovAl/PIANO_H7`](https://github.com/ScherbakovAl/PIANO_H7) | 70 器件 · 46 网络 · 657 铜线 / 220 过孔 | **100.0%** | 2/2 模块真实仿真 · 2 张 `.epro2` 指引卡 | 85°C 热 `WARN` (`R11 87.5°C`) · 4 轨 PDN 扫描（43.0 KB 离线报告） |
| **HA_PWM_Fan_x4 4路风扇控** | [`YUAXI/HomeAssistant-PWM-Fan-Controlx4`](https://github.com/YUAXI/HomeAssistant-PWM-Fan-Controlx4) | 64 器件 · 43 网络 · 443 铜线 / 205 过孔 | **100.0%** | 3/3 模块真实仿真 PASS | 85°C 热 `WARN` (`R1 85.4°C`) · 4 轨 PDN 扫描（37.0 KB 离线报告） |

## 实测反向发现并当场修复的工程细节

1. **地网变体（`GND_Pattern`）误入 PDN 电源轨扫描**：
   - 在实测 `NERVA_Ring_v2_schematic.epro2` 时，发现其自定义敷铜地网 `GND_Pattern` 被 `discover_power_rails()` 纳入了 PDN 电源轨扫描。
   - **已修复**：在 `src/qingpingdiao/analysis/multidomain/pdn.py` 增加 `_GROUND_LIKE_NET_RE` 语义过滤，自动排除 `GND_Pattern`、`GND_SHIELD`、`AGND_1`、`PGND_SW` 等变体地网与屏蔽地，不再误判为正电源轨；并在 [`tests/test_popular_opensource_pcbs.py`](../../../tests/test_popular_opensource_pcbs.py) 加入永久回归测试。
2. **纯原理图 `.epro2` 引脚匹配与 `.epro2` 拓扑整改指引卡实机验证**：
   - `NERVA_Ring_v2_schematic`（57 器件）与 `TinyBot32`（52 器件）两套无 PCB 块的纯原理图 `.epro2` 工程引脚匹配率均达 **100.0%**，并成功自动产出 `.epro2` 拓扑整改指引卡。

## 一键复现测试

> **干净克隆说明**：7 块第三方开源 `.epro2` 工程因版权归属原作者，**不随本仓库分发**。在干净克隆的机器上直接运行 `pytest` 时，Layer 1（PDN 地网过滤与多轨拓扑回归）会始终执行，Layer 2（7 块真实 `.epro2` 实测）会自动 `skip`。如需完整复现 7 块真实开源大板测试，先运行内置拉取脚本从原作者 GitHub 仓库下载至 `runs/` 即可：

```bash
# 1) （可选）自动从原作者公开 GitHub 仓库拉取 7 块开源 .epro2 工程到 runs/
uv run python scripts/fetch_popular_pcbs.py
# 检查本地就绪状态（不下载）：uv run python scripts/fetch_popular_pcbs.py --check

# 2) 运行 Layer 1 回归 + Layer 2 本地 7 块真实开源大板全量验收
uv run pytest tests/test_popular_opensource_pcbs.py -v
```
