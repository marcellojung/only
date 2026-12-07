let controlKey = sessionStorage.getItem("kis-control-key") || "";
const controlInput = document.getElementById("control-key-input");
controlInput.value = controlKey;
controlInput.addEventListener("change", () => {
  controlKey = controlInput.value.trim();
  if (controlKey) sessionStorage.setItem("kis-control-key", controlKey);
  else sessionStorage.removeItem("kis-control-key");
});

export function getControlKey() {
  controlKey = controlInput.value.trim();
  if (controlKey) sessionStorage.setItem("kis-control-key", controlKey);
  return controlKey;
}

export async function request(path, options = {}) {
  const response = await fetch(path, options);
  if (!response.ok) {
    let message = response.statusText;
    try { message = (await response.json()).detail || message; } catch (_) {}
    if (response.status === 403) {
      controlKey = "";
      controlInput.value = "";
      sessionStorage.removeItem("kis-control-key");
    }
    throw new Error(message);
  }
  return response.json();
}

export function mutate(path, method, body) {
  const key = getControlKey();
  if (!key) return Promise.reject(new Error("CONTROL_KEY가 필요합니다"));
  return request(path, {
    method,
    headers: {"content-type": "application/json", "x-control-key": key},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export const api = {
  status: () => request("/api/status"),
  candles: (symbol, period) => request(period === "daily" ? `/api/daily/${symbol}?limit=200` : `/api/candles/${symbol}?limit=200`),
  orders: () => request("/api/orders?limit=20"),
  conditions: () => request("/api/conditions"),
  pause: paused => mutate("/api/control", "POST", {paused}),
  strategy: (code, enabled) => mutate(`/api/strategies/${code}`, "POST", {enabled}),
  addSymbol: symbol => mutate("/api/symbols", "POST", {symbol}),
  createCondition: body => mutate("/api/conditions", "POST", body),
  updateCondition: (id, body) => mutate(`/api/conditions/${id}`, "PUT", body),
  deleteCondition: id => mutate(`/api/conditions/${id}`, "DELETE"),
};
