"use strict";

const state = {
  catalog: null,
  profile: localStorage.getItem("im-deploy-profile") || "sit",
  category: "all",
  activeJob: null,
  activeStream: null,
  pendingAction: null,
  lineCount: 0,
  streamCursor: 0,
  metrics: new Map(),
  tokenPrompt: null,
  tokenResolver: null,
};

// `imctl console up` prints a localhost URL whose fragment contains the
// short-lived local token. Fragments are never sent to the HTTP server.
const fragmentToken = new URLSearchParams(window.location.hash.slice(1)).get("token");
if (fragmentToken) {
  sessionStorage.setItem("im-deploy-token", fragmentToken);
  history.replaceState(null, "", `${window.location.pathname}${window.location.search}`);
}

const byId = (id) => document.getElementById(id);
const elements = {
  dockerState: byId("dockerState"),
  dockerVersion: byId("dockerVersion"),
  containerCount: byId("containerCount"),
  healthyCount: byId("healthyCount"),
  queueCount: byId("queueCount"),
  profileSelect: byId("profileSelect"),
  profileTabs: byId("profileTabs"),
  profileBadge: byId("profileBadge"),
  envFileSelect: byId("envFileSelect"),
  rebuildOption: byId("rebuildOption"),
  noAiOption: byId("noAiOption"),
  primaryDeploy: byId("primaryDeploy"),
  categoryTabs: byId("categoryTabs"),
  actionGrid: byId("actionGrid"),
  serviceList: byId("serviceList"),
  terminalTitle: byId("terminalTitle"),
  terminalLines: byId("terminalLines"),
  jobStatus: byId("jobStatus"),
  cancelJob: byId("cancelJob"),
  clearLog: byId("clearLog"),
  jobHistory: byId("jobHistory"),
  refreshButton: byId("refreshButton"),
  dialog: byId("actionDialog"),
  actionForm: byId("actionForm"),
  modalIcon: byId("modalIcon"),
  modalEyebrow: byId("modalEyebrow"),
  modalTitle: byId("modalTitle"),
  modalDescription: byId("modalDescription"),
  dynamicFields: byId("dynamicFields"),
  confirmationBlock: byId("confirmationBlock"),
  confirmationPhrase: byId("confirmationPhrase"),
  confirmationInput: byId("confirmationInput"),
  confirmAction: byId("confirmAction"),
  toastRegion: byId("toastRegion"),
  artifactList: byId("artifactList"),
  backupList: byId("backupList"),
  reportList: byId("reportList"),
  releaseList: byId("releaseList"),
  readinessState: byId("readinessState"),
  readinessList: byId("readinessList"),
  refreshDelivery: byId("refreshDelivery"),
  tokenDialog: byId("tokenDialog"),
  tokenForm: byId("tokenForm"),
  tokenInput: byId("tokenInput"),
  tokenError: byId("tokenError"),
};

const iconGlyphs = {
  stethoscope: "⌁",
  activity: "∿",
  rocket: "↗",
  rotate: "↻",
  square: "■",
  package: "◇",
  "shield-check": "✓",
  terminal: ">_",
  database: "▱",
  "arrow-up": "↑",
  "triangle-alert": "!",
  trash: "×",
  smartphone: "▯",
  monitor: "▣",
  archive: "▤",
  tag: "◇",
  history: "◷",
  network: "⌘",
};

function requestAccessToken(message) {
  elements.tokenError.textContent = message;
  if (!state.tokenPrompt) {
    elements.tokenInput.value = "";
    state.tokenPrompt = new Promise((resolve) => {
      state.tokenResolver = resolve;
    });
    if (!elements.tokenDialog.open) elements.tokenDialog.showModal();
    window.setTimeout(() => elements.tokenInput.focus(), 0);
  }
  return state.tokenPrompt;
}

