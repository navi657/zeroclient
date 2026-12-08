const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
let state = null;
let currentType = "mod";
let initialModsSearchStarted = false;
let searchGeneration = 0;
let secondaryColorSaveTimer = null;
let statusTimer = null;
let localInstallInProgress = false;
let searchInProgress = false;
let openCustomSelect = null;
let customSelectSequence = 0;

function selectedLoader() {
  return $(".segmented button.selected")?.dataset.loader || "Vanilla";
}

async function api(path, options = {}) {
  const response = await fetch(path, options);
  let data = {};
  try { data = await response.json(); } catch (_) {}
  if (!response.ok) throw new Error(data.error || "Ошибка запроса");
  return data;
}

function toast(message) {
  const element = $("#toast");
  element.textContent = message;
  element.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => element.classList.remove("show"), 2600);
}

function setActivity(active, message = "") {
  const indicator = $("#activity-indicator");
  indicator.hidden = !active;
  if (active && message) $("#activity-message").textContent = message;
}

function setView(name) {
  $$(".nav-item").forEach(button => button.classList.toggle("active", button.dataset.view === name));
  $$(".view").forEach(view => view.classList.remove("active"));
  $(`#view-${name}`).classList.add("active");
  $("#page-title").textContent = { play: "Главная", mods: "Контент", settings: "Настройки", p2p: "Сеть (P2P)" }[name];
  if (name === "mods") {
    loadInstalled();
    if (!initialModsSearchStarted) {
      initialModsSearchStarted = true;
      search();
    }
  }
}

function setSettingsSection(button) {
  const target = button.dataset.settingsTarget;
  $$(".settings-nav-button").forEach(item => {
    const active = item === button;
    item.classList.toggle("active", active);
    item.setAttribute("aria-pressed", String(active));
  });
  $$(".settings-section").forEach(section => {
    section.hidden = section.id !== target;
  });
  $("#settings-title").textContent = button.dataset.settingsTitle;
  $("#settings-description").textContent = button.dataset.settingsDescription;
}

function applySecondaryColor(color) {
  const rgb = color.match(/[0-9a-f]{2}/gi).map(value => parseInt(value, 16) / 255);
  const luminance = rgb.reduce((sum, channel, index) => {
    const linear = channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
    return sum + linear * [0.2126, 0.7152, 0.0722][index];
  }, 0);
  const root = document.documentElement;
  root.style.setProperty("--accent", color);
  root.style.setProperty("--accent-foreground", luminance > 0.45 ? "#11140a" : "#ffffff");
  $("#secondary-color-value").textContent = color.toUpperCase();
}

function saveSecondaryColor(color) {
  clearTimeout(secondaryColorSaveTimer);
  secondaryColorSaveTimer = setTimeout(async () => {
    try {
      await api("/api/settings", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({secondary_color: color}),
      });
    } catch (error) {
      toast(`Не удалось сохранить цвет: ${error.message}`);
    }
  }, 300);
}

async function loadState() {
  state = await api("/api/state");
  const saved = state.saved;
  $("#instance-select").innerHTML = state.instances.map(instance =>
    `<option value="${escapeHtml(instance.id)}"${instance.id === state.active_instance.id ? " selected" : ""}>${escapeHtml(instance.name)}</option>`
  ).join("");
  $("#username").value = saved.username || "Player";
  $("#profile-name").textContent = saved.username || "Player";
  $("#profile-avatar").textContent = (saved.username || "P").slice(0, 1).toUpperCase();
  $("#hero-meta").textContent = `${saved.version} • ${saved.loader}`;
  $("#launch-status").textContent = state.status;
  $("#account-select").innerHTML = state.accounts.map(name =>
    `<option value="${escapeHtml(name)}"${name === saved.username ? " selected" : ""}>${escapeHtml(name)}</option>`
  ).join("");
  $("#version-select").innerHTML = renderVersionOptions(state.versions, saved.version);
  syncCustomSelect($("#instance-select"));
  syncCustomSelect($("#account-select"));
  syncCustomSelect($("#version-select"));
  $$("#loader-options button").forEach(button =>
    button.classList.toggle("selected", button.dataset.loader === saved.loader)
  );
  $("#game-directory").value = saved.game_directory;
  $("#java-path").value = saved.java_path;
  $("#secondary-color").value = saved.secondary_color || "#78b6ff";
  applySecondaryColor($("#secondary-color").value);
  $("#jvm-args").value = saved.jvm_args;
  $("#auto-copy").checked = saved.auto_copy_local_mods;
  $("#keep-open").checked = saved.keep_launcher_open;
  $("#fullscreen").checked = saved.fullscreen;
  $("#show-snapshots").checked = saved.show_snapshots !== false;
  $("#show-beta").checked = saved.show_beta !== false;
  $("#show-alpha").checked = saved.show_alpha !== false;
}

