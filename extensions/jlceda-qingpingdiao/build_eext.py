"""纯 Python 打包脚本：将嘉立创EDA专业版插件目录打包为 `.eext` 压缩包。

无需本机安装 Node.js / TypeScript 编译器，即可直接生成包含 `extension.json`
与编译后入口 `dist/index.js` 的可导入 `.eext` 文件。
"""
from __future__ import annotations

import argparse
import json
import zipfile
from pathlib import Path
from typing import Any

_REQUIRED_MANIFEST_FIELDS = (
    "name",
    "uuid",
    "displayName",
    "version",
    "entry",
    "headerMenus",
)

_BUNDLED_INDEX_JS = r"""var edaEsbuildExportName = (() => {
'use strict';

const BRIDGE_BASE_URL = 'http://127.0.0.1:49630';
const MIN_BACKEND_VERSION = '1.1.0';
const REPO_GUIDE_URL = 'https://github.com/2160763843a-cpu/qingpingdiao-eda';

function isVersionOlder(current, minimum) {
  const parse = (v) => String(v || '0.0.0').replace(/^v/i, '').split('.').map((n) => parseInt(n, 10) || 0);
  const a = parse(current);
  const b = parse(minimum);
  for (let i = 0; i < 3; i += 1) {
    if ((a[i] || 0) < (b[i] || 0)) return true;
    if ((a[i] || 0) > (b[i] || 0)) return false;
  }
  return false;
}

function showToast(message, level = 'info', durationSec = 4) {
  if (typeof eda !== 'undefined' && eda && eda.sys_Message && eda.sys_Message.showToastMessage) {
    eda.sys_Message.showToastMessage(message, level, durationSec);
  }
}

async function promptInput(title, promptText, defaultValue = '') {
  if (typeof eda !== 'undefined' && eda && eda.sys_Dialog && eda.sys_Dialog.showInputDialog) {
    return await new Promise((resolve) => {
      let settled = false;
      const done = (val) => {
        if (!settled) {
          settled = true;
          resolve(val && String(val).trim().length > 0 ? String(val).trim() : null);
        }
      };
      const maybePromise = eda.sys_Dialog.showInputDialog(
        promptText,
        '',
        title,
        'text',
        defaultValue,
        {},
        (val) => done(val)
      );
      if (maybePromise && typeof maybePromise.then === 'function') {
        maybePromise.then(done).catch(() => done(null));
      }
    });
  }
  if (typeof window !== 'undefined' && typeof window.prompt === 'function') {
    const val = window.prompt(`${title}\n${promptText}`, defaultValue);
    return val && val.trim().length > 0 ? val.trim() : null;
  }
  return null;
}

async function requestBridge(endpoint, method = 'GET', payload) {
  let url = `${BRIDGE_BASE_URL}${endpoint}`;
  if (payload && typeof payload === 'object') {
    const qs = Object.entries(payload)
      .filter(([, v]) => v !== null && v !== undefined && typeof v !== 'object')
      .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
      .join('&');
    if (qs) {
      url += (url.includes('?') ? '&' : '?') + qs;
    }
  }
  const bodyStr = payload ? JSON.stringify(payload) : undefined;

  if (typeof fetch === 'function') {
    try {
      const resp = await fetch(url, {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: method === 'POST' ? bodyStr : undefined,
      });
      const data = await resp.json();
      if (!resp.ok && data.ok !== false) {
        data.ok = false;
        data.error = data.error || `本地桥接服务返回 HTTP ${resp.status}`;
      }
      return data;
    } catch {
      // 回退到嘉立创EDA官方请求接口
    }
  }

  if (typeof eda !== 'undefined' && eda && eda.sys_ClientUrl && eda.sys_ClientUrl.request) {
    const resp = await eda.sys_ClientUrl.request(
      url,
      method,
      method === 'POST' ? bodyStr : undefined,
      { headers: { 'Content-Type': 'application/json' } }
    );
    if (resp && typeof resp.json === 'function') {
      return await resp.json();
    }
    if (resp && typeof resp.text === 'function') {
      return JSON.parse(await resp.text());
    }
  }

  throw new Error('当前环境不支持 HTTP 请求接口');
}

async function ensureBridgeReady() {
  try {
    const health = await requestBridge('/health', 'GET');
    if (!health.ok) {
      showToast('清平调本地桥接状态异常，请检查 qpd serve-ext 终端日志。', 'error', 5);
      return false;
    }
    if (health.version && isVersionOlder(health.version, MIN_BACKEND_VERSION)) {
      showToast(
        `检测到本地后端版本 v${health.version} 低于推荐版本 v${MIN_BACKEND_VERSION}，请运行 pip install -U qingpingdiao（或 git pull && uv sync）并重启 qpd serve-ext。`,
        'warn',
        7
      );
    }
    if (health.ngspice_ready === false) {
      showToast('已连接清平调服务，但未检测到 ngspice，请先运行 qpd doctor。', 'warn', 5);
    }
    return true;
  } catch {
    showToast(
      `未连接到清平调本地桥接服务（127.0.0.1:49630）。请先在终端运行：pip install qingpingdiao && qpd serve-ext（详见 ${REPO_GUIDE_URL}）`,
      'error',
      8
    );
    return false;
  }
}

async function resolveCurrentProjectPath(promptTitle) {
  let detected = '';
  try {
    if (typeof eda !== 'undefined' && eda && eda.dmt_Project && eda.dmt_Project.getCurrentProjectInfo) {
      const info = await eda.dmt_Project.getCurrentProjectInfo();
      detected = String((info && (info.projectPath || info.filePath || info.path)) || '').trim();
    }
  } catch {
    detected = '';
  }
  if (detected) {
    return detected;
  }
  return await promptInput(
    promptTitle,
    '请输入本地工程文件路径（支持 .eprj3 / .epro2 / .esch2）：',
    ''
  );
}

async function openReportView(reportUrl, title) {
  const fullUrl = reportUrl.startsWith('http') ? reportUrl : `${BRIDGE_BASE_URL}${reportUrl}`;
  if (typeof window !== 'undefined' && typeof window.open === 'function') {
    try {
      window.open(fullUrl, '_blank');
    } catch {
      // 忽略弹窗拦截，桥接端已自动调用系统浏览器打开
    }
  }
  showToast(`${title}已生成并在浏览器打开：${fullUrl}`, 'success', 5);
}

function activate() {
  showToast('清平调 AI 电路仿真插件已就绪', 'info', 2);
}

async function runBoardAudit() {
  if (!(await ensureBridgeReady())) return;
  const projectPath = await resolveCurrentProjectPath('清平调 · 一键全板体检');
  if (!projectPath) {
    showToast('已取消全板体检', 'info', 2);
    return;
  }
  showToast('正在执行清平调全板真实 ngspice 体检，请稍候...', 'info', 4);
  try {
    const res = await requestBridge('/api/audit', 'POST', {
      project_path: projectPath,
      max_modules: 6,
      run_eva: true,
      open_in_browser: true,
    });
    if (!res.ok || !res.report_url) {
      showToast(`全板体检失败：${res.error || '未知错误'}`, 'error', 6);
      return;
    }
    await openReportView(res.report_url, '全板体检中文报告');
  } catch (err) {
    showToast(`全板体检请求异常：${String(err)}`, 'error', 6);
  }
}

async function runMultidomainAnalysis() {
  if (!(await ensureBridgeReady())) return;
  const projectPath = await resolveCurrentProjectPath('清平调 · 多域热/PDN/EMI分析');
  if (!projectPath) {
    showToast('已取消多域分析', 'info', 2);
    return;
  }
  showToast('正在运行结温热分析、多轨 PDN 与 EMI 频谱分析...', 'info', 4);
  try {
    const res = await requestBridge('/api/multidomain', 'POST', {
      project_path: projectPath,
      ambient_temp_c: 85.0,
      target_z_ohm: 0.5,
      open_in_browser: true,
    });
    if (!res.ok || !res.report_url) {
      showToast(`多域分析失败：${res.error || '未知错误'}`, 'error', 6);
      return;
    }
    await openReportView(res.report_url, '多域热/PDN/EMI中文报告');
  } catch (err) {
    showToast(`多域分析请求异常：${String(err)}`, 'error', 6);
  }
}

async function runStabilityAnalysis() {
  if (!(await ensureBridgeReady())) return;
  const projectPath = await resolveCurrentProjectPath('清平调 · 环路稳定性波特图');
  if (!projectPath) {
    showToast('已取消环路稳定性分析', 'info', 2);
    return;
  }
  showToast('正在计算开环波特图、相位裕度与增益裕度...', 'info', 4);
  try {
    const res = await requestBridge('/api/stability', 'POST', {
      project_path: projectPath,
      target_ic: null,
      open_in_browser: true,
    });
    if (!res.report_url) {
      showToast(`环路稳定性分析失败：${res.error || '未检测到闭环运放/LDO'}`, 'error', 6);
      return;
    }
    await openReportView(res.report_url, '环路稳定性波特图报告');
  } catch (err) {
    showToast(`环路稳定性请求异常：${String(err)}`, 'error', 6);
  }
}

async function runProjectDiff() {
  if (!(await ensureBridgeReady())) return;
  const beforePath = await promptInput(
    '清平调 · 工程改版对比（改版前）',
    '请输入改版前工程路径（.eprj3 / .epro2 / .esch2）：',
    ''
  );
  if (!beforePath) {
    showToast('已取消工程改版对比', 'info', 2);
    return;
  }
  const afterPath = await resolveCurrentProjectPath('清平调 · 工程改版对比（改版后）');
  if (!afterPath) {
    showToast('已取消工程改版对比', 'info', 2);
    return;
  }
  showToast('正在对比改版前后器件、网络拓扑与真实仿真指标...', 'info', 4);
  try {
    const res = await requestBridge('/api/diff', 'POST', {
      before_path: beforePath,
      after_path: afterPath,
      run_sim: true,
      open_in_browser: true,
    });
    if (!res.ok || !res.report_url) {
      showToast(`工程改版对比失败：${res.error || '未知错误'}`, 'error', 6);
      return;
    }
    await openReportView(res.report_url, '工程改版对比中文报告');
  } catch (err) {
    showToast(`工程改版对比请求异常：${String(err)}`, 'error', 6);
  }
}

async function openLatestReport() {
  if (!(await ensureBridgeReady())) return;
  try {
    const res = await requestBridge('/api/latest-report', 'GET');
    if (!res.ok || !res.report_url) {
      showToast(res.error || '尚无已生成的中文分析报告，请先运行任意分析。', 'warn', 4);
      return;
    }
    await openReportView(res.report_url, '最新清平调中文报告');
  } catch (err) {
    showToast(`获取最新报告失败：${String(err)}`, 'error', 5);
  }
}

const _qpdExports = {
  activate,
  runBoardAudit,
  runMultidomainAnalysis,
  runStabilityAnalysis,
  runProjectDiff,
  openLatestReport,
};
if (typeof exports === 'object' && exports !== null) {
  Object.assign(exports, _qpdExports);
}
return _qpdExports;
})();
"""