async function api(path, options = {}) {
  while (true) {
    const headers = new Headers(options.headers || {});
    const token = sessionStorage.getItem("im-deploy-token");
    if (token) headers.set("Authorization", `Bearer ${token}`);
    if (options.method && options.method !== "GET") {
      headers.set("X-Requested-With", "IM-Deploy-Console");
    }
    const response = await fetch(path, { ...options, headers });
    if (response.status !== 401) return response;
    sessionStorage.removeItem("im-deploy-token");
    await requestAccessToken(token ? "访问令牌无效，请重新输入。" : "请输入访问令牌以连接控制台。");
  }
}

async function apiJson(path, options = {}) {
  const response = await api(path, options);
  let payload = {};
  try { payload = await response.json(); } catch (_) { payload = {}; }
  if (!response.ok) throw new Error(payload.error || `请求失败 (${response.status})`);
  return payload;
}

function toast(message, error = false) {
  const node = document.createElement("div");
  node.className = `toast${error ? " error" : ""}`;
  node.textContent = message;
  elements.toastRegion.appendChild(node);
  window.setTimeout(() => node.remove(), 4200);
}

function setProfile(profile) {
  if (!state.catalog?.profiles.includes(profile)) return;
  state.profile = profile;
  localStorage.setItem("im-deploy-profile", profile);
  elements.profileSelect.value = profile;
  elements.profileBadge.textContent = profile.toUpperCase();
  elements.profileTabs.querySelectorAll("button").forEach((button) => {
    button.classList.toggle("active", button.dataset.profile === profile);
  });
  elements.primaryDeploy.querySelector("span:last-child").textContent = `部署 ${profile.toUpperCase()} 环境`;
  elements.noAiOption.disabled = profile === "prod";
  if (profile === "prod") elements.noAiOption.checked = false;
  refreshContainers();
}

function renderCatalog() {
  elements.envFileSelect.replaceChildren(new Option("默认 local.env", ""));
  for (const envFile of state.catalog.envFiles || []) {
    elements.envFileSelect.add(new Option(envFile, envFile));
  }
  renderActions();
  setProfile(state.catalog.profiles.includes(state.profile) ? state.profile : "sit");
}

function renderActions() {
  elements.actionGrid.replaceChildren();
  const actions = state.catalog.actions.filter((action) => {
    if (state.category === "all") return true;
    return action.category === state.category;
  });
  for (const action of actions) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `action-card${action.danger ? " danger" : ""}`;
    button.dataset.action = action.id;
    const icon = document.createElement("span");
    icon.className = "card-icon";
    icon.textContent = iconGlyphs[action.icon] || "◆";
    const title = document.createElement("strong");
    title.textContent = action.label;
    const description = document.createElement("p");
    description.textContent = action.description;
    const arrow = document.createElement("span");
    arrow.className = "card-arrow";
    arrow.textContent = "↗";
    button.append(icon, title, description, arrow);
    button.addEventListener("click", () => openActionDialog(action));
    elements.actionGrid.appendChild(button);
  }
}

function openActionDialog(action, initialOptions = {}) {
  state.pendingAction = { action, initialOptions };
  elements.modalIcon.textContent = iconGlyphs[action.icon] || "◆";
  elements.modalIcon.style.color = action.danger ? "var(--red)" : "var(--cyan)";
  elements.modalEyebrow.textContent = `${action.category.toUpperCase()} / ${state.profile.toUpperCase()}`;
  elements.modalTitle.textContent = action.label;
  elements.modalDescription.textContent = action.description;
  elements.dynamicFields.replaceChildren();
  elements.confirmationInput.value = "";
  buildDynamicFields(action, initialOptions);
  updateConfirmation(action.id, initialOptions);
  elements.dialog.showModal();
}

