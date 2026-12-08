const $ = (selector) => document.querySelector(selector);
const pages = [...document.querySelectorAll(".wizard-page")];
const stepIndicators = [...document.querySelectorAll("[data-step-indicator]")];
const nextButton = $("#next-button");
const backButton = $("#back-button");
const cancelButton = $("#cancel-button");
const installButton = $("#install-button");
const launchButton = $("#launch-button");
const message = $("#message");
let currentStep = 0;
let installing = false;

function showMessage(text, isError = false) {
  message.textContent = text;
  message.classList.toggle("error", isError);
}

function setInstallProgress(percent, status) {
  $("#progress-block").hidden = false;
  $("#install-status").textContent = status;
  $("#progress-value").textContent = `${percent}%`;
  $("#progress-bar").style.width = `${percent}%`;
}

window.setInstallProgress = setInstallProgress;

function showStep(step) {
  currentStep = Math.max(0, Math.min(step, pages.length - 1));
  pages.forEach((page, index) => page.classList.toggle("active", index === currentStep));
  stepIndicators.forEach((indicator, index) => {
    indicator.classList.toggle("active", index === currentStep);
    indicator.classList.toggle("complete", index < currentStep);
  });

  const titles = [
    "Добро пожаловать",
    "Выбор папки",
    "Дополнительные параметры",
    "Подготовка к установке",
    "Установка завершена",
  ];
  $("#step-eyebrow").textContent = `ШАГ ${currentStep + 1} ИЗ ${pages.length}`;
  $("#panel-title").textContent = titles[currentStep];
  $("#page-title").textContent = currentStep === 4 ? "Установка завершена" : "Мастер установки";
  backButton.hidden = currentStep === 0 || currentStep >= 4;
  cancelButton.hidden = currentStep === 4;
  nextButton.hidden = currentStep >= 3;
  installButton.hidden = currentStep !== 3;
  launchButton.hidden = currentStep !== 4;
  showMessage("");

  if (currentStep === 1) {
    $("#install-path").focus();
  }
  if (currentStep === 3) {
    $("#summary-path").textContent = $("#install-path").value.trim();
    $("#summary-desktop").textContent = $("#desktop-shortcut").checked ? "Да" : "Нет";
  }
}

async function loadDefaultDirectory() {
  try {
    $("#install-path").value = await window.pywebview.api.get_default_install_directory();
  } catch (error) {
    showMessage(`Не удалось определить папку установки: ${error.message}`, true);
  }
}

$("#browse-button").addEventListener("click", async () => {
  try {
    let selected = "";
    if (typeof window.pywebview.api.browse_for_folder === "function") {
      selected = await window.pywebview.api.browse_for_folder($("#install-path").value);
    } else if (typeof window.pywebview.api.browse_for_folders === "function") {
      selected = await window.pywebview.api.browse_for_folders($("#install-path").value);
    } else {
      throw new Error("Метод выбора папки недоступен");
    }
    if (selected) $("#install-path").value = selected;
  } catch (error) {
    showMessage(`Не удалось открыть выбор папки: ${error.message}`, true);
  }
});

nextButton.addEventListener("click", () => {
  if (currentStep === 1 && !$("#install-path").value.trim()) {
    showMessage("Укажите папку установки.", true);
    return;
  }
  showStep(currentStep + 1);
});

backButton.addEventListener("click", () => showStep(currentStep - 1));

cancelButton.addEventListener("click", () => {
  window.pywebview.api.close_window();
});

installButton.addEventListener("click", async () => {
  if (installing) return;
  const destination = $("#install-path").value.trim();
  if (!destination) {
    showStep(1);
    showMessage("Укажите папку установки.", true);
    return;
  }

  installing = true;
  installButton.disabled = true;
  backButton.disabled = true;
  cancelButton.disabled = true;
  $("#browse-button").disabled = true;
  showMessage("Не закрывайте установщик до завершения.");
  setInstallProgress(0, "Подготовка установки");

  try {
    const result = await window.pywebview.api.install(
      destination,
      $("#desktop-shortcut").checked,
    );
    if (!result.ok) throw new Error(result.error || "Не удалось установить ZeroClient");

    $("#complete-path").textContent = result.install_directory;
    setInstallProgress(100, "Установка завершена");
    showStep(4);
  } catch (error) {
    showMessage(`Ошибка установки: ${error.message}`, true);
  } finally {
    installing = false;
    installButton.disabled = false;
    backButton.disabled = false;
    cancelButton.disabled = false;
  }
});

launchButton.addEventListener("click", async () => {
  launchButton.disabled = true;
  try {
    const result = await window.pywebview.api.launch();
    if (!result.ok) throw new Error(result.error || "Не удалось запустить лаунчер");
    showMessage("ZeroClient запущен.");
  } catch (error) {
    showMessage(`Ошибка запуска: ${error.message}`, true);
  } finally {
    launchButton.disabled = false;
  }
});

window.addEventListener("pywebviewready", () => {
  loadDefaultDirectory();
  showStep(0);
});
