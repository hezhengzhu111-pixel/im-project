"use strict";

const state = {
  catalog: null,
  profile: localStorage.getItem("im-deploy-profile") || "local",
  view: sessionStorage.getItem("im-deploy-view") || "overview",
  deployMode: "deploy",
  operationsTab: "services",
  containers: [],
  metrics: new Map(),
  selectedRebuild: new Set(),
  pendingAction: null,
  activeJob: null,
  activeStream: null,
  streamCursor: 0,
  lineCount: 0,
  tokenPrompt: null,
  tokenResolver: null,
  restoredActiveJob: false,
};

const actionCopy = {
  doctor: ["环境检查", "检查 Python、Docker、运行配置、路径与源码污染。"],
  diagnose: ["生产诊断", "汇总工具链、密钥、门禁、清单、远程目标与生产就绪状态。"],
  status: ["服务状态", "读取当前环境的 Compose 服务状态。"],
  deploy: ["部署环境", "执行预检、数据库、构建、启动与健康检查。"],
  restart: ["重启服务", "重启选中的应用服务；未选择时重启当前环境默认服务。"],
  stop: ["停止环境", "停止当前环境的运行服务并保留数据卷。"],
  build: ["构建交付物", "构建后端、Flutter、AI 与 Docker 交付物。"],
  package_android: ["打包 Android", "生成包含双 ABI Rust FFI 的签名通用 APK。"],
  package_desktop: ["打包 Windows", "构建桌面端并生成签名 Inno Setup 安装器。"],
  test: ["运行质量门禁", "执行 fast、full、SIT 或 release 统一门禁。"],
  logs: ["实时服务日志", "持续读取白名单服务的宿主归档日志。"],
  db_check: ["数据库检查", "检查 MySQL、schema、迁移与最小权限账户。"],
  db_migrate: ["执行迁移", "按顺序应用尚未执行的数据库迁移。"],
  db_reset: ["完全重置数据库", "删除当前环境业务数据并重新初始化。"],
  backup_create: ["创建备份", "导出数据库、校验完整性；生产环境强制加密。"],
  backup_verify: ["验证备份", "验证文件哈希、加密认证标签与 gzip 完整性。"],
  backup_restore: ["恢复备份", "受控恢复数据库，默认先创建安全备份。"],
  release_prepare: ["准备发布", "绑定 commit、门禁证据、镜像 digest 与产物校验和。"],
  release_history: ["发布历史", "读取不可变发布、部署与回滚记录。"],
  release_deploy: ["生产发布", "部署门禁通过且 digest 固定的发布。"],
  release_rollback: ["应用回滚", "切换到指定不可变历史发布。"],
  remote_check: ["远程检查", "验证固定主机指纹、专用用户、Docker 与 Compose。"],
  remote_status: ["远程状态", "读取登记 Linux 生产机的服务状态。"],
  remote_logs: ["远程日志", "读取白名单应用服务的有限行日志。"],
  remote_deploy: ["远程部署", "上传并激活指定不可变发布。"],
  remote_rollback: ["远程回滚", "在登记 Linux 目标激活历史发布。"],
  clean: ["清理运行数据", "清理指定 build/runtime 产物；部分范围会删除数据。"],
};

const serviceLabels = {
  "im-mysql": "MySQL 数据库",
  "im-redis": "主 Redis",
  "im-redis-private-hot": "私聊热 Redis",
  "im-redis-group-hot": "群聊热 Redis",
  "im-files-init": "文件目录初始化",
  "im-server": "IM Server",
  "im-api-server": "API Server",
  "im-frontend": "Web 前端",
  "im-admin-server": "Admin Server",
  "im-spring-ai": "AI 工作节点",
};

const pageCopy = {
  overview: ["环境概览", "查看健康状态与最近任务"],
  deploy: ["部署", "启动环境或按服务定向重建"],
  delivery: ["交付", "构建、门禁、客户端打包与下载"],
  operations: ["运维", "服务日志、数据库、发布与审计"],
};

const fragmentToken = new URLSearchParams(window.location.hash.slice(1)).get("token");
if (fragmentToken) {
  sessionStorage.setItem("im-deploy-token", fragmentToken);
  history.replaceState(null, "", window.location.pathname + window.location.search);
}