function buildDynamicFields(action, initial) {
  if (action.id === "deploy") {
    const group = checkboxGroup([
      ["rebuild", "强制重新构建", initial.rebuild ?? elements.rebuildOption.checked],
      ["no_ai", "跳过 AI 服务", initial.no_ai ?? elements.noAiOption.checked],
      ["no_build", "复用已有镜像", false],
    ]);
    group.querySelector('[data-field="no_ai"]').closest("label").classList.toggle("hidden", state.profile === "prod");
    group.querySelector('[data-field="no_build"]').closest("label").classList.toggle("hidden", state.profile !== "prod");
    elements.dynamicFields.appendChild(group);
  } else if (action.id === "restart") {
    elements.dynamicFields.appendChild(serviceCheckboxes());
  } else if (action.id === "build") {
    elements.dynamicFields.appendChild(checkboxGroup([
      ["clean", "清理后构建", false],
      ["docker_only", "仅 Docker 镜像", false],
      ["package_images", "打包镜像 tar", false],
    ]));
  } else if (action.id === "test") {
    elements.dynamicFields.appendChild(selectField("门禁级别", "level", state.catalog.testLevels, "fast"));
  } else if (action.id === "package_android" || action.id === "package_desktop") {
    elements.dynamicFields.appendChild(checkboxGroup([
      ["test_signing", "使用临时验收证书（非生产）", false],
    ]));
  } else if (action.id === "logs") {
    elements.dynamicFields.appendChild(selectField("服务", "service", state.catalog.logServices, "im-api-server"));
    elements.dynamicFields.appendChild(numberField("日志行数", "tail", 200, 1, 5000));
  } else if (action.id === "clean") {
    const field = selectField("清理目标", "target", state.catalog.cleanTargets, "work");
    field.querySelector("select").addEventListener("change", () => updateConfirmation("clean", collectOptions()));
    elements.dynamicFields.appendChild(field);
  } else if (action.id === "backup_create") {
    elements.dynamicFields.appendChild(textField("审计原因", "reason", "console"));
    elements.dynamicFields.appendChild(checkboxGroup([["test_key", "使用临时验收加密密钥", false]]));
  } else if (action.id === "backup_verify" || action.id === "backup_restore") {
    elements.dynamicFields.appendChild(textField("备份 ID", "backup_id", ""));
    const checks = [["test_key", "使用临时验收加密密钥", false]];
    if (action.id === "backup_restore") checks.push(["no_safety_backup", "跳过恢复前安全备份", false]);
    elements.dynamicFields.appendChild(checkboxGroup(checks));
  } else if (action.id === "release_deploy" || action.id === "release_rollback") {
    elements.dynamicFields.appendChild(textField("发布 ID", "release_id", ""));
  } else if (action.id === "remote_deploy" || action.id === "remote_rollback") {
    elements.dynamicFields.appendChild(textField("发布 ID", "release_id", ""));
  } else if (action.id === "remote_logs") {
    elements.dynamicFields.appendChild(selectField("服务", "service", state.catalog.services, "im-api-server"));
    elements.dynamicFields.appendChild(numberField("日志行数", "tail", 200, 1, 5000));
  }
}

function checkboxGroup(items) {
  const group = document.createElement("div");
  group.className = "check-list";
  for (const [name, labelText, checked] of items) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.dataset.field = name;
    input.checked = Boolean(checked);
    const text = document.createElement("span");
    text.textContent = labelText;
    label.append(input, text);
    group.appendChild(label);
  }
  return group;
}

function serviceCheckboxes() {
  const wrapper = document.createElement("div");
  const hint = document.createElement("label");
  hint.textContent = "选择服务（不选则重启 profile 默认服务）";
  const group = document.createElement("div");
  group.className = "check-list";
  for (const service of state.catalog.services) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.dataset.service = service;
    const text = document.createElement("span");
    text.textContent = service.replace(/^im-/, "");
    label.append(input, text);
    group.appendChild(label);
  }
  wrapper.append(hint, group);
  return wrapper;
}

function selectField(labelText, name, choices, selected) {
  const label = document.createElement("label");
  label.textContent = labelText;
  const select = document.createElement("select");
  select.dataset.field = name;
  for (const choice of choices) select.add(new Option(choice, choice, false, choice === selected));
  label.appendChild(select);
  return label;
}