function renderVersionOptions(versions, current) {
  const options = [...versions];
  if (current && !options.includes(current)) options.unshift(current);
  return options.map(version => {
    const isHiddenCurrent = version === current && !versions.includes(current);
    const label = isHiddenCurrent ? `${version} (текущая тестовая)` : version;
    return `<option value="${escapeHtml(version)}"${version === current ? " selected" : ""}>${escapeHtml(label)}</option>`;
  }).join("");
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, char =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char])
  );
}

function positionCustomSelect(component) {
  const rect = component.trigger.getBoundingClientRect();
  const width = Math.min(rect.width, window.innerWidth - 24);
  const below = window.innerHeight - rect.bottom;
  const maxHeight = Math.min(320, window.innerHeight - 24);
  const openUp = below < maxHeight && rect.top > below;
  component.menu.style.left = `${Math.max(12, Math.min(rect.left, window.innerWidth - width - 12))}px`;
  component.menu.style.width = `${width}px`;
  component.menu.style.maxHeight = `${maxHeight}px`;
  component.menu.style.top = openUp ? "auto" : `${rect.bottom + 6}px`;
  component.menu.style.bottom = openUp ? `${window.innerHeight - rect.top + 6}px` : "auto";
}

function renderCustomSelectOptions(component) {
  const query = component.search.value.trim().toLocaleLowerCase();
  const options = [...component.select.options].filter(option =>
    `${option.textContent} ${option.value}`.toLocaleLowerCase().includes(query)
  );
  component.options.replaceChildren();

  if (!options.length) {
    const empty = document.createElement("div");
    empty.className = "custom-select-empty";
    empty.textContent = "Ничего не найдено";
    component.options.append(empty);
    return;
  }

  options.forEach(option => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "custom-select-option";
    item.setAttribute("role", "option");
    item.setAttribute("aria-selected", String(option.selected));
    item.tabIndex = -1;
    item.disabled = option.disabled;
    item.textContent = option.textContent || option.value;
    item.addEventListener("click", () => {
      const changed = component.select.value !== option.value;
      component.select.value = option.value;
      if (changed) component.select.dispatchEvent(new Event("change", { bubbles: true }));
      closeCustomSelect(component);
      component.trigger.focus();
    });
    item.addEventListener("keydown", event => {
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
      event.preventDefault();
      const enabled = [...component.options.querySelectorAll(".custom-select-option:not(:disabled)")];
      const index = enabled.indexOf(item);
      enabled[(index + (event.key === "ArrowDown" ? 1 : enabled.length - 1)) % enabled.length]?.focus();
    });
    component.options.append(item);
  });
}

function syncCustomSelect(select) {
  const component = select.customSelect;
  if (!component) return;
  const selected = select.selectedOptions[0];
  component.trigger.textContent = selected?.textContent || "Выберите вариант";
  component.trigger.disabled = select.disabled || select.options.length === 0;
  component.wrapper.classList.toggle("is-disabled", component.trigger.disabled);
  if (!component.menu.hidden) renderCustomSelectOptions(component);
}

function closeCustomSelect(component) {
  component.menu.hidden = true;
  component.trigger.setAttribute("aria-expanded", "false");
  if (openCustomSelect === component) openCustomSelect = null;
}