const byId = (id) => document.getElementById(id);
const elements = {
  pageTitle: byId("pageTitle"),
  pageSubtitle: byId("pageSubtitle"),
  profileSelect: byId("profileSelect"),
  envFileSelect: byId("envFileSelect"),
  dockerState: byId("dockerState"),
  dockerVersion: byId("dockerVersion"),
  containerCount: byId("containerCount"),
  healthyCount: byId("healthyCount"),
  queueCount: byId("queueCount"),
  containerSummary: byId("containerSummary"),
  healthSummary: byId("healthSummary"),
  queueSummary: byId("queueSummary"),
  profileBadge: byId("profileBadge"),
  refreshButton: byId("refreshButton"),
  refreshDelivery: byId("refreshDelivery"),
  primaryDeploy: byId("primaryDeploy"),
  noBuildOption: byId("noBuildOption"),
  noAiOption: byId("noAiOption"),
  fullDeployPanel: byId("fullDeployPanel"),
  selectiveRebuildPanel: byId("selectiveRebuildPanel"),
  rebuildAvailability: byId("rebuildAvailability"),
  rebuildServiceGrid: byId("rebuildServiceGrid"),
  databaseDanger: byId("databaseDanger"),
  selectionCount: byId("selectionCount"),
  selectionHint: byId("selectionHint"),
  rebuildPlanButton: byId("rebuildPlanButton"),
  artifactList: byId("artifactList"),
  reportList: byId("reportList"),
  backupList: byId("backupList"),
  releaseList: byId("releaseList"),
  readinessState: byId("readinessState"),
  readinessList: byId("readinessList"),
  jobHistory: byId("jobHistory"),
  auditHistory: byId("auditHistory"),
  recentFailure: byId("recentFailure"),
  taskToggle: byId("taskToggle"),
  taskBadge: byId("taskBadge"),
  taskDrawer: byId("taskDrawer"),
  drawerBackdrop: byId("drawerBackdrop"),
  closeDrawer: byId("closeDrawer"),
  terminalTitle: byId("terminalTitle"),
  terminalLines: byId("terminalLines"),
  jobStatus: byId("jobStatus"),
  jobPhase: byId("jobPhase"),
  jobProgress: byId("jobProgress"),
  jobProgressBar: byId("jobProgressBar"),
  cancelJob: byId("cancelJob"),
  clearLog: byId("clearLog"),
  actionDialog: byId("actionDialog"),
  actionForm: byId("actionForm"),
  modalEyebrow: byId("modalEyebrow"),
  modalTitle: byId("modalTitle"),
  modalDescription: byId("modalDescription"),
  dynamicFields: byId("dynamicFields"),
  confirmationBlock: byId("confirmationBlock"),
  confirmationPhrase: byId("confirmationPhrase"),
  confirmationInput: byId("confirmationInput"),
  confirmAction: byId("confirmAction"),
  rebuildDialog: byId("rebuildDialog"),
  rebuildForm: byId("rebuildForm"),
  rebuildSelectedPlan: byId("rebuildSelectedPlan"),
  rebuildUntouchedPlan: byId("rebuildUntouchedPlan"),
  rebuildPhases: byId("rebuildPhases"),
  rebuildDependencyError: byId("rebuildDependencyError"),
  rebuildConfirmationBlock: byId("rebuildConfirmationBlock"),
  rebuildConfirmationInput: byId("rebuildConfirmationInput"),
  confirmRebuild: byId("confirmRebuild"),
  tokenDialog: byId("tokenDialog"),
  tokenForm: byId("tokenForm"),
  tokenInput: byId("tokenInput"),
  tokenError: byId("tokenError"),
  toastRegion: byId("toastRegion"),
};