function numberField(labelText, name, value, min, max) {
  const label = document.createElement("label");
  label.textContent = labelText;
  const input = document.createElement("input");
  input.type = "number";
  input.dataset.field = name;
  input.value = value;
  input.min = min;
  input.max = max;
  label.appendChild(input);
  return label;
}

function textField(labelText, name, value) {
  const label = document.createElement("label");
  label.textContent = labelText;
  const input = document.createElement("input");
  input.type = "text";
  input.dataset.field = name;
  input.value = value;
  input.autocomplete = "off";
  label.appendChild(input);
  return label;
}

function collectOptions() {
  const options = {};
  elements.dynamicFields.querySelectorAll("[data-field]").forEach((field) => {
    if (field.type === "checkbox") options[field.dataset.field] = field.checked;
    else if (field.type === "number") options[field.dataset.field] = Number(field.value);
    else options[field.dataset.field] = field.value;
  });
  const services = [...elements.dynamicFields.querySelectorAll("[data-service]:checked")].map((input) => input.dataset.service);
  if (services.length) options.services = services;
  return options;
}

function confirmationFor(action, options) {
  if (action === "deploy" && state.profile === "prod") return "DEPLOY PROD";
  if (action === "db_reset") return `RESET ${state.profile.toUpperCase()} DATABASE`;
  if (action === "clean") return `CLEAN ${(options.target || "work").toUpperCase()}`;
  if (action === "backup_restore" && options.backup_id) return `RESTORE ${options.backup_id}`;
  if (action === "release_deploy" && options.release_id) return `DEPLOY RELEASE ${options.release_id}`;
  if (action === "release_rollback" && options.release_id) return `ROLLBACK RELEASE ${options.release_id}`;
  if (action === "remote_deploy" && options.release_id) return `REMOTE DEPLOY ${options.release_id}`;
  if (action === "remote_rollback" && options.release_id) return `REMOTE ROLLBACK ${options.release_id}`;
  return null;
}

function updateConfirmation(action, options) {
  const phrase = confirmationFor(action, options);
  elements.confirmationBlock.classList.toggle("hidden", !phrase);
  elements.confirmationPhrase.textContent = phrase || "";
  elements.confirmAction.textContent = phrase ? "确认并执行" : "开始执行";
}

async function startAction(action, options = {}, confirmation = null) {
  const body = { action, profile: state.profile, options };
  if (elements.envFileSelect.value) body.envFile = elements.envFileSelect.value;
  if (confirmation) body.confirmation = confirmation;
  const payload = await apiJson("/api/jobs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  state.activeJob = payload.job;
  resetTerminal(`${labelForAction(action)} · ${state.profile.toUpperCase()}`);
  updateJobState(payload.job);
  streamJob(payload.job.id, 0);
  refreshJobs();
  toast(`任务 ${payload.job.id.slice(0, 8)} 已加入队列`);
}

function labelForAction(action) {
  return state.catalog.actions.find((item) => item.id === action)?.label || action;
}

async function streamJob(jobId, after) {
  if (state.activeStream) state.activeStream.abort();
  const controller = new AbortController();
  state.activeStream = controller;
  state.streamCursor = after;
  try {
    while (!controller.signal.aborted) {
      const response = await api(`/api/jobs/${jobId}/events?after=${state.streamCursor}`, { signal: controller.signal });
      if (!response.ok || !response.body) throw new Error(`日志流连接失败 (${response.status})`);
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split("\n\n");
        buffer = frames.pop() || "";
        for (const frame of frames) handleEventFrame(frame);
      }
      if (["succeeded", "failed", "cancelled", "interrupted"].includes(state.activeJob?.status)) break;
      await new Promise((resolve) => window.setTimeout(resolve, 1000));
    }
  } catch (error) {
    if (error.name !== "AbortError" && !controller.signal.aborted) {
      toast(`${error.message}，正在续传`, true);
      await new Promise((resolve) => window.setTimeout(resolve, 1200));
      if (state.activeStream === controller) return streamJob(jobId, state.streamCursor);
    }
  } finally {
    if (state.activeStream === controller) state.activeStream = null;
    refreshJobs();
    refreshContainers();
  }
}