function openCustomSelectMenu(component) {
  if (component.trigger.disabled) return;
  if (openCustomSelect && openCustomSelect !== component) closeCustomSelect(openCustomSelect);
  openCustomSelect = component;
  component.search.value = "";
  component.menu.hidden = false;
  component.trigger.setAttribute("aria-expanded", "true");
  renderCustomSelectOptions(component);
  positionCustomSelect(component);
  component.search.focus();
}

function enhanceCustomSelect(select) {
  if (select.customSelect) return;

  const wrapper = document.createElement("div");
  wrapper.className = "custom-select";
  select.parentNode.insertBefore(wrapper, select);
  wrapper.append(select);

  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "custom-select-trigger";
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");
  const selectLabel = select.getAttribute("aria-label")
    || select.closest(".field")?.querySelector(":scope > span")?.textContent;
  if (selectLabel) trigger.setAttribute("aria-label", selectLabel);

  const menu = document.createElement("div");
  menu.className = "custom-select-menu";
  menu.hidden = true;
  menu.id = `custom-select-menu-${++customSelectSequence}`;
  trigger.setAttribute("aria-controls", menu.id);

  const search = document.createElement("input");
  search.className = "custom-select-search";
  search.type = "search";
  search.autocomplete = "off";
  search.placeholder = select.id === "version-select" ? "Поиск версии Minecraft" : "Поиск...";
  search.setAttribute("aria-label", search.placeholder);

  const options = document.createElement("div");
  options.className = "custom-select-options";
  options.setAttribute("role", "listbox");
  if (selectLabel) options.setAttribute("aria-label", selectLabel);
  menu.append(search, options);
  wrapper.append(trigger, menu);

  select.classList.add("custom-select-native");
  select.setAttribute("aria-hidden", "true");
  select.tabIndex = -1;

  const component = { select, wrapper, trigger, menu, search, options };
  select.customSelect = component;
  trigger.addEventListener("click", () => openCustomSelectMenu(component));
  search.addEventListener("input", () => renderCustomSelectOptions(component));
  search.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      closeCustomSelect(component);
      trigger.focus();
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      component.options.querySelector(".custom-select-option:not(:disabled)")?.focus();
    }
  });
  select.addEventListener("change", () => syncCustomSelect(select));
  new MutationObserver(() => syncCustomSelect(select)).observe(select, {
    attributes: true,
    childList: true,
    subtree: true,
    attributeFilter: ["disabled", "label", "selected", "value"],
  });
  syncCustomSelect(select);

  if (!enhanceCustomSelect.listenersAttached) {
    document.addEventListener("click", event => {
      if (openCustomSelect && !openCustomSelect.wrapper.contains(event.target)) {
        closeCustomSelect(openCustomSelect);
      }
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && openCustomSelect) {
        const component = openCustomSelect;
        closeCustomSelect(component);
        component.trigger.focus();
      }
    });
    window.addEventListener("resize", () => {
      if (openCustomSelect) positionCustomSelect(openCustomSelect);
    });
    window.addEventListener("scroll", () => {
      if (openCustomSelect) positionCustomSelect(openCustomSelect);
    }, true);
    enhanceCustomSelect.listenersAttached = true;
  }
}

async function refreshVersions() {
  const data = await api("/api/versions");
  const select = $("#version-select");
  const current = select.value;
  select.innerHTML = renderVersionOptions(data.versions, current);
  state.versions = data.versions;
  syncCustomSelect(select);
}

async function refreshStatus() {
  try {
    const data = await api("/api/state");
    $("#launch-status").textContent = data.status;
    const operationBusy = data.launching || data.installing || localInstallInProgress;
    const activityBusy = operationBusy || searchInProgress;
    $("#play-button").disabled = operationBusy || data.game_running;
    $("#play-button strong").textContent = data.launching
      ? "ЗАПУСК..."
      : data.game_running ? "ИГРА ЗАПУЩЕНА"
      : (data.installing || localInstallInProgress) ? "УСТАНОВКА..." : "ИГРАТЬ";
    const message = (localInstallInProgress || searchInProgress) && !data.launching && !data.installing
      ? $("#activity-message").textContent
      : data.status || "Загрузка ресурсов...";
    setActivity(activityBusy, message);
  } catch (_) {}
}