function requestAccessToken(message) {
  elements.tokenError.textContent = message || "";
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

async function api(path, options) {
  const requestOptions = options || {};
  while (true) {
    const headers = new Headers(requestOptions.headers || {});
    const token = sessionStorage.getItem("im-deploy-token");
    if (token) headers.set("Authorization", "Bearer " + token);
    if (requestOptions.method && requestOptions.method !== "GET") {
      headers.set("X-Requested-With", "IM-Deploy-Console");
    }
    const response = await fetch(path, Object.assign({}, requestOptions, { headers: headers }));
    if (response.status !== 401) return response;
    sessionStorage.removeItem("im-deploy-token");
    await requestAccessToken(token ? "访问令牌无效，请重新输入。" : "请输入访问令牌以连接控制台。");
  }
}

async function apiJson(path, options) {
  const response = await api(path, options);
  let payload = {};
  try {
    payload = await response.json();
  } catch (_) {
    payload = {};
  }
  if (!response.ok) throw new Error(payload.error || "请求失败 (" + response.status + ")");
  return payload;
}

function toast(message, kind) {
  const node = document.createElement("div");
  node.className = "toast" + (kind ? " " + kind : "");
  node.textContent = message;
  elements.toastRegion.appendChild(node);
  window.setTimeout(() => node.remove(), 4400);
}

function setView(view) {
  if (!pageCopy[view]) return;
  state.view = view;
  sessionStorage.setItem("im-deploy-view", view);
  document.querySelectorAll("[data-view]").forEach((button) => {
    button.classList.toggle("active", button.dataset.view === view);
  });
  document.querySelectorAll("[data-page]").forEach((page) => {
    page.classList.toggle("active", page.dataset.page === view);
  });
  elements.pageTitle.textContent = pageCopy[view][0];
  elements.pageSubtitle.textContent = pageCopy[view][1];
}

function setDeployMode(mode) {
  if (!["deploy", "rebuild"].includes(mode)) return;
  state.deployMode = mode;
  document.querySelectorAll("[data-deploy-mode]").forEach((button) => {
    button.classList.toggle("active", button.dataset.deployMode === mode);
  });
  elements.fullDeployPanel.classList.toggle("active", mode === "deploy");
  elements.selectiveRebuildPanel.classList.toggle("active", mode === "rebuild");
}

function setOperationsTab(tab) {
  if (!["services", "database", "release", "audit"].includes(tab)) return;
  state.operationsTab = tab;
  document.querySelectorAll("[data-operations-tab]").forEach((button) => {
    button.classList.toggle("active", button.dataset.operationsTab === tab);
  });
  document.querySelectorAll("[data-operation-panel]").forEach((panel) => {
    panel.classList.toggle("active", panel.dataset.operationPanel === tab);
  });
}

function openDeploy(mode) {
  setView("deploy");
  setDeployMode(mode);
}

function openOperations(tab) {
  setView("operations");
  setOperationsTab(tab);
}

function setProfile(profile) {
  if (!state.catalog || !state.catalog.profiles.includes(profile)) return;
  state.profile = profile;
  localStorage.setItem("im-deploy-profile", profile);
  elements.profileSelect.value = profile;
  elements.profileBadge.textContent = profile.toUpperCase() + " 运行状态";
  elements.primaryDeploy.textContent = "部署 " + profile.toUpperCase() + " 环境";
  elements.noAiOption.disabled = profile === "prod";
  elements.noBuildOption.disabled = profile !== "prod";
  if (profile === "prod") elements.noAiOption.checked = false;
  if (profile !== "prod") elements.noBuildOption.checked = false;
  state.selectedRebuild.clear();
  renderRebuildServices();
  refreshContainers();
}

function renderCatalog() {
  elements.envFileSelect.replaceChildren(new Option("默认配置", ""));
  for (const envFile of state.catalog.envFiles || []) {
    elements.envFileSelect.add(new Option(envFile, envFile));
  }
  setView(pageCopy[state.view] ? state.view : "overview");
  setProfile(state.catalog.profiles.includes(state.profile) ? state.profile : "local");
}

function actionMeta(actionId) {
  const catalogItem = state.catalog.actions.find((item) => item.id === actionId) || { id: actionId };
  const copy = actionCopy[actionId] || [actionId, ""];
  return Object.assign({}, catalogItem, { label: copy[0], description: copy[1] });
}

function labelForAction(actionId) {
  return (actionCopy[actionId] || [actionId])[0];
}

function labelForService(serviceId) {
  return serviceLabels[serviceId] || serviceId.replace(/^im-/, "");
}

function openActionDialog(actionId, initialOptions) {
  const action = actionMeta(actionId);
  state.pendingAction = { action: action, initialOptions: Object.assign({}, initialOptions || {}) };
  elements.modalEyebrow.textContent = state.profile.toUpperCase() + " · 确认操作";
  elements.modalTitle.textContent = action.label;
  elements.modalDescription.textContent = action.description;
  elements.dynamicFields.replaceChildren();
  elements.confirmationInput.value = "";
  buildDynamicFields(action);
  updateConfirmation(action.id, Object.assign({}, state.pendingAction.initialOptions, collectOptions()));
  elements.actionDialog.showModal();
}

function buildDynamicFields(action) {
  if (action.id === "restart") {
    const wrapper = document.createElement("div");
    const title = document.createElement("span");
    title.textContent = "选择应用服务（不选则使用环境默认服务）";
    wrapper.appendChild(title);
    wrapper.appendChild(checkboxGroup((state.catalog.services || []).map((service) => [service, labelForService(service), false]), true));
    elements.dynamicFields.appendChild(wrapper);
  } else if (action.id === "build") {
    elements.dynamicFields.appendChild(checkboxGroup([
      ["clean", "清理后构建", false],
      ["docker_only", "仅构建 Docker 镜像", false],
      ["package_images", "导出镜像 tar", false],
    ]));
  } else if (action.id === "test") {
    elements.dynamicFields.appendChild(selectField("门禁级别", "level", state.catalog.testLevels || [], "fast"));
  } else if (action.id === "package_android" || action.id === "package_desktop") {
    elements.dynamicFields.appendChild(checkboxGroup([["test_signing", "使用临时验收证书（非生产）", false]]));
  } else if (action.id === "logs") {
    elements.dynamicFields.appendChild(selectField("服务", "service", state.catalog.logServices || [], "im-api-server", labelForService));
    elements.dynamicFields.appendChild(numberField("初始日志行数", "tail", 300, 1, 5000));
  } else if (action.id === "clean") {
    elements.dynamicFields.appendChild(selectField("清理范围", "target", state.catalog.cleanTargets || [], "work"));
  } else if (action.id === "backup_create") {
    elements.dynamicFields.appendChild(textField("审计原因", "reason", "console"));
    elements.dynamicFields.appendChild(checkboxGroup([["test_key", "使用临时验收加密密钥", false]]));
  } else if (action.id === "backup_verify" || action.id === "backup_restore") {
    elements.dynamicFields.appendChild(textField("备份 ID", "backup_id", ""));
    const checks = [["test_key", "使用临时验收加密密钥", false]];
    if (action.id === "backup_restore") checks.push(["no_safety_backup", "跳过恢复前安全备份", false]);
    elements.dynamicFields.appendChild(checkboxGroup(checks));
  } else if (["release_deploy", "release_rollback", "remote_deploy", "remote_rollback"].includes(action.id)) {
    elements.dynamicFields.appendChild(textField("发布 ID", "release_id", ""));
  } else if (action.id === "remote_logs") {
    elements.dynamicFields.appendChild(selectField("服务", "service", state.catalog.services || [], "im-api-server", labelForService));
    elements.dynamicFields.appendChild(numberField("日志行数", "tail", 200, 1, 5000));
  }
}

function checkboxGroup(items, services) {
  const group = document.createElement("div");
  group.className = "dynamic-fields";
  for (const item of items) {
    const label = document.createElement("label");
    label.className = "checkbox-field";
    const input = document.createElement("input");
    input.type = "checkbox";
    if (services) input.dataset.service = item[0];
    else input.dataset.field = item[0];
    input.checked = Boolean(item[2]);
    const text = document.createElement("span");
    text.textContent = item[1];
    label.append(input, text);
    group.appendChild(label);
  }
  return group;
}

function selectField(labelText, name, choices, selected, labeler) {
  const label = document.createElement("label");
  label.textContent = labelText;
  const select = document.createElement("select");
  select.dataset.field = name;
  for (const choice of choices) {
    select.add(new Option(labeler ? labeler(choice) : choice, choice, false, choice === selected));
  }
  label.appendChild(select);
  return label;
}

function numberField(labelText, name, value, min, max) {
  const label = document.createElement("label");
  label.textContent = labelText;
  const input = document.createElement("input");
  input.type = "number";
  input.dataset.field = name;
  input.value = String(value);
  input.min = String(min);
  input.max = String(max);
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
  const services = Array.from(elements.dynamicFields.querySelectorAll("[data-service]:checked")).map((input) => input.dataset.service);
  if (services.length) options.services = services;
  return options;
}

function confirmationFor(action, options) {
  if (action === "deploy" && state.profile === "prod") return "DEPLOY PROD";
  if (action === "db_reset") return "RESET " + state.profile.toUpperCase() + " DATABASE";
  if (action === "clean") return "CLEAN " + (options.target || "work").toUpperCase();
  if (action === "backup_restore" && options.backup_id) return "RESTORE " + options.backup_id;
  if (action === "release_deploy" && options.release_id) return "DEPLOY RELEASE " + options.release_id;
  if (action === "release_rollback" && options.release_id) return "ROLLBACK RELEASE " + options.release_id;
  if (action === "remote_deploy" && options.release_id) return "REMOTE DEPLOY " + options.release_id;
  if (action === "remote_rollback" && options.release_id) return "REMOTE ROLLBACK " + options.release_id;
  return null;
}

function updateConfirmation(action, options) {
  const phrase = confirmationFor(action, options);
  elements.confirmationBlock.classList.toggle("hidden", !phrase);
  elements.confirmationPhrase.textContent = phrase || "";
  elements.confirmAction.textContent = phrase ? "确认并执行" : "开始执行";
}

function renderRebuildServices() {
  if (!state.catalog) return;
  const available = (state.catalog.rebuildServices || []).filter((service) => (service.profiles || []).includes(state.profile));
  const localOnly = state.profile !== "local";
  elements.rebuildAvailability.className = "notice " + (localOnly ? "danger" : "info");
  elements.rebuildAvailability.textContent = localOnly
    ? "按服务重建仅对 LOCAL 开放。SIT 与 PROD 必须执行完整部署和发布门禁。"
    : "仅 LOCAL 支持按服务重建；默认不选择任何服务。";
  elements.rebuildServiceGrid.replaceChildren();
  if (!available.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = localOnly ? "当前环境不可使用按服务重建。" : "没有可重建服务。";
    elements.rebuildServiceGrid.appendChild(empty);
    updateRebuildSelection();
    return;
  }
  for (const group of ["infrastructure", "application"]) {
    const services = available.filter((service) => service.group === group);
    if (!services.length) continue;
    const heading = document.createElement("h3");
    heading.className = "rebuild-group";
    heading.textContent = group === "infrastructure" ? "基础设施" : "应用服务";
    elements.rebuildServiceGrid.appendChild(heading);
    for (const service of services) {
      const label = document.createElement("label");
      label.className = "rebuild-card";
      label.classList.toggle("selected", state.selectedRebuild.has(service.id));
      const input = document.createElement("input");
      input.type = "checkbox";
      input.dataset.rebuildService = service.id;
      input.checked = state.selectedRebuild.has(service.id);
      input.disabled = localOnly;
      const copy = document.createElement("span");
      const title = document.createElement("strong");
      title.textContent = labelForService(service.id);
      const detail = document.createElement("small");
      const dependencies = (service.dependsOn || []).map(labelForService);
      const dependencyCopy = dependencies.length ? "依赖：" + dependencies.join("、") : "无服务依赖";
      detail.textContent = [service.port ? "端口 " + service.port : "无宿主端口", "容器 " + service.id, dependencyCopy].join(" · ");
      copy.append(title, detail);
      const status = document.createElement("span");
      const readiness = rebuildServiceReadiness(service.id);
      status.className = "rebuild-status " + readiness.className;
      status.textContent = readiness.label;
      label.append(input, copy, status);
      elements.rebuildServiceGrid.appendChild(label);
    }
  }
  updateRebuildSelection();
}

function containersForService(serviceId, containers) {
  const items = containers || state.containers;
  return items.filter((item) => {
    if (item.service === serviceId) return true;
    return ["im-redis-private-hot", "im-redis-group-hot"].includes(serviceId) && String(item.service || "").startsWith(serviceId + "-");
  });
}

function isContainerReady(container, serviceId) {
  const status = String(container.status || "");
  if (serviceId === "im-files-init") return container.state === "running" || (container.state === "exited" && /\(0\)|exit(?:ed)?\s*0/i.test(status));
  return container.state === "running" && !/unhealthy|restarting|dead/i.test(status);
}

function rebuildServiceReadiness(serviceId) {
  const matches = containersForService(serviceId);
  if (!matches.length) return { label: "未运行", className: "failed" };
  if (matches.every((item) => isContainerReady(item, serviceId))) return { label: "健康", className: "healthy" };
  return { label: "异常", className: "failed" };
}

function selectedRebuildMetadata() {
  return (state.catalog.rebuildServices || []).filter((service) => state.selectedRebuild.has(service.id));
}

function rebuildDependencyFailures() {
  const failures = [];
  for (const service of selectedRebuildMetadata()) {
    for (const dependency of service.dependsOn || []) {
      if (state.selectedRebuild.has(dependency)) continue;
      const matches = containersForService(dependency);
      if (!matches.length || !matches.every((item) => isContainerReady(item, dependency))) {
        failures.push(labelForService(service.id) + " 需要 " + labelForService(dependency));
      }
    }
  }
  return Array.from(new Set(failures));
}

function updateRebuildSelection() {
  const count = state.selectedRebuild.size;
  const databaseSelected = state.selectedRebuild.has("im-mysql");
  const failures = rebuildDependencyFailures();
  elements.selectionCount.textContent = count ? "已选择 " + count + " 个服务" : "未选择服务";
  elements.selectionHint.textContent = failures.length
    ? "依赖未就绪：" + failures.join("；")
    : count ? "下一步将展示清理范围、执行顺序与未触碰服务" : "请选择需要清理和重建的服务";
  elements.databaseDanger.classList.toggle("hidden", !databaseSelected);
  elements.rebuildPlanButton.disabled = state.profile !== "local" || count === 0 || failures.length > 0;
}

async function openRebuildPlan() {
  if (elements.rebuildPlanButton.disabled) return;
  const selected = selectedRebuildMetadata();
  let sitContainers = [];
  try {
    const payload = await apiJson("/api/containers?profile=sit");
    sitContainers = payload.containers || [];
  } catch (_) {
    sitContainers = [];
  }
  elements.rebuildSelectedPlan.replaceChildren();
  for (const service of selected) {
    const tag = document.createElement("span");
    const localCount = containersForService(service.id).length;
    const sitCount = containersForService(service.id, sitContainers).length;
    let detail = "清理 " + localCount + " 个 LOCAL 容器";
    if (sitCount) detail += "，及 " + sitCount + " 个同名 SIT 冲突容器";
    tag.textContent = labelForService(service.id) + " · " + detail;
    elements.rebuildSelectedPlan.appendChild(tag);
  }
  elements.rebuildUntouchedPlan.replaceChildren();
  for (const service of state.catalog.rebuildServices || []) {
    if (state.selectedRebuild.has(service.id)) continue;
    const tag = document.createElement("span");
    tag.textContent = labelForService(service.id);
    elements.rebuildUntouchedPlan.appendChild(tag);
  }
  elements.rebuildPhases.replaceChildren();
  const selectedIds = new Set(selected.map((service) => service.id));
  const phases = ["预检", "清理选中容器"];
  if (selected.some((service) => service.group === "infrastructure")) phases.push("基础设施");
  if (selectedIds.has("im-mysql")) phases.push("SQL 初始化");
  if (selected.some((service) => service.group === "application")) phases.push("应用构建");
  phases.push("健康检查");
  for (const phase of phases) {
    const item = document.createElement("li");
    item.textContent = phase;
    elements.rebuildPhases.appendChild(item);
  }
  const failures = rebuildDependencyFailures();
  elements.rebuildDependencyError.classList.toggle("hidden", failures.length === 0);
  elements.rebuildDependencyError.textContent = failures.length ? "缺失依赖：" + failures.join("；") : "";
  const databaseSelected = selectedIds.has("im-mysql");
  elements.rebuildConfirmationBlock.classList.toggle("hidden", !databaseSelected);
  elements.rebuildConfirmationInput.value = "";
  elements.confirmRebuild.disabled = failures.length > 0 || databaseSelected;
  elements.rebuildDialog.showModal();
}

function updateRebuildConfirmation() {
  const needsPhrase = state.selectedRebuild.has("im-mysql");
  const phraseOkay = !needsPhrase || elements.rebuildConfirmationInput.value === "RESET LOCAL DATABASE";
  elements.confirmRebuild.disabled = rebuildDependencyFailures().length > 0 || !phraseOkay;
}

async function startAction(action, options, confirmation) {
  const body = { action: action, profile: state.profile, options: options || {} };
  if (elements.envFileSelect.value) body.envFile = elements.envFileSelect.value;
  if (confirmation) body.confirmation = confirmation;
  const payload = await apiJson("/api/jobs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (state.activeStream) state.activeStream.abort();
  state.activeJob = payload.job;
  resetTerminal(labelForAction(action) + " · " + state.profile.toUpperCase());
  updateJobState(payload.job);
  openTaskDrawer();
  streamJob(payload.job.id, 0);
  refreshJobs();
  toast("任务 " + payload.job.id.slice(0, 8) + " 已加入队列", "success");
}

async function streamJob(jobId, after) {
  if (state.activeStream) state.activeStream.abort();
  const controller = new AbortController();
  state.activeStream = controller;
  state.streamCursor = after;
  try {
    while (!controller.signal.aborted) {
      const response = await api("/api/jobs/" + jobId + "/events?after=" + state.streamCursor, { signal: controller.signal });
      if (!response.ok || !response.body) throw new Error("日志流连接失败 (" + response.status + ")");
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const result = await reader.read();
        if (result.done) break;
        buffer += decoder.decode(result.value, { stream: true });
        const frames = buffer.split("\n\n");
        buffer = frames.pop() || "";
        for (const frame of frames) handleEventFrame(frame);
      }
      if (state.activeJob && ["succeeded", "failed", "cancelled", "interrupted"].includes(state.activeJob.status)) break;
      await new Promise((resolve) => window.setTimeout(resolve, 1000));
    }
  } catch (error) {
    if (error.name !== "AbortError" && !controller.signal.aborted) {
      toast(error.message + "，正在续传", "error");
      await new Promise((resolve) => window.setTimeout(resolve, 1200));
      if (state.activeStream === controller) return streamJob(jobId, state.streamCursor);
    }
  } finally {
    if (state.activeStream === controller) state.activeStream = null;
    refreshJobs();
    refreshContainers();
    refreshDeliveryCenter();
  }
}

function handleEventFrame(frame) {
  const parsed = parseEventFrame(frame);
  if (!parsed.payload) return;
  if (parsed.event === "log") {
    appendLog(parsed.payload.line);
    if (Number.isInteger(parsed.payload.sequence)) {
      state.streamCursor = Math.max(state.streamCursor, parsed.payload.sequence);
    }
  } else if (parsed.event === "state") {
    state.activeJob = parsed.payload;
    updateJobState(parsed.payload);
  }
}

function parseEventFrame(frame) {
  let event = "message";
  let data = "";
  for (const line of frame.split("\n")) {
    if (line.startsWith("event: ")) event = line.slice(7);
    if (line.startsWith("data: ")) data += line.slice(6);
  }
  try {
    return { event: event, payload: data ? JSON.parse(data) : null };
  } catch (_) {
    return { event: event, payload: null };
  }
}

function resetTerminal(title) {
  elements.terminalTitle.textContent = title;
  elements.terminalLines.replaceChildren();
  state.lineCount = 0;
}

function appendLog(line) {
  state.lineCount += 1;
  const item = document.createElement("li");
  const number = document.createElement("span");
  number.className = "line-number";
  number.textContent = String(state.lineCount);
  const content = document.createElement("span");
  content.className = "line-content";
  const lower = String(line || "").toLowerCase();
  if (lower.includes("error") || lower.includes("failed") || lower.includes("fatal")) content.classList.add("error");
  if (lower.includes("pass") || lower.includes("healthy") || lower.includes("complete") || lower.includes("succeeded")) content.classList.add("success");
  content.textContent = line || " ";
  item.append(number, content);
  elements.terminalLines.appendChild(item);
  while (elements.terminalLines.children.length > 4000) elements.terminalLines.firstElementChild.remove();
  const body = elements.terminalLines.parentElement;
  body.scrollTop = body.scrollHeight;
}

function updateJobState(job) {
  const status = (job && job.status) || "idle";
  const phase = (job && job.phase) || (status === "idle" ? "等待任务" : status);
  const progress = Math.max(0, Math.min(100, Number(job && job.progress) || 0));
  elements.jobStatus.textContent = status.toUpperCase();
  elements.jobStatus.className = "state-badge " + (status === "idle" ? "neutral" : status);
  elements.jobPhase.textContent = phase;
  elements.jobProgress.textContent = progress + "%";
  elements.jobProgressBar.style.width = progress + "%";
  elements.cancelJob.disabled = !["queued", "running"].includes(status);
  elements.taskBadge.textContent = status === "idle" ? "空闲" : status;
  elements.taskBadge.className = status;
}

function openTaskDrawer() {
  elements.taskDrawer.classList.add("open");
  elements.drawerBackdrop.classList.add("open");
}

function closeTaskDrawer() {
  elements.taskDrawer.classList.remove("open");
  elements.drawerBackdrop.classList.remove("open");
}

async function cancelActiveJob() {
  if (!state.activeJob || !["queued", "running"].includes(state.activeJob.status)) return;
  try {
    const payload = await apiJson("/api/jobs/" + state.activeJob.id + "/cancel", { method: "POST" });
    updateJobState(payload.job);
    toast("已发送取消信号", "success");
  } catch (error) {
    toast(error.message, "error");
  }
}

async function streamServiceLogs(service) {
  if (!(state.catalog.logServices || []).includes(service)) return;
  if (state.activeStream) state.activeStream.abort();
  const controller = new AbortController();
  state.activeStream = controller;
  state.activeJob = null;
  resetTerminal(labelForService(service) + " · " + state.profile.toUpperCase() + " · 实时日志");
  elements.jobStatus.textContent = "LIVE";
  elements.jobStatus.className = "state-badge running";
  elements.jobPhase.textContent = "服务实时日志";
  elements.jobProgress.textContent = "持续";
  elements.jobProgressBar.style.width = "100%";
  elements.cancelJob.disabled = true;
  elements.taskBadge.textContent = "日志";
  elements.taskBadge.className = "running";
  openTaskDrawer();
  while (!controller.signal.aborted) {
    try {
      const response = await api(
        "/api/service-logs?profile=" + encodeURIComponent(state.profile) + "&service=" + encodeURIComponent(service) + "&tail=300",
        { signal: controller.signal },
      );
      if (!response.ok || !response.body) throw new Error("服务日志连接失败 (" + response.status + ")");
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const result = await reader.read();
        if (result.done) break;
        buffer += decoder.decode(result.value, { stream: true });
        const frames = buffer.split("\n\n");
        buffer = frames.pop() || "";
        for (const frame of frames) {
          const parsed = parseEventFrame(frame);
          if (parsed.event === "log") appendLog((parsed.payload && parsed.payload.line) || "");
        }
      }
    } catch (error) {
      if (error.name !== "AbortError") toast(error.message + "，正在重连", "error");
    }
    if (!controller.signal.aborted) await new Promise((resolve) => window.setTimeout(resolve, 1200));
  }
}