function handleEventFrame(frame) {
  let event = "message";
  let data = "";
  for (const line of frame.split("\n")) {
    if (line.startsWith("event: ")) event = line.slice(7);
    if (line.startsWith("data: ")) data += line.slice(6);
  }
  if (!data) return;
  try {
    const payload = JSON.parse(data);
    if (event === "log") {
      appendLog(payload.line);
      if (Number.isInteger(payload.sequence)) state.streamCursor = Math.max(state.streamCursor, payload.sequence);
    } else if (event === "state") {
      state.activeJob = payload;
      updateJobState(payload);
    }
  } catch (_) { /* ignore malformed stream frames */ }
}

function resetTerminal(title) {
  elements.terminalTitle.textContent = title;
  elements.terminalLines.replaceChildren();
  state.lineCount = 0;
}

async function streamServiceLogs(service) {
  if (!state.catalog.logServices.includes(service)) return;
  if (state.activeStream) state.activeStream.abort();
  const controller = new AbortController();
  state.activeStream = controller;
  state.activeJob = null;
  resetTerminal(`${service} · ${state.profile.toUpperCase()} · 实时日志`);
  elements.jobStatus.textContent = "LIVE";
  elements.jobStatus.className = "job-status running";
  elements.cancelJob.disabled = true;
  while (!controller.signal.aborted) {
    try {
      const response = await api(
        `/api/service-logs?profile=${encodeURIComponent(state.profile)}&service=${encodeURIComponent(service)}&tail=300`,
        { signal: controller.signal },
      );
      if (!response.ok || !response.body) throw new Error(`服务日志连接失败 (${response.status})`);
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split("\n\n");
        buffer = frames.pop() || "";
        for (const frame of frames) {
          const parsed = parseEventFrame(frame);
          if (parsed.event === "log") appendLog(parsed.payload?.line || "");
        }
      }
    } catch (error) {
      if (error.name !== "AbortError") toast(`${error.message}，正在重连`, true);
    }
    if (!controller.signal.aborted) await new Promise((resolve) => window.setTimeout(resolve, 1200));
  }
}

function parseEventFrame(frame) {
  let event = "message";
  let data = "";
  for (const line of frame.split("\n")) {
    if (line.startsWith("event: ")) event = line.slice(7);
    if (line.startsWith("data: ")) data += line.slice(6);
  }
  try { return { event, payload: data ? JSON.parse(data) : null }; }
  catch (_) { return { event, payload: null }; }
}

function appendLog(line) {
  state.lineCount += 1;
  const item = document.createElement("li");
  const number = document.createElement("span");
  number.className = "line-number";
  number.textContent = String(state.lineCount);
  const content = document.createElement("span");
  content.className = "line-content";
  const lower = String(line).toLowerCase();
  if (lower.includes("error") || lower.includes("failed") || lower.includes("fatal")) content.classList.add("error");
  if (lower.includes("pass") || lower.includes("healthy") || lower.includes("complete")) content.classList.add("success");
  content.textContent = line || " ";
  item.append(number, content);
  elements.terminalLines.appendChild(item);
  while (elements.terminalLines.children.length > 4000) elements.terminalLines.firstElementChild.remove();
  const body = elements.terminalLines.parentElement;
  body.scrollTop = body.scrollHeight;
}

function updateJobState(job) {
  const status = job?.status || "idle";
  elements.jobStatus.textContent = status.toUpperCase();
  elements.jobStatus.className = `job-status ${status}`;
  elements.cancelJob.disabled = !["queued", "running"].includes(status);
}

async function cancelActiveJob() {
  if (!state.activeJob || !["queued", "running"].includes(state.activeJob.status)) return;
  try {
    const payload = await apiJson(`/api/jobs/${state.activeJob.id}/cancel`, { method: "POST" });
    updateJobState(payload.job);
    toast("已发送取消信号");
  } catch (error) { toast(error.message, true); }
}

