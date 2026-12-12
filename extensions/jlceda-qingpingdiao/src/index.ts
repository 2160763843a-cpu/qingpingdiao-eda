/**
 * 清平调 (QingPingDiao) 嘉立创EDA专业版插件入口。
 *
 * 通过本机回环 HTTP 桥接服务 (`http://127.0.0.1:49630`, 由 `qpd serve-ext` 启动)
 * 触发真实全板体检、多域热/PDN/EMI分析、环路稳定性波特图与工程改版对比，
 * 并在嘉立创EDA专业版内置 IFrame 或浏览器中打开离线中文报告。
 */

interface EdaProjectInfo {
  uuid?: string;
  name?: string;
  friendlyName?: string;
  path?: string;
  projectPath?: string;
  filePath?: string;
}

interface EdaIFrameOptions {
  maximizeButton?: boolean;
  minimizeButton?: boolean;
  grayscaleMask?: boolean;
}

interface EdaClientUrlResponse {
  ok?: boolean;
  status?: number;
  text?: () => Promise<string>;
  json?: () => Promise<Record<string, unknown>>;
}

interface EdaApi {
  dmt_Project?: {
    getCurrentProjectInfo?: () => Promise<EdaProjectInfo | undefined>;
  };
  sys_Message?: {
    showToastMessage?: (
      message: string,
      messageType?: "info" | "success" | "warn" | "error",
      timer?: number,
    ) => void;
  };
  sys_Dialog?: {
    showInputDialog?: (
      beforeContent: string,
      afterContent: string,
      title: string,
      type: "text" | "number",
      value: string,
      otherProperty?: Record<string, unknown>,
      callback?: (value: string | null) => void,
    ) => Promise<string | null> | void;
  };
  sys_IFrame?: {
    openIFrame?: (
      htmlName: string,
      width?: number,
      height?: number,
      id?: string,
      otherProperty?: EdaIFrameOptions,
    ) => Promise<boolean> | boolean;
  };
  sys_ClientUrl?: {
    request?: (
      url: string,
      method?: "GET" | "POST",
      data?: string | Record<string, unknown>,
      options?: Record<string, unknown>,
    ) => Promise<EdaClientUrlResponse>;
  };
}

declare const eda: EdaApi | undefined;

const BRIDGE_BASE_URL = "http://127.0.0.1:49630";

interface BridgeResponse {
  ok?: boolean;
  error?: string;
  report_url?: string;
  html_path?: string;
  project_name?: string;
  version?: string;
  ngspice_ready?: boolean;
  [key: string]: unknown;
}

function showToast(
  message: string,
  level: "info" | "success" | "warn" | "error" = "info",
  durationSec = 4,
): void {
  if (typeof eda !== "undefined" && eda?.sys_Message?.showToastMessage) {
    eda.sys_Message.showToastMessage(message, level, durationSec);
  }
}

async function promptInput(
  title: string,
  promptText: string,
  defaultValue = "",
): Promise<string | null> {
  if (typeof eda !== "undefined" && eda?.sys_Dialog?.showInputDialog) {
    return await new Promise<string | null>((resolve) => {
      let settled = false;
      const done = (val: string | null | undefined): void => {
        if (!settled) {
          settled = true;
          resolve(val && val.trim().length > 0 ? val.trim() : null);
        }
      };
      const maybePromise = eda.sys_Dialog?.showInputDialog?.(
        promptText,
        "",
        title,
        "text",
        defaultValue,
        {},
        (val) => done(val),
      );
      if (maybePromise && typeof (maybePromise as Promise<string | null>).then === "function") {
        (maybePromise as Promise<string | null>).then(done).catch(() => done(null));
      }
    });
  }
  if (typeof window !== "undefined" && typeof window.prompt === "function") {
    const val = window.prompt(`${title}\n${promptText}`, defaultValue);
    return val && val.trim().length > 0 ? val.trim() : null;
  }
  return null;
}