function containerHealth(container) {
  const status = String(container.status || "");
  if (container.state === "running" && !/unhealthy|restarting|dead/i.test(status)) return { label: "healthy", className: "healthy" };
  if (container.state === "running" || container.state === "created") return { label: container.state, className: "warning" };
  if (container.state === "exited" && /\(0\)|exit(?:ed)?\s*0/i.test(status) && container.service === "im-files-init") {
    return { label: "complete", className: "healthy" };
  }
  return { label: container.state || "unknown", className: "failed" };
}

async function refreshHealth() {
  try {
    const health = await apiJson("/api/health");
    const reachable = Boolean(health.docker && health.docker.reachable);
    elements.dockerState.className = "status-pill " + (reachable ? "healthy" : "failed");
    elements.dockerState.querySelector("span:last-child").textContent = reachable ? "Docker 已连接" : "Docker 不可用";
    elements.dockerVersion.textContent = (health.docker && health.docker.version) || "—";
  } catch (error) {
    elements.dockerState.className = "status-pill failed";
    elements.dockerState.querySelector("span:last-child").textContent = "控制台离线";
    elements.dockerVersion.textContent = "—";
    toast(error.message, "error");
  }
}

async function refreshContainers() {
  try {
    const payload = await apiJson("/api/containers?profile=" + encodeURIComponent(state.profile));
    state.containers = payload.containers || [];
    renderContainers();
  } catch (error) {
    state.containers = [];
    renderContainers(error.message);
  }
}

