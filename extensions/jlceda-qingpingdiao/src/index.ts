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

interface EdaSchComponent {
  getState_PrimitiveId?: () => string;
  getState_Designator?: () => string;
  getState_Name?: () => string;
  getState_OtherProperty?: () => Record<string, unknown> | undefined;
  primitiveId?: string;
  designator?: string;
  name?: string;
  otherProperty?: Record<string, unknown>;
}

interface EdaSchematicPageInfo {
  uuid?: string;
  name?: string;
}

interface EdaDrcViolation {
  type?: "fatalError" | "error" | "warn" | string;
  rule?: string;
  net?: string;
}

interface EdaEditorDocInfo {
  documentType?: number;
  uuid?: string;
  tabId?: string;
}

interface EdaApi {
  dmt_Project?: {
    getCurrentProjectInfo?: () => Promise<EdaProjectInfo | undefined>;
  };
  dmt_SelectControl?: {
    getCurrentDocumentInfo?: () => Promise<EdaEditorDocInfo | undefined>;
  };
  dmt_Schematic?: {
    getCurrentSchematicPageInfo?: () => Promise<EdaSchematicPageInfo | undefined>;
    getAllSchematicPagesInfo?: () => Promise<EdaSchematicPageInfo[] | undefined>;
  };
  dmt_EditorControl?: {
    openDocument?: (documentUuid: string) => Promise<string | undefined>;
    waitForDocumentReady?: (tabId: string, timeoutMs?: number) => Promise<boolean | void>;
  };
  sch_PrimitiveComponent?: {
    getAll?: (
      componentType?: string,
      allSchematicPages?: boolean,
    ) => Promise<EdaSchComponent[]>;
    get?: (primitiveId: string) => Promise<EdaSchComponent | undefined>;
    modify?: (
      primitiveId: string,
      property: Record<string, unknown>,
    ) => Promise<EdaSchComponent | boolean | undefined>;
  };
  sch_SelectControl?: {
    clearSelected?: () => boolean;
    doCrossProbeSelect?: (
      components?: string[],
      pins?: string[],
      nets?: string[],
      highlight?: boolean,
      select?: boolean,
    ) => boolean;
    doSelectPrimitives?: (primitiveIds: string | string[]) => Promise<boolean>;
  };
  pcb_SelectControl?: {
    clearSelected?: () => Promise<boolean>;
    doCrossProbeSelect?: (
      components?: string[],
      pins?: string[],
      nets?: string[],
      highlight?: boolean,
      select?: boolean,
    ) => Promise<boolean>;
  };
  sch_Drc?: {
    check?: (
      strict: boolean,
      userInterface: boolean,
      includeVerboseError: boolean,
    ) => Promise<boolean | EdaDrcViolation[]>;
  };
  sch_Document?: {
    waitForAllDocsConsistent?: () => Promise<void>;
  };
  sys_Timer?: {
    setIntervalTimer?: (
      id: string,
      timeout: number,
      callFn: () => void,
    ) => boolean;
    clearIntervalTimer?: (id: string) => boolean;
  };
  sys_FileManager?: {
    getProjectFile?: () => Promise<File | undefined>;
  };
  sys_Window?: {
    open?: (url: string, target?: "_blank" | "_self") => void;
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
    showConfirmationMessage?: (
      content: string,
      title?: string,
      mainButtonTitle?: string,
      buttonTitle?: string,
      callback?: (mainButtonClicked: boolean) => void,
    ) => Promise<boolean> | void;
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
const MIN_BACKEND_VERSION = "1.2.9";
const REPO_GUIDE_URL = "https://github.com/2160763843a-cpu/qingpingdiao-eda";
const CROSS_PROBE_TIMER_ID = "qpd_cross_probe_poll";
const STARTUP_PREFLIGHT_TIMEOUT_MS = 4000;

let cachedAuthToken: string | null = null;
let crossProbeTimerActive = false;
let crossProbeBusy = false;
let hasWarnedVersion = false;

interface EcoChangeItem {
  designator: string;
  old_value?: string;
  new_value: string;
  lcsc_part?: string;
  reason?: string;
}

interface BridgeResponse {
  ok?: boolean;
  error?: string;
  report_url?: string;
  html_path?: string;
  project_name?: string;
  version?: string;
  ngspice_ready?: boolean;
  auth_required?: boolean;
  verified_pass?: boolean;
  summary?: string;
  changes?: EcoChangeItem[];
  [key: string]: unknown;
}

function isVersionOlder(current: string, minimum: string): boolean {
  const parse = (v: string): number[] =>
    String(v || "0.0.0")
      .replace(/^v/i, "")
      .split(".")
      .map((n) => parseInt(n, 10) || 0);
  const a = parse(current);
  const b = parse(minimum);
  for (let i = 0; i < 3; i += 1) {
    if ((a[i] || 0) < (b[i] || 0)) return true;
    if ((a[i] || 0) > (b[i] || 0)) return false;
  }
  return false;
}

function appendAuthToken(url: string): string {
  if (!cachedAuthToken || /[?&]token=/.test(url)) {
    return url;
  }
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}token=${encodeURIComponent(cachedAuthToken)}`;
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

function warnIfVersionOlder(version?: string): void {
  if (!hasWarnedVersion && version && isVersionOlder(version, MIN_BACKEND_VERSION)) {
    hasWarnedVersion = true;
    showToast(
      `检测到本地后端版本 v${version} 低于推荐版本 v${MIN_BACKEND_VERSION}，请运行 pip install -U qingpingdiao（或 git pull && uv sync）并重启 qpd serve-ext。`,
      "warn",
      7,
    );
  }
}

function withTimeout<T>(promise: Promise<T>, timeoutMs?: number): Promise<T> {
  if (typeof timeoutMs !== "number" || timeoutMs <= 0 || typeof setTimeout !== "function") {
    return promise;
  }
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => {
      reject(new Error(`本地桥接请求超时 (${timeoutMs}ms)`));
    }, timeoutMs);
    promise.then(
      (val) => {
        clearTimeout(timer);
        resolve(val);
      },
      (err) => {
        clearTimeout(timer);
        reject(err);
      },
    );
  });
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

async function confirmAction(title: string, message: string): Promise<boolean> {
  if (typeof eda !== "undefined" && eda?.sys_Dialog?.showConfirmationMessage) {
    try {
      return await new Promise<boolean>((resolve) => {
        let settled = false;
        const done = (ok: boolean | undefined): void => {
          if (!settled) {
            settled = true;
            resolve(Boolean(ok));
          }
        };
        const maybePromise = eda.sys_Dialog?.showConfirmationMessage?.(
          message,
          title,
          "确认应用",
          "取消",
          (mainButtonClicked) => done(mainButtonClicked),
        );
        if (maybePromise && typeof (maybePromise as Promise<boolean>).then === "function") {
          (maybePromise as Promise<boolean>)
            .then((val) => {
              if (typeof val === "boolean") done(val);
            })
            .catch(() => done(false));
        }
      });
    } catch {
      // 回退到文本输入确认
    }
  }
  const typed = await promptInput(
    title,
    `${message}\n\n请输入 YES 确认写回原理图：`,
    "",
  );
  return Boolean(typed && typed.trim().toUpperCase() === "YES");
}

async function requestBridge(
  endpoint: string,
  method: "GET" | "POST" = "GET",
  payload?: Record<string, unknown>,
  timeoutMs?: number,
): Promise<BridgeResponse> {
  let url = `${BRIDGE_BASE_URL}${endpoint}`;
  if (payload && typeof payload === "object") {
    const qs = Object.entries(payload)
      .filter(([, v]) => v !== null && v !== undefined && typeof v !== "object" && String(v).length <= 1024)
      .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
      .join("&");
    if (qs) {
      url += (url.includes("?") ? "&" : "?") + qs;
    }
  }
  const headers: Record<string, string> =
    method === "POST" ? { "Content-Type": "application/json" } : {};
  if (endpoint !== "/health" && cachedAuthToken) {
    headers["X-QPD-Token"] = cachedAuthToken;
    url = appendAuthToken(url);
  }
  const bodyStr = method === "POST" && payload ? JSON.stringify(payload) : undefined;

  if (typeof eda !== "undefined" && eda?.sys_ClientUrl?.request) {
    const reqOptions: Record<string, unknown> = { headers };
    if (typeof timeoutMs === "number" && timeoutMs > 0) {
      reqOptions.timeout = timeoutMs;
    }
    const resp = await withTimeout(
      eda.sys_ClientUrl.request(
        url,
        method,
        method === "POST" ? bodyStr : undefined,
        reqOptions,
      ),
      timeoutMs,
    );
    if (resp && resp.status === 401) {
      cachedAuthToken = null;
    }
    let data: BridgeResponse | null = null;
    if (resp && typeof resp.json === "function") {
      data = (await resp.json()) as BridgeResponse;
    } else if (resp && typeof resp.text === "function") {
      data = JSON.parse(await resp.text()) as BridgeResponse;
    }
    if (data) {
      if (resp && resp.ok === false && data.ok !== false) {
        data.ok = false;
        data.error = data.error || `本地桥接服务返回 HTTP ${resp.status ?? "错误"}`;
      }
      return data;
    }
  }

  if (typeof fetch === "function") {
    let controller: AbortController | undefined;
    let abortTimer: ReturnType<typeof setTimeout> | undefined;
    if (
      typeof timeoutMs === "number" &&
      timeoutMs > 0 &&
      typeof AbortController === "function" &&
      typeof setTimeout === "function"
    ) {
      controller = new AbortController();
      abortTimer = setTimeout(() => controller?.abort(), timeoutMs);
    }
    try {
      const resp = await withTimeout(
        fetch(url, {
          method,
          headers,
          body: method === "POST" ? bodyStr : undefined,
          signal: controller?.signal,
        }),
        timeoutMs,
      );
      if (resp.status === 401) {
        cachedAuthToken = null;
      }
      const data = (await resp.json()) as BridgeResponse;
      if (!resp.ok && data.ok !== false) {
        data.ok = false;
        data.error = data.error || `本地桥接服务返回 HTTP ${resp.status}`;
      }
      return data;
    } finally {
      if (abortTimer !== undefined) {
        clearTimeout(abortTimer);
      }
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
    warnIfVersionOlder(health.version);
    if (health.ngspice_ready === false) {
      showToast("已连接清平调服务，但未检测到 ngspice，请运行 qpd setup-ngspice 或重启 qpd serve-ext。", "warn", 6);
    }
    if (health.auth_required === true && !cachedAuthToken) {
      const token = await promptInput(
        "清平调 · 访问令牌验证",
        "检测到本地桥接已启用 --token 鉴权，请输入终端显示的访问令牌：",
        "",
      );
      if (!token) {
        showToast("已取消访问令牌输入，无法调用受保护的本地桥接服务。", "warn", 4);
        return false;
      }
      cachedAuthToken = token;
    }
    startCrossProbeListener();
    return true;
  } catch {
    showToast(
      `未连接到清平调本地桥接服务（127.0.0.1:49630）。请先在终端运行：pip install qingpingdiao && qpd serve-ext（详见 ${REPO_GUIDE_URL}）`,
      "error",
      8,
    );
    return false;
  }
}

function arrayBufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  const chunkSize = 0x8000;
  let binary = "";
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const sub = bytes.subarray(i, Math.min(i + chunkSize, bytes.length));
    binary += String.fromCharCode(...Array.from(sub));
  }
  return btoa(binary);
}

async function uploadActiveProjectSnapshot(tag = ""): Promise<string> {
  if (typeof eda === "undefined" || !eda?.sys_FileManager?.getProjectFile) {
    return "";
  }
  let projFile: File | undefined;
  try {
    projFile = await eda.sys_FileManager.getProjectFile();
  } catch {
    return "";
  }
  if (!projFile || typeof projFile.arrayBuffer !== "function") {
    return "";
  }
  const buffer = await projFile.arrayBuffer();
  if (!buffer || buffer.byteLength === 0) {
    return "";
  }

  let filename = String(projFile.name || "").trim();
  if (!filename) {
    try {
      const info = await eda.dmt_Project?.getCurrentProjectInfo?.();
      const base = String(info?.friendlyName || info?.name || "current_project")
        .replace(/^\/+/, "")
        .trim();
      filename = `${base || "current_project"}.epro2`;
    } catch {
      filename = "current_project.epro2";
    }
  }
  if (!/\.(epro2|epru|esch2)$/i.test(filename)) {
    filename = `${filename}.epro2`;
  }
  if (tag) {
    filename = filename.replace(/(\.(?:epro2|epru|esch2))$/i, `_${tag}$1`);
  }

  let uploadUrl = `${BRIDGE_BASE_URL}/api/upload-project?filename=${encodeURIComponent(filename)}`;
  const binHeaders: Record<string, string> = { "Content-Type": "application/octet-stream" };
  if (cachedAuthToken) {
    binHeaders["X-QPD-Token"] = cachedAuthToken;
    uploadUrl = appendAuthToken(uploadUrl);
  }

  if (typeof eda !== "undefined" && eda?.sys_ClientUrl?.request) {
    try {
      const blobBody =
        typeof Blob === "function"
          ? new Blob([buffer], { type: "application/octet-stream" })
          : projFile;
      const resp = await eda.sys_ClientUrl.request(uploadUrl, "POST", blobBody as unknown as string, {
        headers: binHeaders,
      });
      let data: BridgeResponse | null = null;
      if (resp && typeof resp.json === "function") {
        data = (await resp.json()) as BridgeResponse;
      } else if (resp && typeof resp.text === "function") {
        data = JSON.parse(await resp.text()) as BridgeResponse;
      }
      if (data?.ok && typeof data.project_path === "string") {
        return data.project_path;
      }
    } catch {
      // 回退到其他传输方式
    }
  }

  if (typeof fetch === "function") {
    try {
      const resp = await fetch(uploadUrl, {
        method: "POST",
        headers: binHeaders,
        body: new Uint8Array(buffer),
      });
      const data = (await resp.json()) as BridgeResponse;
      if (resp.ok && data?.ok && typeof data.project_path === "string") {
        return data.project_path;
      }
    } catch {
      // 回退到 Base64 JSON 上传
    }
  }

  try {
    const b64 = arrayBufferToBase64(buffer);
    const data = await requestBridge("/api/upload-project", "POST", {
      filename,
      content_base64: b64,
    });
    if (data?.ok && typeof data.project_path === "string") {
      return data.project_path;
    }
  } catch {
    // 忽略上传回退失败
  }
  return "";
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

  const uploadedPath = await uploadActiveProjectSnapshot();
  if (uploadedPath) {
    return uploadedPath;
  }

  return await promptInput(
    promptTitle,
    "未检测到当前已打开工程，请输入本地工程文件路径（支持 .eprj3 / .epro2 / .esch2）：",
    "",
  );
}

async function openReportView(reportUrl: string, title: string): Promise<void> {
  const rawUrl = reportUrl.startsWith("http")
    ? reportUrl
    : `${BRIDGE_BASE_URL}${reportUrl}`;
  const fullUrl = appendAuthToken(rawUrl);
  // 浏览器打开已统一由本地桥接服务 (open_in_browser: true) 触发，前端不再二次 window.open 避免重复打开两份报告
  showToast(`${title}已生成并在浏览器打开：${fullUrl}`, "success", 5);
}

async function applyCanvasCrossProbe(item: {
  designators?: string[];
  nets?: string[];
  pins?: string[];
}): Promise<void> {
  if (typeof eda === "undefined") return;
  const desList = Array.isArray(item.designators) && item.designators.length > 0 ? item.designators : undefined;
  const netList = Array.isArray(item.nets) && item.nets.length > 0 ? item.nets : undefined;
  const pinList = Array.isArray(item.pins) && item.pins.length > 0 ? item.pins : undefined;
  if (!desList && !netList && !pinList) return;

  let hit = false;
  try {
    if (eda.sch_SelectControl?.doCrossProbeSelect) {
      hit = Boolean(eda.sch_SelectControl.doCrossProbeSelect(desList, pinList, netList, true, true)) || hit;
    }
  } catch {
    // 当前可能不在原理图标签页
  }

  if (desList && eda.sch_PrimitiveComponent?.getAll && eda.sch_SelectControl?.doSelectPrimitives) {
    try {
      const wanted = new Set(desList.map((d) => d.trim().toUpperCase()));
      const allComps = (await eda.sch_PrimitiveComponent.getAll()) || [];
      const pids: string[] = [];
      for (const comp of allComps) {
        const rawDes = typeof comp.getState_Designator === "function" ? comp.getState_Designator() : comp.designator;
        if (rawDes && wanted.has(String(rawDes).trim().toUpperCase())) {
          const pid = typeof comp.getState_PrimitiveId === "function" ? comp.getState_PrimitiveId() : comp.primitiveId;
          if (pid) pids.push(pid);
        }
      }
      if (pids.length > 0) {
        eda.sch_SelectControl.clearSelected?.();
        await eda.sch_SelectControl.doSelectPrimitives(pids);
        hit = true;
      }
    } catch {
      // 忽略非原理图上下文异常
    }
  }

  try {
    if (eda.pcb_SelectControl?.doCrossProbeSelect) {
      const pcbHit = await eda.pcb_SelectControl.doCrossProbeSelect(desList, pinList, netList, true, true);
      hit = Boolean(pcbHit) || hit;
    }
  } catch {
    // 当前可能不在 PCB 标签页
  }

  const targetText = (desList || netList || pinList || []).join(", ");
  showToast(
    hit
      ? `🎯 清平调画布联动定位：已高亮选中 ${targetText}`
      : `收到定位请求 ${targetText}（请切换至对应原理图或 PCB 页查看）`,
    "info",
    3,
  );
}

function startCrossProbeListener(): void {
  if (crossProbeTimerActive || typeof eda === "undefined" || !eda?.sys_Timer?.setIntervalTimer) {
    return;
  }
  const ok = eda.sys_Timer.setIntervalTimer(CROSS_PROBE_TIMER_ID, 1200, () => {
    if (crossProbeBusy) return;
    crossProbeBusy = true;
    void (async () => {
      try {
        const res = await requestBridge("/api/cross-probe/pop", "GET");
        if (res.ok && res.item && typeof res.item === "object") {
          await applyCanvasCrossProbe(
            res.item as { designators?: string[]; nets?: string[]; pins?: string[] },
          );
        }
      } catch {
        eda?.sys_Timer?.clearIntervalTimer?.(CROSS_PROBE_TIMER_ID);
        crossProbeTimerActive = false;
      } finally {
        crossProbeBusy = false;
      }
    })();
  });
  if (ok) {
    crossProbeTimerActive = true;
  }
}

async function silentStartupPreflight(): Promise<void> {
  try {
    const health = await requestBridge("/health", "GET", undefined, STARTUP_PREFLIGHT_TIMEOUT_MS);
    if (!health || !health.ok) {
      return;
    }
    if (!health.auth_required || cachedAuthToken) {
      startCrossProbeListener();
    }
    warnIfVersionOlder(health.version);
  } catch {
    // 本地桥接未启动或不可达时保持完全静默（零弹窗、零报错）
  }
}

export function activate(): void {
  try {
    void silentStartupPreflight();
  } catch {
    // 绝不抛出或阻塞嘉立创EDA启动流程
  }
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
      open_in_browser: true,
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
      open_in_browser: true,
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
      open_in_browser: true,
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
      open_in_browser: true,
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

export async function runMcuControlTune(): Promise<void> {
  if (!(await ensureBridgeReady())) {
    return;
  }
  const projectPath = await resolveCurrentProjectPath("清平调 · MCU 数字控制整定与 C99 导出");
  if (!projectPath) {
    showToast("已取消 MCU 数字控制整定", "info", 2);
    return;
  }

  showToast("正在提取功率级并运行真实 ngspice-47 数字 PID/FOC + Bode 整定...", "info", 4);
  try {
    const res = await requestBridge("/api/mcu-control", "POST", {
      project_path: projectPath,
      mode: "auto",
      f_ctrl_hz: 20000,
      open_in_browser: true,
    });
    if (!res.ok || !res.report_url) {
      showToast(`MCU 数字控制整定失败：${res.error || "未知错误"}`, "error", 6);
      return;
    }
    await openReportView(res.report_url, "MCU 数字控制整定与 C99 固件报告");
  } catch (err) {
    showToast(`MCU 数字控制整定请求异常：${String(err)}`, "error", 6);
  }
}

export async function runAiGoalTune(): Promise<void> {
  if (!(await ensureBridgeReady())) {
    return;
  }
  const projectPath = await resolveCurrentProjectPath("清平调 · AI 目标自动调优");
  if (!projectPath) {
    showToast("已取消 AI 目标自动调优", "info", 2);
    return;
  }

  const goal = await promptInput(
    "清平调 · AI 目标自动调优（无需切回终端）",
    "请输入中文调优目标（例如：将 VOUT 截止频率调优至 1000Hz / 将输出电压调至 3.3V / 自动整定 MCU 数字 PID）：",
    "将 VOUT 截止频率调优至 1000Hz",
  );
  if (!goal) {
    showToast("已取消 AI 目标自动调优", "info", 2);
    return;
  }

  let activeProjectName = "";
  try {
    const curInfo = await eda?.dmt_Project?.getCurrentProjectInfo?.();
    activeProjectName = String(curInfo?.friendlyName || curInfo?.name || "")
      .replace(/^\/+/, "")
      .trim();
  } catch {
    activeProjectName = "";
  }

  showToast("AI 正在调用真实 ngspice-47 进行目标寻优与安全验证，请稍候...", "info", 5);
  try {
    const res = await requestBridge("/api/ai-tune", "POST", {
      project_path: projectPath,
      goal,
      active_project_name: activeProjectName,
      open_in_browser: true,
    });
    if (!res.ok || !res.report_url) {
      showToast(`AI 目标调优失败：${res.error || "未知错误"}`, "error", 6);
      return;
    }
    await openReportView(res.report_url, "AI 目标自动调优报告");

    const changes = Array.isArray(res.changes) ? res.changes : [];
    if (
      res.verified_pass === true &&
      changes.length > 0 &&
      typeof eda !== "undefined" &&
      eda?.sch_PrimitiveComponent?.getAll &&
      eda?.sch_PrimitiveComponent?.modify
    ) {
      await applyVerifiedEco();
    }
  } catch (err) {
    showToast(`AI 目标调优请求异常：${String(err)}`, "error", 6);
  }
}

export async function openLatestReport(): Promise<void> {
  if (!(await ensureBridgeReady())) {
    return;
  }
  try {
    const res = await requestBridge("/api/latest-report", "GET", { open_in_browser: true });
    if (!res.ok || !res.report_url) {
      showToast(res.error || "尚无已生成的中文分析报告，请先运行任意分析。", "warn", 4);
      return;
    }
    await openReportView(res.report_url, "最新清平调中文报告");
  } catch (err) {
    showToast(`获取最新报告失败：${String(err)}`, "error", 5);
  }
}

export async function applyVerifiedEco(): Promise<void> {
  showToast("正在读取最新已验证改参提案...", "info", 2);
  if (
    typeof eda === "undefined" ||
    !eda?.sch_PrimitiveComponent?.getAll ||
    !eda?.sch_PrimitiveComponent?.modify
  ) {
    showToast(
      "当前未打开原理图页面或环境不支持在线写回接口，请先打开原理图页，或使用离线命令 qpd apply-eco 写回工程。",
      "warn",
      6,
    );
    return;
  }

  if (!(await ensureBridgeReady())) {
    return;
  }

  let activeProjectName = "";
  try {
    const curInfo = await eda.dmt_Project?.getCurrentProjectInfo?.();
    activeProjectName = String(
      curInfo?.friendlyName || curInfo?.name || "",
    )
      .replace(/^\/+/, "")
      .trim();
  } catch {
    activeProjectName = "";
  }

  let res: BridgeResponse;
  try {
    const ecoEndpoint = activeProjectName
      ? `/api/latest-eco?project_name=${encodeURIComponent(activeProjectName)}`
      : "/api/latest-eco";
    res = await requestBridge(ecoEndpoint, "GET");
  } catch (err) {
    showToast(`获取已验证改参提案失败：${String(err)}`, "error", 6);
    return;
  }

  const changes = Array.isArray(res.changes) ? res.changes : [];
  if (!res.ok || res.verified_pass !== true || changes.length === 0) {
    showToast(
      res.error
        ? `${res.error}（请先运行 qpd tune 或 qpd run 生成已验证改参提案）`
        : "尚无已通过真实 ngspice 验证的改参提案，请先在终端运行 qpd tune 或 qpd run。",
      "warn",
      6,
    );
    return;
  }

  let mismatchWarn = "";
  try {
    const curInfo = await eda.dmt_Project?.getCurrentProjectInfo?.();
    const curName = String(curInfo?.friendlyName || curInfo?.name || "")
      .replace(/^\/+/, "")
      .trim();
    const ecoProj = String(res.project_name || "").trim();
    if (curName && ecoProj && curName.toLowerCase() !== ecoProj.toLowerCase()) {
      mismatchWarn = `\n⚠ 注意：当前打开工程为「${curName}」，而改参提案来自「${ecoProj}」，请确认是否继续！\n`;
    }
  } catch {
    mismatchWarn = "";
  }

  const lines = changes.map((c) => {
    const des = String(c.designator || "").trim();
    const oldVal = String(c.old_value || "(原值)").trim() || "(原值)";
    const newVal = String(c.new_value || "").trim();
    const lcsc = c.lcsc_part ? ` [立创料号: ${String(c.lcsc_part).trim()}]` : "";
    return `• ${des}: ${oldVal} -> ${newVal}${lcsc}`;
  });
  const intro = res.summary
    ? `即将应用已通过真实 ngspice 仿真验证的改参提案（${res.summary}）：`
    : "即将把以下已通过真实 ngspice 仿真验证的改参写回当前原理图：";
  const confirmText = `${intro}${mismatchWarn}\n${lines.join("\n")}\n\n确认后将自动写回原理图并在浏览器打开改版前后对比报告（按 Ctrl+Z 可撤销修改），继续吗？`;

  const confirmed = await confirmAction("清平调 · 一键应用改参并对比", confirmText);
  if (!confirmed) {
    showToast("已取消应用改参提案", "info", 3);
    return;
  }

  try {
    const beforeSnapshotPath = await uploadActiveProjectSnapshot("before");
    let updatedCount = 0;
    const remaining = new Map<string, EcoChangeItem>();
    for (const change of changes) {
      const des = String(change.designator || "").trim();
      if (!des) continue;
      remaining.set(des.toUpperCase(), change);
    }

    const applyOnActivePage = async (): Promise<void> => {
      const allComps = (await eda.sch_PrimitiveComponent?.getAll?.()) || [];
      const byDesignator = new Map<string, EdaSchComponent[]>();
      for (const comp of allComps) {
        if (!comp) continue;
        const rawDes =
          typeof comp.getState_Designator === "function"
            ? comp.getState_Designator()
            : comp.designator;
        const key = String(rawDes || "").trim().toUpperCase();
        if (!key || !remaining.has(key)) continue;
        const bucket = byDesignator.get(key) || [];
        bucket.push(comp);
        byDesignator.set(key, bucket);
      }

      for (const [key, matched] of byDesignator.entries()) {
        const change = remaining.get(key);
        if (!change) continue;
        const newVal = String(change.new_value).trim();
        let anyUpdated = false;

        for (const comp of matched) {
          const pid =
            typeof comp.getState_PrimitiveId === "function"
              ? comp.getState_PrimitiveId()
              : comp.primitiveId;
          if (!pid) continue;

          let snapshot: Record<string, unknown> = {};
          if (typeof comp.getState_OtherProperty === "function") {
            snapshot = { ...(comp.getState_OtherProperty() || {}) };
          } else if (typeof eda.sch_PrimitiveComponent?.get === "function") {
            const fresh = await eda.sch_PrimitiveComponent.get(pid);
            if (fresh && typeof fresh.getState_OtherProperty === "function") {
              snapshot = { ...(fresh.getState_OtherProperty() || {}) };
            } else if (fresh?.otherProperty && typeof fresh.otherProperty === "object") {
              snapshot = { ...fresh.otherProperty };
            }
          } else if (comp.otherProperty && typeof comp.otherProperty === "object") {
            snapshot = { ...comp.otherProperty };
          }

          const merged: Record<string, unknown> = { ...snapshot, Value: newVal };
          const lcscPart = String(change.lcsc_part || "").trim();
          if (lcscPart) {
            merged["Supplier Part"] = lcscPart;
            merged["LCSC Part"] = lcscPart;
          }

          const modifyPayload: Record<string, unknown> = { otherProperty: merged };
          const rawName =
            typeof comp.getState_Name === "function" ? comp.getState_Name() : comp.name;
          const curName = String(rawName || "").trim();
          if (curName && !curName.startsWith("={") && !curName.startsWith("=")) {
            modifyPayload.name = newVal;
          } else if (curName && curName.startsWith("={") && curName.toLowerCase() !== "={value}") {
            modifyPayload.name = "={Value}";
          }

          await eda.sch_PrimitiveComponent?.modify?.(pid, modifyPayload);
          updatedCount += 1;
          anyUpdated = true;
        }
        if (anyUpdated) {
          remaining.delete(key);
        }
      }
    };

    await applyOnActivePage();

    if (
      remaining.size > 0 &&
      eda.dmt_Schematic?.getAllSchematicPagesInfo &&
      eda.dmt_EditorControl?.openDocument
    ) {
      let originPageUuid: string | null = null;
      try {
        const curPg = await eda.dmt_Schematic.getCurrentSchematicPageInfo?.();
        originPageUuid = curPg?.uuid || null;
      } catch {
        originPageUuid = null;
      }
      const pages = (await eda.dmt_Schematic.getAllSchematicPagesInfo()) || [];
      for (const pg of pages) {
        if (remaining.size === 0) break;
        const pgUuid = pg?.uuid;
        if (!pgUuid || pgUuid === originPageUuid) continue;
        const tabId = await eda.dmt_EditorControl.openDocument(pgUuid);
        if (tabId && eda.dmt_EditorControl.waitForDocumentReady) {
          await eda.dmt_EditorControl.waitForDocumentReady(tabId, 15000);
        }
        await applyOnActivePage();
      }
      if (originPageUuid) {
        try {
          await eda.dmt_EditorControl.openDocument(originPageUuid);
        } catch {
          // 忽略恢复原图页失败
        }
      }
    }

    const skipped = Array.from(remaining.values()).map(
      (c) => String(c.designator || "").trim() || "(空位号)",
    );
    const skippedText = skipped.length > 0 ? `；未匹配跳过：${skipped.join(", ")}` : "";

    if (updatedCount > 0 && beforeSnapshotPath) {
      showToast(
        `已写回 ${updatedCount} 个器件参数${skippedText}，正在生成改版前后真实仿真对比报告...`,
        "info",
        5,
      );
      try {
        await eda.sch_Document?.waitForAllDocsConsistent?.();
        let officialDrcPayload: Record<string, unknown> | undefined;
        if (eda.sch_Drc?.check) {
          try {
            const drcRes = await eda.sch_Drc.check(true, false, true);
            if (Array.isArray(drcRes)) {
              let errCount = 0;
              let warnCount = 0;
              for (const item of drcRes) {
                const sev = String(item?.type || "").toLowerCase();
                if (sev === "fatalerror" || sev === "error") errCount += 1;
                else warnCount += 1;
              }
              const status = errCount > 0 ? "FAIL" : warnCount > 0 ? "WARN" : "PASS";
              officialDrcPayload = {
                checked: true,
                status,
                source: "嘉立创EDA画布原生 DRC (eda.sch_Drc.check)",
                error_count: errCount,
                warn_count: warnCount,
                summary_zh:
                  errCount === 0
                    ? `改参写回后经嘉立创EDA原生画布 DRC 实时复验通过（0 错误，${warnCount} 项非致命告警）。`
                    : `改参写回后嘉立创EDA原生画布 DRC 检出 ${errCount} 项错误（${warnCount} 项告警）。`,
              };
            } else if (typeof drcRes === "boolean") {
              officialDrcPayload = {
                checked: true,
                status: drcRes ? "PASS" : "FAIL",
                source: "嘉立创EDA画布原生 DRC (eda.sch_Drc.check)",
                error_count: drcRes ? 0 : 1,
                warn_count: 0,
                summary_zh: drcRes
                  ? "改参写回后经嘉立创EDA原生画布 DRC 实时复验通过。"
                  : "改参写回后嘉立创EDA原生画布 DRC 检出违规项。",
              };
            }
          } catch {
            // 原生 DRC 接口不可用时不影响对比报告生成
          }
        }
        const afterSnapshotPath = await uploadActiveProjectSnapshot("after");
        if (afterSnapshotPath) {
          const diffRes = await requestBridge("/api/diff", "POST", {
            before_path: beforeSnapshotPath,
            after_path: afterSnapshotPath,
            run_sim: true,
            official_drc: officialDrcPayload,
            open_in_browser: true,
          });
          if (diffRes.ok && diffRes.report_url) {
            showToast(
              `已写回 ${updatedCount} 个器件参数并打开改版前后对比报告${skippedText}（按 Ctrl+Z 可撤销修改）。`,
              "success",
              7,
            );
            return;
          }
        }
      } catch {
        // 对比报告生成异常不影响已完成的画布改参
      }
    }

    showToast(
      `已写回 ${updatedCount} 个器件参数${skippedText}。按 Ctrl+Z 可撤销修改。`,
      updatedCount > 0 ? "success" : "warn",
      7,
    );
  } catch (err) {
    showToast(`写回原理图器件失败：${String(err)}`, "error", 6);
  }
}
