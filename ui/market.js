import {api} from "./api.js";
import {setChartSymbol} from "./chart.js?v=20260717-3";

let status = null;
let selectedSymbol = "";
let notify = () => {};

function price(value) { return value == null ? "-" : Number(value).toLocaleString("ko-KR"); }
function askSymbol(message) {
  const symbol = (window.prompt(message) || "").trim();
  if (!symbol) return "";
  if (!/^\d{6}$/.test(symbol)) { notify("종목코드는 6자리 숫자여야 합니다", true); return ""; }
  return symbol;
}

function renderWatchlist() {
  const list = document.getElementById("watchlist");
  document.getElementById("symbol-count").textContent = status.symbols.length;
  list.innerHTML = status.symbols.map(code => {
    const tick = status.last_tick[code] || {};
    const name = status.symbol_names?.[code] || code;
    return `<button class="watch-item ${code === selectedSymbol ? "active" : ""}" data-symbol="${code}">
      <span class="watch-code">${name}</span><span class="watch-price">${price(tick.price)}</span>
      <span class="watch-time">${code} · ${tick.at ? tick.at.slice(11, 19) : "체결 대기"}</span><span class="watch-volume">${tick.volume ? `+${price(tick.volume)}주` : ""}</span>
    </button>`;
  }).join("");
  list.querySelectorAll("button").forEach(button => button.addEventListener("click", () => selectSymbol(button.dataset.symbol)));
}

function renderStrategies() {
  document.getElementById("strategy-list").innerHTML = status.strategies.map(item => `<div class="strategy-row">
    <strong>${item.name}</strong><button class="toggle ${item.enabled ? "on" : ""}" aria-label="${item.name} ${item.enabled ? "끄기" : "켜기"}" data-code="${item.code}" data-enabled="${item.enabled ? 0 : 1}"></button>
    <small>${item.description}</small></div>`).join("");
  document.querySelectorAll(".toggle[data-code]").forEach(button => button.addEventListener("click", async () => {
    try { await api.strategy(button.dataset.code, button.dataset.enabled === "1"); await refreshMarket(); notify("전략 설정을 저장했습니다"); } catch (error) { notify(error.message, true); }
  }));
}

function renderStatus() {
  const online = status.websocket_connected;
  const badge = document.getElementById("connection-badge");
  badge.textContent = online ? "실시간 연결" : "연결 끊김";
  badge.className = `badge ${online ? "online" : "danger"}`;
  document.getElementById("market-summary").textContent = `실전투자 · ${status.symbols.join(" · ")} · 1회 최대 ${price(status.max_order_krw)}원`;
  document.getElementById("ws-status").textContent = online ? "정상" : "재연결 중";
  document.getElementById("daily-orders").textContent = `${status.daily_orders} / ${status.max_daily_orders}`;
  document.getElementById("last-error").textContent = status.last_error || "없음";
  const signal = status.last_signals[selectedSymbol];
  document.getElementById("last-signal").textContent = signal ? `${signal.side} · ${signal.reason}` : "판정 대기";
  const armed = document.getElementById("armed-badge");
  armed.textContent = status.paused ? "정지" : status.live_order_armed ? "실주문 ON" : "주문 잠금";
  armed.className = `badge ${status.paused || status.live_order_armed ? "danger" : ""}`;
  const emergency = document.getElementById("emergency-button");
  emergency.textContent = status.paused ? "자동매매 재개" : "신규 주문 긴급 정지";
  emergency.classList.toggle("resume", status.paused);
}

async function renderOrders() {
  const orders = await api.orders();
  const body = document.getElementById("orders-body");
  body.innerHTML = orders.length ? orders.map(order => `<tr><td>${order.created_at.slice(5, 19).replace("T", " ")}</td><td>${order.symbol}</td><td>${order.side}</td><td>${price(order.qty)}</td><td>${price(order.price)}</td><td>${order.strategy || "-"}</td><td>${order.status}</td></tr>`).join("") : `<tr><td colspan="7" class="empty">주문 내역이 없습니다.</td></tr>`;
}

async function selectSymbol(code) {
  selectedSymbol = code;
  renderWatchlist();
  const name = status.symbol_names?.[code] || code;
  document.getElementById("selected-code").textContent = `${name} · ${code} · KRX`;
  const tick = status.last_tick[code];
  document.getElementById("selected-price").textContent = price(tick?.price);
  document.getElementById("selected-change").textContent = tick ? `최근 체결 ${tick.at.slice(11, 19)} · ${price(tick.volume)}주` : "실시간 체결 대기";
  await setChartSymbol(code);
  renderStatus();
}

export async function refreshMarket() {
  status = await api.status();
  if (!selectedSymbol) selectedSymbol = status.symbols[0] || "";
  renderWatchlist(); renderStatus(); renderStrategies();
  if (selectedSymbol) {
    const name = status.symbol_names?.[selectedSymbol] || selectedSymbol;
    document.getElementById("selected-code").textContent = `${name} · ${selectedSymbol} · KRX`;
  }
  const tick = status.last_tick[selectedSymbol];
  document.getElementById("selected-price").textContent = price(tick?.price);
  if (tick) document.getElementById("selected-change").textContent = `최근 체결 ${tick.at.slice(11, 19)} · ${price(tick.volume)}주`;
  await renderOrders();
  if (selectedSymbol) await setChartSymbol(selectedSymbol);
  return status;
}

export async function initMarket(toast) {
  notify = toast;
  await refreshMarket();
  await selectSymbol(selectedSymbol);
  document.getElementById("emergency-button").addEventListener("click", async () => {
    try { await api.pause(!status.paused); await refreshMarket(); notify(status.paused ? "자동매매를 정지했습니다" : "자동매매를 재개했습니다"); } catch (error) { notify(error.message, true); }
  });
  document.getElementById("add-symbol").addEventListener("click", async () => {
    const symbol = askSymbol("추가할 국내주식 종목코드 6자리를 입력하세요");
    if (!symbol) return;
    try {
      const result = await api.addSymbol(symbol);
      await refreshMarket();
      notify(result.added ? `${result.name || symbol} 종목을 추가했습니다` : result.message);
    } catch (error) { notify(error.message, true); }
  });
  document.getElementById("load-symbol-chart").addEventListener("click", async () => {
    const symbol = askSymbol("차트를 불러올 국내주식 종목코드 6자리를 입력하세요");
    if (!symbol) return;
    try {
      if (!status.symbols.includes(symbol)) {
        await api.addSymbol(symbol);
        await refreshMarket();
      }
      await selectSymbol(symbol);
      notify(`${status.symbol_names?.[symbol] || symbol} 차트를 불러왔습니다`);
    } catch (error) { notify(error.message, true); }
  });
}