function renderContainers(errorMessage) {
  const containers = state.containers;
  const healthy = containers.filter((item) => containerHealth(item).className === "healthy").length;
  elements.containerCount.textContent = String(containers.length);
  elements.healthyCount.textContent = String(healthy);
  elements.containerSummary.textContent = containers.length ? state.profile.toUpperCase() + " 已发现 " + containers.length + " 个容器" : "当前环境未运行";
  elements.healthSummary.textContent = containers.length ? healthy + "/" + containers.length + " 正常" : "等待部署";
  for (const root of document.querySelectorAll("[data-service-list]")) {
    root.replaceChildren();
    if (errorMessage || !containers.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = errorMessage || state.profile.toUpperCase() + " 尚未运行任何容器";
      root.appendChild(empty);
      continue;
    }
    for (const container of containers) {
      const row = document.createElement("div");
      row.className = "service-row";
      const copy = document.createElement("div");
      copy.className = "service-name";
      const title = document.createElement("strong");
      title.textContent = labelForService(container.service || container.name);
      const name = document.createElement("small");
      name.textContent = container.name || container.id || "—";
      copy.append(title, name);
      const metric = state.metrics.get(container.name) || state.metrics.get(container.id);
      const meta = document.createElement("span");
      meta.className = "service-meta";
      const usage = metric ? [metric.cpu, metric.memory].filter(Boolean).join(" · ") : "";
      const deep = container.deepHealth && container.deepHealth.status ? "deep:" + container.deepHealth.status : "";
      meta.textContent = [container.ports || "", usage, deep, "restarts:" + (container.restartCount || 0)].filter(Boolean).join(" · ");
      const health = containerHealth(container);
      const status = document.createElement("span");
      status.className = "service-state " + health.className;
      status.textContent = health.label;
      row.append(copy, meta, status);
      if ((state.catalog.logServices || []).includes(container.service)) {
        row.tabIndex = 0;
        row.title = "打开实时日志";
        row.addEventListener("click", () => streamServiceLogs(container.service));
        row.addEventListener("keydown", (event) => {
          if (event.key === "Enter" || event.key === " ") streamServiceLogs(container.service);
        });
      }
      root.appendChild(row);
    }
  }
  renderRebuildServices();
}

