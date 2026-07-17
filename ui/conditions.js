import {api} from "./api.js";

const indicators = [
  ["close", "종가"], ["open", "시가"], ["high", "고가"], ["low", "저가"], ["volume", "거래량"],
  ["sma20", "20이평"], ["sma120", "120이평"], ["volume_avg20", "거래량 20평균"], ["rsi14", "RSI(14)"],
  ["ichimoku_lower", "일목구름 하단"], ["ichimoku_upper", "일목구름 상단"],
];
const operators = [["greater", "보다 크다"], ["less", "보다 작다"], ["cross_above", "상향 돌파"], ["cross_below", "하향 돌파"]];
let conditions = [];
let notify = () => {};

const options = items => items.map(([value, label]) => `<option value="${value}">${label}</option>`).join("");

function addRule(rule = {}) {
  const index = document.querySelectorAll(".rule-row").length;
  if (index >= 10) return notify("조건식은 최대 10개입니다", true);
  const row = document.createElement("div");
  row.className = "rule-row";
  row.innerHTML = `<div class="and-label">${index ? "AND" : "IF"}</div>
    <label>주기<select class="rule-timeframe"><option value="30m">30분봉</option><option value="daily">일봉</option></select></label>
    <label>기준<select class="rule-left">${options(indicators)}</select></label>
    <label>조건<select class="rule-operator">${options(operators)}</select></label>
    <label>비교<select class="rule-right-mode"><option value="indicator">지표</option><option value="value">숫자</option></select><select class="rule-right">${options(indicators)}</select><input class="rule-value" type="number" step="any" value="0" hidden></label>
    <button type="button" aria-label="조건식 삭제">×</button>`;
  row.querySelector(".rule-timeframe").value = rule.timeframe || "30m";
  row.querySelector(".rule-left").value = rule.left || "close";
  row.querySelector(".rule-operator").value = rule.operator || "cross_above";
  row.querySelector(".rule-right-mode").value = rule.right_mode || "indicator";
  row.querySelector(".rule-right").value = rule.right || "sma20";
  row.querySelector(".rule-value").value = rule.value ?? 0;
  const syncMode = () => {
    const valueMode = row.querySelector(".rule-right-mode").value === "value";
    row.querySelector(".rule-right").hidden = valueMode;
    row.querySelector(".rule-value").hidden = !valueMode;
  };
  row.querySelector(".rule-right-mode").addEventListener("change", syncMode);
  row.querySelector("button").addEventListener("click", () => { row.remove(); relabelRules(); });
  syncMode();
  document.getElementById("rule-list").append(row);
}

function relabelRules() {
  document.querySelectorAll(".rule-row .and-label").forEach((label, index) => { label.textContent = index ? "AND" : "IF"; });
}

function resetForm() {
  document.getElementById("condition-id").value = "";
  document.getElementById("condition-name").value = "";
  document.getElementById("condition-enabled").checked = true;
  document.getElementById("rule-list").replaceChildren();
  document.getElementById("delete-condition").hidden = true;
  addRule();
  renderList();
}

function editCondition(id) {
  const condition = conditions.find(item => item.id === id);
  if (!condition) return;
  document.getElementById("condition-id").value = condition.id;
  document.getElementById("condition-name").value = condition.name;
  document.getElementById("condition-enabled").checked = Boolean(condition.enabled);
  document.getElementById("rule-list").replaceChildren();
  condition.rules.forEach(addRule);
  document.getElementById("delete-condition").hidden = false;
  renderList();
}

function renderList() {
  document.getElementById("condition-count").textContent = conditions.length;
  const selected = Number(document.getElementById("condition-id").value || 0);
  document.getElementById("condition-list").innerHTML = conditions.length ? conditions.map(item => `<button class="condition-item ${item.id === selected ? "active" : ""}" data-id="${item.id}"><strong>${item.name}</strong><span class="condition-state ${item.enabled ? "" : "off"}">${item.enabled ? "ON" : "OFF"}</span><small>AND 조건 ${item.rules.length}개</small></button>`).join("") : `<div class="empty">저장된 사용자 조건이 없습니다.</div>`;
  document.querySelectorAll(".condition-item").forEach(button => button.addEventListener("click", () => editCondition(Number(button.dataset.id))));
}

function collectRules() {
  return [...document.querySelectorAll(".rule-row")].map(row => ({
    timeframe: row.querySelector(".rule-timeframe").value,
    left: row.querySelector(".rule-left").value,
    operator: row.querySelector(".rule-operator").value,
    right_mode: row.querySelector(".rule-right-mode").value,
    right: row.querySelector(".rule-right").value,
    value: Number(row.querySelector(".rule-value").value || 0),
  }));
}

async function loadConditions() {
  conditions = await api.conditions();
  renderList();
}

export async function initConditions(toast) {
  notify = toast;
  await loadConditions();
  resetForm();
  document.getElementById("new-condition").addEventListener("click", resetForm);
  document.getElementById("add-rule").addEventListener("click", () => addRule());
  document.getElementById("condition-form").addEventListener("submit", async event => {
    event.preventDefault();
    const id = Number(document.getElementById("condition-id").value || 0);
    const body = {name: document.getElementById("condition-name").value.trim(), enabled: document.getElementById("condition-enabled").checked, rules: collectRules()};
    try {
      if (id) await api.updateCondition(id, body); else await api.createCondition(body);
      await loadConditions(); resetForm(); notify("사용자 조건을 DB에 저장했습니다");
    } catch (error) { notify(error.message, true); }
  });
  document.getElementById("delete-condition").addEventListener("click", async () => {
    const id = Number(document.getElementById("condition-id").value || 0);
    if (!id || !window.confirm("이 조건을 삭제할까요?")) return;
    try { await api.deleteCondition(id); await loadConditions(); resetForm(); notify("조건을 삭제했습니다"); } catch (error) { notify(error.message, true); }
  });
}