async function launchGame() {
  const username = $("#username").value.trim();
  const version = $("#version-select").value;
  const loader = selectedLoader();
  try {
    await api("/api/launch", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ username, version, loader }),
    });
    setActivity(true, "Подготовка и загрузка игры...");
    $("#profile-name").textContent = username;
    $("#profile-avatar").textContent = username.slice(0, 1).toUpperCase();
    $("#hero-meta").textContent = `${version} • ${loader}`;
    toast("Запуск начат");
  } catch (error) {
    setActivity(false);
    toast(error.message);
  }
}

async function saveSettings() {
  clearTimeout(secondaryColorSaveTimer);
  const username = $("#username").value.trim();
  const payload = {
    username,
    version: $("#version-select").value,
    loader: selectedLoader(),
    game_directory: $("#game-directory").value,
    java_path: $("#java-path").value,
    secondary_color: $("#secondary-color").value,
    jvm_args: $("#jvm-args").value,
    auto_copy_local_mods: $("#auto-copy").checked,
    keep_launcher_open: $("#keep-open").checked,
    fullscreen: $("#fullscreen").checked,
    show_snapshots: $("#show-snapshots").checked,
    show_beta: $("#show-beta").checked,
    show_alpha: $("#show-alpha").checked,
  };
  const versionFiltersChanged =
    state.saved.show_snapshots !== payload.show_snapshots
    || state.saved.show_beta !== payload.show_beta
    || state.saved.show_alpha !== payload.show_alpha;
  try {
    await api("/api/settings", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    state.saved.show_snapshots = payload.show_snapshots;
    state.saved.show_beta = payload.show_beta;
    state.saved.show_alpha = payload.show_alpha;
    state.saved.version = payload.version;
    if (versionFiltersChanged) await refreshVersions();
    toast("Настройки сохранены");
  } catch (error) {
    toast(error.message);
  }
}

async function loadInstalled() {
  const data = await api(`/api/installed?type=${encodeURIComponent(currentType)}`);
  const items = data.items || [];
  $("#installed-count").textContent = items.length;
  $("#installed-title").textContent = {mod:"Установлено", resourcepack:"Установлено", shader:"Установлено"}[currentType];
  const list = $("#installed-list");
  if (!items.length) {
    list.innerHTML = `<div class="empty">Пока ничего не установлено</div>`;
    return;
  }
  list.innerHTML = items.map(item => {
    const size = item.size >= 1048576 ? `${(item.size / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(item.size / 1024))} KB`;
    const icon = item.icon_data
      ? `<img src="${escapeHtml(item.icon_data)}" alt="" aria-hidden="true" decoding="async">`
      : installedTypeIcon(currentType);
    return `<div class="installed-item">
      <div class="file-icon">${icon}</div>
      <div class="item-name"><strong title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</strong><small>${size}</small></div>
      <button class="delete-button" title="Удалить" aria-label="Удалить ${escapeHtml(item.name)}" data-delete="${escapeHtml(item.name)}">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7h10l-1 12H8zm3-3h4l1 2h4v2H5V6h4z"/></svg>
      </button>
    </div>`;
  }).join("");
  $$("[data-delete]").forEach(button => button.addEventListener("click", () => deleteItem(button.dataset.delete)));
}

function installedTypeIcon(type) {
  const icons = {
    mod: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 3h8v4h4v10h-4v4H8v-4H4V7h4zm2 2v4H6v6h4v4h4v-4h4V9h-4V5z"/></svg>',
    resourcepack: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 4h14v16H5zm2 2v12h10V6zm2 9 2.5-3 2 2 1.5-2 2 3z"/></svg>',
    shader: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v3m0 12v3M3 12h3m12 0h3M5.64 5.64l2.12 2.12m8.48 8.48 2.12 2.12m0-12.72-2.12 2.12m-8.48 8.48-2.12 2.12M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z"/></svg>',
  };
  return icons[type] || icons.mod;
}

async function deleteItem(name) {
  try {
    await api("/api/delete", {
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({name, type:currentType}),
    });
    toast("Контент удалён");
    loadInstalled();
  } catch (error) {
    toast(error.message);
  }
}

async function search() {
  const generation = ++searchGeneration;
  const q = $("#search-input").value.trim();
  const version = $("#version-select").value;
  const loader = selectedLoader();
  searchInProgress = true;
  setActivity(true, "Загружаем моды...");
  $("#search-status").textContent = "Поиск...";
  $("#search-results").innerHTML = "";
  try {
    const accepted = await api(`/api/search?q=${encodeURIComponent(q)}&version=${encodeURIComponent(version)}&loader=${encodeURIComponent(loader)}&type=${encodeURIComponent(currentType)}`);
    if (generation === searchGeneration) pollSearch(accepted.search_id, generation);
  } catch (error) {
    if (generation === searchGeneration) {
      $("#search-status").textContent = `Ошибка запроса: ${error.message}`;
      searchInProgress = false;
      refreshStatus();
    }
  }
}

function finishSearch(generation) {
  if (generation !== searchGeneration) return;
  searchInProgress = false;
  refreshStatus();
}

async function pollSearch(searchId, generation) {
  let lastError = null;
  for (let index = 0; index < 300; index++) {
    if (generation !== searchGeneration) return;
    await new Promise(resolve => setTimeout(resolve, 500));
    try {
      const data = await api(`/api/search/status?search_id=${encodeURIComponent(searchId)}`);
      if (generation !== searchGeneration) return;
      if (!data.ready) continue;
      renderSearch(data);
      finishSearch(generation);
      return;
    } catch (error) {
      lastError = error;
    }
  }
  if (generation !== searchGeneration) return;
  $("#search-status").textContent = lastError
    ? `Не удалось получить результат поиска: ${lastError.message}`
    : "Поиск занял слишком много времени";
  finishSearch(generation);
}

function renderSearch(data) {
  if (data.error) {
    $("#search-status").textContent = `Ошибка поиска: ${data.error}`;
    return;
  }
  const hits = data.hits || [];
  $("#search-status").textContent = hits.length ? `Найдено: ${hits.length}` : "Ничего не найдено. Попробуйте изменить запрос.";
  if (!hits.length) {
    $("#search-results").innerHTML = `<div class="empty">Попробуйте другой запрос</div>`;
    return;
  }
  $("#search-results").innerHTML = hits.map(hit => {
    const title = hit.title || hit.slug || "Проект";
    const icon = hit.icon_url || hit.thumbnail || "";
    const description = hit.description || "Без описания";
    const downloads = Number(hit.downloads || 0).toLocaleString("ru-RU");
    const versions = hit.versions || [];
    const selectedVersion = hit.best_version?.id;
    const versionOptions = versions.map(version => {
      const versionLabel = [version.version_number, version.name].filter(Boolean).join(" — ");
      return `<option value="${escapeHtml(version.id)}"${version.id === selectedVersion ? " selected" : ""}>${escapeHtml(versionLabel || version.id)}</option>`;
    }).join("");
    return `<article class="project-card">
      ${icon ? `<img src="${escapeHtml(icon)}" alt="">` : `<div class="file-icon"></div>`}
      <div>
        <h4>${escapeHtml(title)}</h4>
        <p>${escapeHtml(description)}</p>
        <div class="meta">↓ ${downloads} • ${escapeHtml((hit.categories || []).slice(0, 2).join(", "))}</div>
        <select class="project-version" aria-label="Версия ${escapeHtml(title)}" ${versions.length ? "" : "disabled"}>
          ${versionOptions || `<option>Нет совместимых версий</option>`}
        </select>
      </div>
      <button class="install-button" data-install="${escapeHtml(hit.slug)}" data-project="${escapeHtml(JSON.stringify(hit))}" ${versions.length ? "" : "disabled"}>Установить</button>
    </article>`;
  }).join("");
  $$(".project-version").forEach(enhanceCustomSelect);
  $$("[data-install]").forEach(button => button.addEventListener("click", () => installProject(button)));
}

async function installProject(button) {
  let project;
  try { project = JSON.parse(button.dataset.project); } catch (_) { return; }
  const versionId = button.closest(".project-card").querySelector(".project-version").value;
  const originalText = button.textContent;
  button.disabled = true;
  button.textContent = "Установка...";
  localInstallInProgress = true;
  setActivity(true, "Подготовка загрузки ресурсов...");
  try {
    await api("/api/install", {
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({
        slug: project.slug || project.project_id,
        type: currentType,
        version: $("#version-select").value,
        loader: selectedLoader(),
        version_id: versionId,
      }),
    });
    let result;
    do {
      await new Promise(resolve => setTimeout(resolve, 750));
      result = await api("/api/install/status");
      setActivity(result.installing, result.status || "Скачивание ресурсов...");
    } while (result.installing);

    if (result.error) {
      throw new Error(result.error);
    }
    toast(result.status || "Установка завершена");
    await loadInstalled();
  } catch (error) {
    toast(error.message);
  } finally {
    localInstallInProgress = false;
    await refreshStatus();
    button.disabled = false;
    button.textContent = originalText;
  }
}

function currentInstanceSettings() {
  return {
    current_version: $("#version-select").value,
    current_loader: selectedLoader(),
    current_game_directory: $("#game-directory").value,
  };
}

async function createInstance() {
  const name = $("#instance-name").value.trim();
  if (!name) {
    toast("Введите название инстанса");
    return;
  }
  try {
    await api("/api/instances", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        action: "create",
        name,
        version: $("#version-select").value,
        loader: selectedLoader(),
        ...currentInstanceSettings(),
      }),
    });
    $("#instance-name").value = "";
    await loadState();
    toast("Инстанс создан");
  } catch (error) {
    toast(error.message);
  }
}