async function refreshDeliveryCenter() {
  try {
    const results = await Promise.all([
      apiJson("/api/readiness"),
      apiJson("/api/artifacts"),
      apiJson("/api/reports"),
      apiJson("/api/backups"),
      apiJson("/api/releases"),
      apiJson("/api/metrics"),
    ]);
    const readiness = results[0];
    const artifacts = results[1];
    const reports = results[2];
    const backups = results[3];
    const releases = results[4];
    const metrics = results[5];
    state.metrics = new Map();
    for (const sample of metrics.containers || []) {
      state.metrics.set(sample.name, sample);
      state.metrics.set(sample.id, sample);
    }
    renderReadiness(readiness.checks || {});
    renderResources(elements.artifactList, artifacts.artifacts || [], "暂无客户端产物", (item) => ({
      title: item.name,
      meta: [item.version || "未标记版本", formatBytes(item.size), item.signatureStatus || "未标记签名"].join(" · "),
      detail: ((item.sha256 || "").slice(0, 16) || "无校验和") + " · " + (item.commit || "unknown"),
      download: item.downloadUrl,
    }));
    renderResources(elements.backupList, backups.backups || [], "暂无数据库备份", (item) => ({
      title: item.id,
      meta: [formatBytes(item.size), item.encrypted ? "已加密" : "未加密", item.verified ? "已校验" : "未校验"].join(" · "),
      detail: item.createdAt || "—",
      download: item.downloadUrl,
    }));
    renderResources(elements.reportList, reports.reports || [], "暂无质量报告", (item) => ({
      title: item.path,
      meta: formatBytes(item.size) + " · " + formatDate(new Date(item.modifiedAt * 1000).toISOString()),
      detail: "",
      download: item.downloadUrl,
    }));
    renderResources(elements.releaseList, (releases.releases || []).filter((item) => item.id), "暂无发布记录", (item) => ({
      title: item.id,
      meta: (item.status || "unknown") + " · " + String(item.commit || "").slice(0, 12),
      detail: item.createdAt || item.deployedAt || "—",
    }));
    renderContainers();
  } catch (error) {
    toast(error.message, "error");
  }
}