async function refreshHealth() {
  try {
    const health = await apiJson("/api/health");
    elements.dockerState.className = `status-pill ${health.docker.reachable ? "online" : "offline"}`;
    elements.dockerState.querySelector("span:last-child").textContent = health.docker.reachable ? "Docker 已连接" : "Docker 不可用";
    elements.dockerVersion.textContent = health.docker.version || "—";
  } catch (error) {
    elements.dockerState.className = "status-pill offline";
    elements.dockerState.querySelector("span:last-child").textContent = "控制台离线";
    elements.dockerVersion.textContent = "—";
    toast(error.message, true);
  }
}

async function refreshContainers() {
  try {
    const payload = await apiJson(`/api/containers?profile=${encodeURIComponent(state.profile)}`);
    renderContainers(payload.containers || []);
  } catch (error) {
    elements.serviceList.innerHTML = "";
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = error.message;
    elements.serviceList.appendChild(empty);
  }
}

function renderContainers(containers) {
  elements.containerCount.textContent = String(containers.length);
  const healthy = containers.filter((item) => /healthy/i.test(item.status) || (item.state === "running" && !/unhealthy/i.test(item.status))).length;
  elements.healthyCount.textContent = String(healthy);
  elements.serviceList.replaceChildren();
  if (!containers.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = `${state.profile.toUpperCase()} 尚未运行任何容器`;
    elements.serviceList.appendChild(empty);
    return;
  }
  for (const container of containers) {
    const item = document.createElement("div");
    item.className = `service-item ${container.state || "unknown"}`;
    const dot = document.createElement("span");
    dot.className = "service-dot";
    const content = document.createElement("div");
    const name = document.createElement("div");
    name.className = "service-name";
    const label = document.createElement("span");
    label.textContent = container.service || container.name;
    const stateNode = document.createElement("span");
    stateNode.className = "service-state";
    stateNode.textContent = container.state || "unknown";
    name.append(label, stateNode);
    const detail = document.createElement("div");
    detail.className = "service-detail";
    const metric = state.metrics.get(container.name) || state.metrics.get(container.id);
    const deep = container.deepHealth?.status ? `deep:${container.deepHealth.status}` : "";
    const usage = metric ? `${metric.cpu} · ${metric.memory}` : "";
    detail.textContent = [container.status || container.ports || "—", usage, deep, `restarts:${container.restartCount || 0}`].filter(Boolean).join(" · ");
    content.append(name, detail);
    item.append(dot, content);
    if (state.catalog.logServices.includes(container.service)) {
      item.classList.add("clickable");
      item.tabIndex = 0;
      item.title = "点击查看实时日志";
      item.addEventListener("click", () => streamServiceLogs(container.service));
      item.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") streamServiceLogs(container.service);
      });
    }
    elements.serviceList.appendChild(item);
  }
}

async function refreshDeliveryCenter() {
  try {
    const [readiness, artifacts, reports, backups, releases, metrics] = await Promise.all([
      apiJson("/api/readiness"), apiJson("/api/artifacts"), apiJson("/api/reports"),
      apiJson("/api/backups"), apiJson("/api/releases"), apiJson("/api/metrics"),
    ]);
    state.metrics = new Map();
    for (const sample of metrics.containers || []) {
      state.metrics.set(sample.name, sample);
      state.metrics.set(sample.id, sample);
    }
    renderReadiness(readiness.checks || {});
    renderResources(elements.artifactList, artifacts.artifacts || [], "暂无客户端产物", (item) => ({
      title: item.name,
      meta: `${item.version || "—"} · ${formatBytes(item.size)} · ${item.signatureStatus || "未标记签名"}`,
      detail: `${(item.sha256 || "").slice(0, 16)}… · ${item.commit || "unknown"}`,
      download: item.downloadUrl,
    }));
    renderResources(elements.backupList, backups.backups || [], "暂无数据库备份", (item) => ({
      title: item.id,
      meta: `${formatBytes(item.size)} · ${item.encrypted ? "已加密" : "未加密"} · ${item.verified ? "已校验" : "未校验"}`,
      detail: item.createdAt || "—",
      download: item.downloadUrl,
    }));
    renderResources(elements.reportList, reports.reports || [], "暂无质量报告", (item) => ({
      title: item.path,
      meta: `${formatBytes(item.size)} · ${formatDate(new Date(item.modifiedAt * 1000).toISOString())}`,
      detail: "",
      download: item.downloadUrl,
    }));
    renderResources(elements.releaseList, (releases.releases || []).filter((item) => item.id), "暂无发布记录", (item) => ({
      title: item.id,
      meta: `${item.status || "unknown"} · ${(item.commit || "").slice(0, 12)}`,
      detail: item.createdAt || item.deployedAt || "—",
    }));
    renderContainers((await apiJson(`/api/containers?profile=${encodeURIComponent(state.profile)}`)).containers || []);
  } catch (error) { toast(error.message, true); }
}