$$("select").forEach(enhanceCustomSelect);
$$(".nav-item").forEach(button => button.addEventListener("click", () => setView(button.dataset.view)));
$$(".settings-nav-button").forEach(button => button.addEventListener("click", () => setSettingsSection(button)));
$$(".segmented button").forEach(button => button.addEventListener("click", () => {
  $$("#loader-options button").forEach(item => item.classList.remove("selected"));
  button.classList.add("selected");
}));
$("#account-select").addEventListener("change", async event => {
  $("#username").value = event.target.value;
  try {
    await api("/api/account", {
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({
        username:event.target.value,
        version:$("#version-select").value,
        loader:$(".segmented button.selected").dataset.loader,
      }),
    });
  } catch (_) {}
});
$("#username").addEventListener("input", event => {
  const clean = event.target.value.replace(/[^a-zA-Z0-9_]/g, "").slice(0, 16);
  if (clean !== event.target.value) event.target.value = clean;
});
$("#play-button").addEventListener("click", launchGame);
$("#version-select").addEventListener("change", event => {
  $("#hero-meta").textContent = `${event.target.value} • ${selectedLoader()}`;
});
$("#save-settings").addEventListener("click", saveSettings);
$("#secondary-color").addEventListener("input", event => {
  applySecondaryColor(event.target.value);
  saveSecondaryColor(event.target.value);
});
$("#copy-color").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("#secondary-color").value.toUpperCase());
    toast("HEX-код скопирован");
  } catch (error) {
    toast(`Не удалось скопировать цвет: ${error.message}`);
  }
});
$("#search-button").addEventListener("click", search);
$("#search-input").addEventListener("keydown", event => { if (event.key === "Enter") search(); });
$$("#type-tabs button").forEach(button => button.addEventListener("click", () => {
  $$("#type-tabs button").forEach(item => item.classList.remove("selected"));
  button.classList.add("selected");
  currentType = button.dataset.type;
  loadInstalled();
  search();
}));
$("#create-instance").addEventListener("click", createInstance);
$("#instance-name").addEventListener("keydown", event => {
  if (event.key === "Enter") createInstance();
});
$("#instance-select").addEventListener("change", async event => {
  try {
    await api("/api/instances", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        action: "activate",
        id: event.target.value,
        ...currentInstanceSettings(),
      }),
    });
    await loadState();
    await loadInstalled();
    if ($("#view-mods").classList.contains("active")) search();
    toast("Инстанс переключён");
  } catch (error) {
    toast(error.message);
    await loadState();
  }
});