function renderReadiness(checks) {
  const entries = Object.entries(checks);
  const ready = entries.length > 0 && entries.every((entry) => entry[1].status === "pass");
  elements.readinessState.textContent = ready ? "READY" : "NOT READY";
  elements.readinessState.className = "state-badge " + (ready ? "healthy" : "failed");
  elements.readinessList.replaceChildren();
  if (!entries.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "暂无就绪检查";
    elements.readinessList.appendChild(empty);
    return;
  }
  for (const entry of entries) {
    const row = document.createElement("div");
    row.className = "readiness-item";
    const label = document.createElement("span");
    label.textContent = entry[0];
    label.title = entry[1].detail || "";
    const result = document.createElement("strong");
    result.className = entry[1].status === "pass" ? "pass" : entry[1].status === "fail" ? "fail" : "warn";
    result.textContent = entry[1].status;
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
    const meta = document.createElement("small");
    meta.textContent = view.meta;
    const detail = document.createElement("small");
    detail.textContent = view.detail || "";
    copy.append(title, meta, detail);
    row.appendChild(copy);
    if (view.download) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "text-button";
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
    if (!response.ok) throw new Error("下载失败 (" + response.status + ")");
    const blobUrl = URL.createObjectURL(await response.blob());
    const anchor = document.createElement("a");
    anchor.href = blobUrl;
    anchor.download = name;
    anchor.click();
    window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
  } catch (error) {
    toast(error.message, "error");
  }
}

function formatBytes(value) {
  const bytes = Number(value) || 0;
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 ** 2) return (bytes / 1024).toFixed(1) + " KiB";
  return (bytes / 1024 ** 2).toFixed(1) + " MiB";
}

async function refreshJobs() {
  try {
    const payload = await apiJson("/api/jobs?limit=30");
    const jobs = payload.jobs || [];
    renderJobs(jobs);
    if (!state.restoredActiveJob) {
      state.restoredActiveJob = true;
      const active = jobs.find((job) => ["queued", "running"].includes(job.status));
      if (active && !state.activeStream) {
        state.activeJob = active;
        resetTerminal(labelForAction(active.action) + " · " + active.profile.toUpperCase());
        updateJobState(active);
        openTaskDrawer();
        streamJob(active.id, 0);
      }
    }
  } catch (error) {
    toast(error.message, "error");
  }
}

function renderJobs(jobs) {
  const activeCount = jobs.filter((job) => ["queued", "running"].includes(job.status)).length;
  elements.queueCount.textContent = String(activeCount);
  elements.queueSummary.textContent = activeCount ? activeCount + " 个任务正在处理" : "没有活动任务";
  const latestFailure = jobs.find((job) => ["failed", "interrupted"].includes(job.status));
  elements.recentFailure.textContent = latestFailure
    ? labelForAction(latestFailure.action) + " · " + formatDate(latestFailure.finishedAt || latestFailure.createdAt)
    : "暂无失败任务";
  renderJobTable(elements.jobHistory, jobs.slice(0, 8));
  renderJobTable(elements.auditHistory, jobs);
}