function renderReadiness(checks) {
  const entries = Object.entries(checks);
  const ready = entries.length > 0 && entries.every(([, item]) => item.status === "pass");
  elements.readinessState.textContent = ready ? "READY" : "NOT READY";
  elements.readinessState.className = `job-status ${ready ? "succeeded" : "failed"}`;
  elements.readinessList.replaceChildren();
  for (const [name, item] of entries) {
    const row = document.createElement("div");
    row.className = "readiness-row";
    const label = document.createElement("span");
    label.textContent = name;
    const result = document.createElement("strong");
    result.className = item.status === "pass" ? "pass" : "not-ready";
    result.textContent = item.status;
    row.append(label, result);
    elements.readinessList.appendChild(row);
  }
}

function renderResources(root, items, emptyText, mapper) {
  root.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = emptyText;
    root.appendChild(empty);
    return;
  }
  for (const item of items.slice(0, 100)) {
    const view = mapper(item);
    const row = document.createElement("div");
    row.className = "resource-item";
    const copy = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = view.title;
    const meta = document.createElement("span");
    meta.textContent = view.meta;
    const detail = document.createElement("small");
    detail.textContent = view.detail || "";
    copy.append(title, meta, detail);
    row.appendChild(copy);
    if (view.download) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "download-button";
      button.textContent = "下载";
      button.addEventListener("click", () => downloadAuthenticated(view.download, view.title));
      row.appendChild(button);
    }
    root.appendChild(row);
  }
}

async function downloadAuthenticated(url, name) {
  try {
    const response = await api(url);
    if (!response.ok) throw new Error(`下载失败 (${response.status})`);
    const blobUrl = URL.createObjectURL(await response.blob());
    const anchor = document.createElement("a");
    anchor.href = blobUrl;
    anchor.download = name;
    anchor.click();
    window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
  } catch (error) { toast(error.message, true); }
}

function formatBytes(value) {
  const bytes = Number(value) || 0;
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
}

async function refreshJobs() {
  try {
    const payload = await apiJson("/api/jobs?limit=30");
    renderJobs(payload.jobs || []);
  } catch (error) { toast(error.message, true); }
}

function renderJobs(jobs) {
  elements.queueCount.textContent = String(jobs.filter((job) => ["queued", "running"].includes(job.status)).length);
  elements.jobHistory.replaceChildren();
  if (!jobs.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 6;
    cell.className = "empty-cell";
    cell.textContent = "暂无任务记录";
    row.appendChild(cell);
    elements.jobHistory.appendChild(row);
    return;
  }
  for (const job of jobs) {
    const row = document.createElement("tr");
    row.append(
      tableCell(labelForAction(job.action)),
      tableCell(job.profile.toUpperCase()),
      statusCell(job.status),
      tableCell(formatDate(job.startedAt || job.createdAt)),
      tableCell(duration(job)),
    );
    const actionCell = document.createElement("td");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "history-link";
    button.textContent = "查看输出";
    button.addEventListener("click", () => {
      state.activeJob = job;
      resetTerminal(`${labelForAction(job.action)} · ${job.profile.toUpperCase()}`);
      updateJobState(job);
      streamJob(job.id, 0);
    });
    actionCell.appendChild(button);
    row.appendChild(actionCell);
    elements.jobHistory.appendChild(row);
  }
}