def validate_manifest(manifest: dict[str, Any]) -> None:
    """校验 extension.json 清单字段完整性。"""
    missing = [key for key in _REQUIRED_MANIFEST_FIELDS if not manifest.get(key)]
    if missing:
        raise ValueError(f"extension.json 缺少必填字段: {', '.join(missing)}")
    header_menus = manifest.get("headerMenus")
    if not isinstance(header_menus, dict) or not header_menus.get("sch"):
        raise ValueError("extension.json 必须在 headerMenus.sch 中声明菜单项")


def build_eext(
    ext_dir: Path | None = None,
    output_path: Path | None = None,
) -> Path:
    """将插件目录打包为标准嘉立创EDA专业版 `.eext` ZIP 包并返回输出路径。"""
    root = (ext_dir or Path(__file__).resolve().parent).resolve()
    manifest_path = root / "extension.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"未找到插件清单文件: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    validate_manifest(manifest)

    ext_name = str(manifest["name"])
    ext_version = str(manifest["version"])
    out_file = (
        Path(output_path).resolve()
        if output_path is not None
        else (root / "dist" / f"{ext_name}-{ext_version}.eext")
    )
    out_file.parent.mkdir(parents=True, exist_ok=True)

    entry_rel = str(manifest["entry"]).lstrip("./")
    if not entry_rel.endswith(".js"):
        entry_rel = f"{entry_rel}.js"

    # 若本地已有 tsc 编译产物则优先使用，否则写入内置无依赖编译版 JS 入口
    compiled_entry = root / entry_rel
    entry_js_text = (
        compiled_entry.read_text(encoding="utf-8")
        if compiled_entry.is_file()
        else _BUNDLED_INDEX_JS
    )

    static_files = (
        "extension.json",
        "package.json",
        "tsconfig.json",
        "README.md",
        "CHANGELOG.md",
        "LICENSE",
        "src/index.ts",
    )

    with zipfile.ZipFile(out_file, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in static_files:
            src_file = root / rel
            if src_file.is_file():
                zf.write(src_file, arcname=rel)
        images_dir = root / "images"
        if images_dir.is_dir():
            for img_file in sorted(images_dir.iterdir()):
                if img_file.is_file() and img_file.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
                    zf.write(img_file, arcname=f"images/{img_file.name}")
        zf.writestr(entry_rel, entry_js_text.encode("utf-8"))

    return out_file


def main() -> None:
    parser = argparse.ArgumentParser(
        description="打包清平调嘉立创EDA专业版 .eext 扩展包（纯 Python，无需 Node.js）"
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="输出 .eext 文件路径（默认写入 extensions/jlceda-qingpingdiao/dist/）",
    )
    args = parser.parse_args()
    out_path = build_eext(output_path=args.out)
    print(f"已成功生成嘉立创EDA专业版扩展包: {out_path}")


if __name__ == "__main__":
    main()