function renderJobTable(root, jobs) {
  root.replaceChildren();
  if (!jobs.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 6;
    cell.className = "empty-cell";
    cell.textContent = "暂无任务记录";
    row.appendChild(cell);
    root.appendChild(row);
    return;
  }
  for (const job of jobs) {
    const row = document.createElement("tr");
    row.append(
      tableCell(labelForAction(job.action)),
      tableCell(String(job.profile || "").toUpperCase()),
      statusCell(job.status),
      tableCell(formatDate(job.startedAt || job.createdAt)),
      tableCell(duration(job)),
    );
    const actionCell = document.createElement("td");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "text-button";
    button.textContent = "查看输出";
    button.addEventListener("click", () => {
      state.activeJob = job;
      resetTerminal(labelForAction(job.action) + " · " + String(job.profile || "").toUpperCase());
      updateJobState(job);
      openTaskDrawer();
      streamJob(job.id, 0);
    });
    actionCell.appendChild(button);
    row.appendChild(actionCell);
    root.appendChild(row);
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
  badge.className = "state-badge " + status;
  badge.textContent = status;
  cell.appendChild(badge);
  return cell;
}

function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return new Intl.DateTimeFormat("zh-CN", {
    hour12: false,
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function duration(job) {
  if (!job.startedAt) return "—";
  const start = new Date(job.startedAt).getTime();
  const end = job.finishedAt ? new Date(job.finishedAt).getTime() : Date.now();
  if (!Number.isFinite(start) || !Number.isFinite(end)) return "—";
  const seconds = Math.max(0, Math.round((end - start) / 1000));
  if (seconds < 60) return seconds + "s";
  return Math.floor(seconds / 60) + "m " + (seconds % 60) + "s";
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
  document.querySelectorAll("[data-view]").forEach((button) => button.addEventListener("click", () => setView(button.dataset.view)));
  document.querySelectorAll("[data-deploy-mode]").forEach((button) => button.addEventListener("click", () => setDeployMode(button.dataset.deployMode)));
  document.querySelectorAll("[data-operations-tab]").forEach((button) => button.addEventListener("click", () => setOperationsTab(button.dataset.operationsTab)));
  document.querySelectorAll("[data-open-deploy]").forEach((button) => button.addEventListener("click", () => openDeploy(button.dataset.openDeploy)));
  document.querySelectorAll("[data-open-operations]").forEach((button) => button.addEventListener("click", () => openOperations(button.dataset.openOperations)));
  document.querySelectorAll("[data-action]").forEach((button) => {
    button.addEventListener("click", () => openActionDialog(button.dataset.action));
  });
  elements.profileSelect.addEventListener("change", () => setProfile(elements.profileSelect.value));
  elements.refreshButton.addEventListener("click", refreshAll);
  elements.refreshDelivery.addEventListener("click", refreshDeliveryCenter);
  elements.taskToggle.addEventListener("click", openTaskDrawer);
  elements.closeDrawer.addEventListener("click", closeTaskDrawer);
  elements.drawerBackdrop.addEventListener("click", closeTaskDrawer);
  elements.cancelJob.addEventListener("click", cancelActiveJob);
  elements.clearLog.addEventListener("click", () => resetTerminal("任务输出"));
  elements.primaryDeploy.addEventListener("click", () => {
    const options = { rebuild: false };
    if (state.profile === "prod") options.no_build = elements.noBuildOption.checked;
    else options.no_ai = elements.noAiOption.checked;
    openActionDialog("deploy", options);
  });
  elements.rebuildServiceGrid.addEventListener("change", (event) => {
    const input = event.target.closest("[data-rebuild-service]");
    if (!input) return;
    if (input.checked) state.selectedRebuild.add(input.dataset.rebuildService);
    else state.selectedRebuild.delete(input.dataset.rebuildService);
    renderRebuildServices();
  });
  elements.rebuildPlanButton.addEventListener("click", openRebuildPlan);
  elements.rebuildConfirmationInput.addEventListener("input", updateRebuildConfirmation);
  elements.actionForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (event.submitter && event.submitter.value === "cancel") {
      elements.actionDialog.close();
      return;
    }
    if (!state.pendingAction) return;
    const action = state.pendingAction.action;
    const options = Object.assign({}, state.pendingAction.initialOptions, collectOptions());
    const phrase = confirmationFor(action.id, options);
    if (phrase && elements.confirmationInput.value !== phrase) {
      toast("请输入准确确认短语：" + phrase, "error");
      elements.confirmationInput.focus();
      return;
    }
    elements.confirmAction.disabled = true;
    try {
      if (action.id === "logs") {
        elements.actionDialog.close();
        await streamServiceLogs(options.service || "im-api-server");
      } else {
        await startAction(action.id, options, phrase);
        elements.actionDialog.close();
      }
    } catch (error) {
      toast(error.message, "error");
    } finally {
      elements.confirmAction.disabled = false;
    }
  });
  elements.dynamicFields.addEventListener("input", () => {
    if (!state.pendingAction) return;
    const options = Object.assign({}, state.pendingAction.initialOptions, collectOptions());
    updateConfirmation(state.pendingAction.action.id, options);
  });
  elements.rebuildForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (event.submitter && event.submitter.value === "cancel") {
      elements.rebuildDialog.close();
      return;
    }
    const selected = Array.from(state.selectedRebuild);
    if (!selected.length || state.profile !== "local") {
      toast("按服务重建必须在 LOCAL 明确选择服务。", "error");
      return;
    }
    const databaseSelected = selected.includes("im-mysql");
    const phrase = databaseSelected ? "RESET LOCAL DATABASE" : null;
    if (phrase && elements.rebuildConfirmationInput.value !== phrase) {
      toast("请输入准确确认短语：" + phrase, "error");
      elements.rebuildConfirmationInput.focus();
      return;
    }
    elements.confirmRebuild.disabled = true;
    try {
      await startAction("deploy", { rebuild: true, services: selected, no_ai: false }, phrase);
      elements.rebuildDialog.close();
    } catch (error) {
      toast(error.message, "error");
      updateRebuildConfirmation();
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
    toast(error.message, "error");
  }
}

initialize();