function tableCell(text) {
  const cell = document.createElement("td");
  cell.textContent = text;
  return cell;
}

function statusCell(status) {
  const cell = document.createElement("td");
  const badge = document.createElement("span");
  badge.className = `table-status ${status}`;
  badge.textContent = status;
  cell.appendChild(badge);
  return cell;
}

function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : new Intl.DateTimeFormat("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }).format(date);
}

function duration(job) {
  if (!job.startedAt) return "—";
  const start = new Date(job.startedAt).getTime();
  const end = job.finishedAt ? new Date(job.finishedAt).getTime() : Date.now();
  if (!Number.isFinite(start) || !Number.isFinite(end)) return "—";
  const seconds = Math.max(0, Math.round((end - start) / 1000));
  if (seconds < 60) return `${seconds}s`;
  return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
}

async function refreshAll() {
  await Promise.allSettled([refreshHealth(), refreshContainers(), refreshJobs(), refreshDeliveryCenter()]);
}

function wireEvents() {
  elements.tokenDialog.addEventListener("cancel", (event) => event.preventDefault());
  elements.tokenForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const supplied = elements.tokenInput.value.trim();
    if (supplied.length < 32) {
      elements.tokenError.textContent = "令牌格式无效，请输入完整访问令牌。";
      elements.tokenInput.focus();
      return;
    }
    sessionStorage.setItem("im-deploy-token", supplied);
    elements.tokenDialog.close();
    const resolve = state.tokenResolver;
    state.tokenPrompt = null;
    state.tokenResolver = null;
    if (resolve) resolve(supplied);
  });
  elements.profileTabs.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-profile]");
    if (button) setProfile(button.dataset.profile);
  });
  elements.categoryTabs.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-category]");
    if (!button) return;
    state.category = button.dataset.category;
    elements.categoryTabs.querySelectorAll("button").forEach((item) => item.classList.toggle("active", item === button));
    renderActions();
  });
  elements.primaryDeploy.addEventListener("click", () => {
    const action = state.catalog.actions.find((item) => item.id === "deploy");
    openActionDialog(action, { rebuild: elements.rebuildOption.checked, no_ai: elements.noAiOption.checked });
  });
  elements.refreshButton.addEventListener("click", refreshAll);
  elements.refreshDelivery.addEventListener("click", refreshDeliveryCenter);
  elements.cancelJob.addEventListener("click", cancelActiveJob);
  elements.clearLog.addEventListener("click", () => resetTerminal("任务输出"));
  elements.actionForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (event.submitter?.value === "cancel") {
      elements.dialog.close();
      return;
    }
    const action = state.pendingAction?.action;
    if (!action) return;
    const options = collectOptions();
    const phrase = confirmationFor(action.id, options);
    if (phrase && elements.confirmationInput.value !== phrase) {
      toast(`请输入准确确认短语：${phrase}`, true);
      elements.confirmationInput.focus();
      return;
    }
    elements.confirmAction.disabled = true;
    try {
      await startAction(action.id, options, phrase);
      elements.dialog.close();
    } catch (error) {
      toast(error.message, true);
    } finally {
      elements.confirmAction.disabled = false;
    }
  });
  elements.dynamicFields.addEventListener("input", () => {
    if (state.pendingAction?.action) {
      updateConfirmation(state.pendingAction.action.id, collectOptions());
    }
  });
}

async function initialize() {
  wireEvents();
  try {
    state.catalog = await apiJson("/api/catalog");
    renderCatalog();
    await refreshAll();
    window.setInterval(() => Promise.allSettled([refreshContainers(), refreshJobs()]), 8000);
    window.setInterval(refreshHealth, 30000);
  } catch (error) {
    toast(error.message, true);
  }
}

initialize();