async function requestBridge(
  endpoint: string,
  method: "GET" | "POST" = "GET",
  payload?: Record<string, unknown>,
): Promise<BridgeResponse> {
  const url = `${BRIDGE_BASE_URL}${endpoint}`;
  const bodyStr = payload ? JSON.stringify(payload) : undefined;

  if (typeof fetch === "function") {
    const resp = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json" },
      body: method === "POST" ? bodyStr : undefined,
    });
    const data = (await resp.json()) as BridgeResponse;
    if (!resp.ok && data.ok !== false) {
      data.ok = false;
      data.error = data.error || `本地桥接服务返回 HTTP ${resp.status}`;
    }
    return data;
  }

  if (typeof eda !== "undefined" && eda?.sys_ClientUrl?.request) {
    const resp = await eda.sys_ClientUrl.request(url, method, payload, {
      headers: { "Content-Type": "application/json" },
    });
    if (resp && typeof resp.json === "function") {
      return (await resp.json()) as BridgeResponse;
    }
    if (resp && typeof resp.text === "function") {
      return JSON.parse(await resp.text()) as BridgeResponse;
    }
  }

  throw new Error("当前环境不支持 HTTP 请求接口");
}

async function ensureBridgeReady(): Promise<boolean> {
  try {
    const health = await requestBridge("/health", "GET");
    if (!health.ok) {
      showToast("清平调本地桥接状态异常，请检查 qpd serve-ext 终端日志。", "error", 5);
      return false;
    }
    if (health.ngspice_ready === false) {
      showToast("已连接清平调服务，但未检测到 ngspice，请先运行 qpd doctor。", "warn", 5);
    }
    return true;
  } catch {
    showToast(
      "未连接到清平调本地桥接服务（127.0.0.1:49630），请先在终端运行：qpd serve-ext",
      "error",
      6,
    );
    return false;
  }
}

async function resolveCurrentProjectPath(promptTitle: string): Promise<string | null> {
  let detected = "";
  try {
    if (typeof eda !== "undefined" && eda?.dmt_Project?.getCurrentProjectInfo) {
      const info = await eda.dmt_Project.getCurrentProjectInfo();
      detected = (info?.projectPath || info?.filePath || info?.path || "").trim();
    }
  } catch {
    detected = "";
  }

  if (detected) {
    return detected;
  }

  return await promptInput(
    promptTitle,
    "请输入本地工程文件路径（支持 .eprj3 / .epro2 / .esch2）：",
    "",
  );
}

async function openReportView(reportUrl: string, title: string): Promise<void> {
  const fullUrl = reportUrl.startsWith("http")
    ? reportUrl
    : `${BRIDGE_BASE_URL}${reportUrl}`;

  try {
    if (typeof eda !== "undefined" && eda?.sys_IFrame?.openIFrame) {
      await eda.sys_IFrame.openIFrame(fullUrl, 1180, 760, "qpd-report-frame", {
        maximizeButton: true,
        minimizeButton: true,
        grayscaleMask: false,
      });
      showToast(`${title}已在内置窗口打开：${fullUrl}`, "success", 4);
      return;
    }
  } catch {
    // 若内置 IFrame 不支持外部本地 URL，则回退到浏览器打开
  }

  if (typeof window !== "undefined" && typeof window.open === "function") {
    window.open(fullUrl, "_blank");
  }
  showToast(`${title}已生成，报告地址：${fullUrl}`, "success", 5);
}

export function activate(): void {
  showToast("清平调 AI 电路仿真插件已就绪", "info", 2);
}

export async function runBoardAudit(): Promise<void> {
  if (!(await ensureBridgeReady())) {
    return;
  }
  const projectPath = await resolveCurrentProjectPath("清平调 · 一键全板体检");
  if (!projectPath) {
    showToast("已取消全板体检", "info", 2);
    return;
  }

  showToast("正在执行清平调全板真实 ngspice 体检，请稍候...", "info", 4);
  try {
    const res = await requestBridge("/api/audit", "POST", {
      project_path: projectPath,
      max_modules: 6,
      run_eva: true,
    });
    if (!res.ok || !res.report_url) {
      showToast(`全板体检失败：${res.error || "未知错误"}`, "error", 6);
      return;
    }
    await openReportView(res.report_url, "全板体检中文报告");
  } catch (err) {
    showToast(`全板体检请求异常：${String(err)}`, "error", 6);
  }
}