async function refreshP2PStatus() {
  try {
    const data = await api("/api/p2p/status");
    $("#p2p-status").textContent = data.status || "Ожидание";
    $("#p2p-error").textContent = data.error || (data.status || "Ожидание подключения");
    if (data.invite_code) $("#p2p-invite").value = data.invite_code;
    $("#p2p-local-address").textContent = data.local_tcp_addr || "Ожидает подключения";
  } catch (_) {}
}

async function copyP2PText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("Скопировано");
  } catch (_) {
    toast("Не удалось скопировать");
  }
}

$$(".p2p-choice-button").forEach(button => button.addEventListener("click", () => {
  $("#p2p-choice").hidden = true;
  $$(".p2p-role").forEach(panel => panel.classList.toggle("active", panel.id === `p2p-${button.dataset.p2pRole}`));
}));

$$("[data-p2p-back]").forEach(button => button.addEventListener("click", () => {
  $$(".p2p-role").forEach(panel => panel.classList.remove("active"));
  $("#p2p-choice").hidden = false;
}));

$("#p2p-create").addEventListener("click", async () => {
  try {
    $("#p2p-create").disabled = true;
    $("#p2p-status").textContent = "Сбор кандидатов (STUN)...";
    const result = await api("/api/p2p/host", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({lan_port: Number($("#p2p-lan-port").value)}),
    });
    $("#p2p-invite").value = result.invite_code || "";
  } catch (error) {
    toast(error.message);
  } finally {
    $("#p2p-create").disabled = false;
  }
});