export async function runMultidomainAnalysis(): Promise<void> {
  if (!(await ensureBridgeReady())) {
    return;
  }
  const projectPath = await resolveCurrentProjectPath("清平调 · 多域热/PDN/EMI分析");
  if (!projectPath) {
    showToast("已取消多域分析", "info", 2);
    return;
  }

  showToast("正在运行结温热分析、多轨 PDN 与 EMI 频谱分析...", "info", 4);
  try {
    const res = await requestBridge("/api/multidomain", "POST", {
      project_path: projectPath,
      ambient_temp_c: 85.0,
      target_z_ohm: 0.5,
    });
    if (!res.ok || !res.report_url) {
      showToast(`多域分析失败：${res.error || "未知错误"}`, "error", 6);
      return;
    }
    await openReportView(res.report_url, "多域热/PDN/EMI中文报告");
  } catch (err) {
    showToast(`多域分析请求异常：${String(err)}`, "error", 6);
  }
}

export async function runStabilityAnalysis(): Promise<void> {
  if (!(await ensureBridgeReady())) {
    return;
  }
  const projectPath = await resolveCurrentProjectPath("清平调 · 环路稳定性波特图");
  if (!projectPath) {
    showToast("已取消环路稳定性分析", "info", 2);
    return;
  }

  showToast("正在计算开环波特图、相位裕度与增益裕度...", "info", 4);
  try {
    const res = await requestBridge("/api/stability", "POST", {
      project_path: projectPath,
      target_ic: null,
    });
    if (!res.report_url) {
      showToast(`环路稳定性分析失败：${res.error || "未检测到闭环运放/LDO"}`, "error", 6);
      return;
    }
    await openReportView(res.report_url, "环路稳定性波特图报告");
  } catch (err) {
    showToast(`环路稳定性请求异常：${String(err)}`, "error", 6);
  }
}

export async function runProjectDiff(): Promise<void> {
  if (!(await ensureBridgeReady())) {
    return;
  }
  const beforePath = await promptInput(
    "清平调 · 工程改版对比（改版前）",
    "请输入改版前工程路径（.eprj3 / .epro2 / .esch2）：",
    "",
  );
  if (!beforePath) {
    showToast("已取消工程改版对比", "info", 2);
    return;
  }
  const afterPath = await resolveCurrentProjectPath("清平调 · 工程改版对比（改版后）");
  if (!afterPath) {
    showToast("已取消工程改版对比", "info", 2);
    return;
  }

  showToast("正在对比改版前后器件、网络拓扑与真实仿真指标...", "info", 4);
  try {
    const res = await requestBridge("/api/diff", "POST", {
      before_path: beforePath,
      after_path: afterPath,
      run_sim: true,
    });
    if (!res.ok || !res.report_url) {
      showToast(`工程改版对比失败：${res.error || "未知错误"}`, "error", 6);
      return;
    }
    await openReportView(res.report_url, "工程改版对比中文报告");
  } catch (err) {
    showToast(`工程改版对比请求异常：${String(err)}`, "error", 6);
  }
}

export async function openLatestReport(): Promise<void> {
  if (!(await ensureBridgeReady())) {
    return;
  }
  try {
    const res = await requestBridge("/api/latest-report", "GET");
    if (!res.ok || !res.report_url) {
      showToast(res.error || "尚无已生成的中文分析报告，请先运行任意分析。", "warn", 4);
      return;
    }
    await openReportView(res.report_url, "最新清平调中文报告");
  } catch (err) {
    showToast(`获取最新报告失败：${String(err)}`, "error", 5);
  }
}