$("#p2p-accept").addEventListener("click", async () => {
  try {
    $("#p2p-accept").disabled = true;
    await api("/api/p2p/accept", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({code: $("#p2p-host-code").value}),
    });
  } catch (error) {
    toast(error.message);
  } finally {
    $("#p2p-accept").disabled = false;
  }
});

$("#p2p-disconnect").addEventListener("click", async () => {
  await api("/api/p2p/disconnect", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
  await refreshP2PStatus();
});

$$(".p2p-copy").forEach(button => button.addEventListener("click", () => {
  const target = button.dataset.copyTarget;
  const element = target ? $(`#${target}`) : null;
  copyP2PText(element ? (element.value ?? element.textContent) : button.dataset.copyText);
}));

window.setInterval(refreshP2PStatus, 1000);

async function initializeLauncher() {
  const overlay = $("#startup-loading");
  const status = $("#startup-status");
  const progress = $("#startup-progress");
  const retry = $("#startup-retry");
  retry.hidden = true;
  progress.hidden = false;
  status.textContent = "Загружаем данные ZeroClient";

  try {
    await loadState();
    status.textContent = "Загружаем список версий Minecraft";
    await refreshVersions();
    setView("play");
    setActivity(state.launching || state.installing, state.status || "Загрузка ресурсов...");
    overlay.classList.add("hidden");
    window.setTimeout(() => { overlay.hidden = true; }, 240);
    if (statusTimer === null) statusTimer = window.setInterval(refreshStatus, 1000);
  } catch (error) {
    progress.hidden = true;
    status.textContent = `Не удалось загрузить лаунчер: ${error.message}`;
    retry.hidden = false;
  }
}

$("#startup-retry").addEventListener("click", initializeLauncher);
initializeLauncher();
