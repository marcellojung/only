import {api} from "./api.js";

const svg = document.getElementById("price-chart");
const wrap = document.getElementById("chart-wrap");
const tooltip = document.getElementById("chart-tooltip");
const drawButton = document.getElementById("draw-line");
let symbol = "";
let period = "30m";
let rows = [];
let visibleCount = 200;
let drawing = false;
let pendingPoint = null;

const NS = "http://www.w3.org/2000/svg";
const make = (tag, attrs = {}) => {
  const el = document.createElementNS(NS, tag);
  Object.entries(attrs).forEach(([key, value]) => el.setAttribute(key, value));
  return el;
};

function movingAverage(data, size) {
  let sum = 0;
  return data.map((row, i) => {
    sum += Number(row.close);
    if (i >= size) sum -= Number(data[i - size].close);
    return i >= size - 1 ? sum / size : null;
  });
}

function formatPrice(value) { return Math.round(value).toLocaleString("ko-KR"); }
function rowKey(row) { return row.start || row.date; }
function rowDate(row) {
  const raw = rowKey(row);
  return period === "daily" ? `${raw.slice(4, 6)}/${raw.slice(6, 8)}` : raw.slice(5, 16).replace("T", " ");
}
function storageKey() { return `kis-chart-lines:${symbol}:${period}`; }
function loadLines() {
  try { return JSON.parse(localStorage.getItem(storageKey()) || "[]"); } catch (_) { return []; }
}
function saveLines(lines) { localStorage.setItem(storageKey(), JSON.stringify(lines)); }

function setDrawing(enabled) {
  drawing = enabled;
  pendingPoint = null;
  drawButton.classList.toggle("active", drawing);
  drawButton.setAttribute("aria-pressed", String(drawing));
  wrap.classList.toggle("drawing", drawing);
  wrap.querySelector(".draw-guide")?.remove();
  if (drawing) {
    const guide = document.createElement("div");
    guide.className = "draw-guide";
    guide.textContent = "차트에서 추세선 시작점을 클릭하세요";
    wrap.append(guide);
  }
  render();
}

function zoom(delta) {
  const total = Math.min(200, rows.length);
  if (!total) return;
  const minimum = Math.min(30, total);
  const current = Math.min(visibleCount, total);
  visibleCount = Math.max(minimum, Math.min(total, current + delta));
  render();
}

function updateZoomControls(displayed) {
  const total = Math.min(200, rows.length);
  const zoomIn = document.getElementById("zoom-in");
  const zoomOut = document.getElementById("zoom-out");
  zoomIn.disabled = displayed <= Math.min(30, total);
  zoomOut.disabled = displayed >= total;
  zoomIn.title = `현재 ${displayed}봉 · 최소 ${Math.min(30, total)}봉`;
  zoomOut.title = `현재 ${displayed}봉 · 최대 ${total}봉`;
}

function render() {
  const width = Math.max(wrap.clientWidth, 600);
  const height = wrap.clientHeight;
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.replaceChildren();
  if (!rows.length) {
    updateZoomControls(0);
    const label = make("text", {x: width / 2, y: height / 2, "text-anchor": "middle", class: "no-data"});
    label.textContent = "저장된 차트 데이터가 없습니다";
    svg.append(label);
    return;
  }

  const startIndex = Math.max(0, rows.length - visibleCount);
  const data = rows.slice(startIndex);
  updateZoomControls(data.length);
  const margin = {top: 18, right: 66, bottom: 24, left: 12};
  const volumeHeight = 78;
  const priceBottom = height - volumeHeight - 34;
  const plotWidth = width - margin.left - margin.right;
  const allPrices = data.flatMap(row => [Number(row.high), Number(row.low)]);
  const min = Math.min(...allPrices), max = Math.max(...allPrices);
  const pad = Math.max((max - min) * .08, max * .003);
  const yMin = min - pad, yMax = max + pad;
  const x = i => margin.left + (i + .5) * plotWidth / data.length;
  const y = value => margin.top + (yMax - value) / (yMax - yMin) * (priceBottom - margin.top);
  const priceAtY = yy => yMax - (yy - margin.top) / (priceBottom - margin.top) * (yMax - yMin);
  const maxVolume = Math.max(...data.map(row => Number(row.volume)), 1);
  const candleWidth = Math.max(1.2, Math.min(9, plotWidth / data.length * .62));

  for (let i = 0; i <= 5; i++) {
    const value = yMin + (yMax - yMin) * i / 5;
    const yy = y(value);
    svg.append(make("line", {x1: margin.left, y1: yy, x2: width - margin.right, y2: yy, class: "grid-line"}));
    const label = make("text", {x: width - margin.right + 8, y: yy + 3, class: "axis-label"});
    label.textContent = formatPrice(value);
    svg.append(label);
  }

  const countLabel = make("text", {x: margin.left + 4, y: margin.top + 10, class: "axis-label"});
  countLabel.textContent = `${data.length}봉 표시 · 전체 ${rows.length}봉`;
  svg.append(countLabel);

  data.forEach((row, i) => {
    const open = Number(row.open), close = Number(row.close), high = Number(row.high), low = Number(row.low);
    const klass = close >= open ? "candle-up" : "candle-down";
    svg.append(make("line", {x1: x(i), y1: y(high), x2: x(i), y2: y(low), class: klass}));
    svg.append(make("rect", {x: x(i) - candleWidth / 2, y: Math.min(y(open), y(close)), width: candleWidth, height: Math.max(1, Math.abs(y(open) - y(close))), class: klass}));
    const volume = Number(row.volume);
    const vh = volume / maxVolume * (volumeHeight - 14);
    svg.append(make("rect", {x: x(i) - candleWidth / 2, y: height - margin.bottom - vh, width: candleWidth, height: vh, class: close >= open ? "volume-up" : "volume-down"}));
  });

  const linePath = (values, klass) => {
    let d = "";
    values.forEach((value, i) => { if (value !== null) d += `${d ? "L" : "M"}${x(i)},${y(value)} `; });
    if (d) svg.append(make("path", {d, class: klass}));
  };
  const fullMa20 = movingAverage(rows, 20).slice(startIndex);
  const fullMa120 = movingAverage(rows, 120).slice(startIndex);
  if (document.getElementById("toggle-ma20").checked) linePath(fullMa20, "ma20-line");
  if (document.getElementById("toggle-ma120").checked) linePath(fullMa120, "ma120-line");

  for (const line of loadLines()) {
    const first = data.findIndex(row => rowKey(row) === line.start.key);
    const second = data.findIndex(row => rowKey(row) === line.end.key);
    if (first < 0 || second < 0) continue;
    svg.append(make("line", {x1: x(first), y1: y(line.start.price), x2: x(second), y2: y(line.end.price), class: "user-trend-line"}));
    svg.append(make("circle", {cx: x(first), cy: y(line.start.price), r: 4, class: "user-trend-point"}));
    svg.append(make("circle", {cx: x(second), cy: y(line.end.price), r: 4, class: "user-trend-point"}));
  }
  if (pendingPoint) {
    const index = data.findIndex(row => rowKey(row) === pendingPoint.key);
    if (index >= 0) svg.append(make("circle", {cx: x(index), cy: y(pendingPoint.price), r: 5, class: "user-trend-point"}));
  }

  const tickStep = Math.max(1, Math.floor(data.length / 6));
  data.forEach((row, i) => {
    if (i % tickStep) return;
    const label = make("text", {x: x(i), y: height - 6, "text-anchor": "middle", class: "axis-label"});
    label.textContent = rowDate(row);
    svg.append(label);
  });

  const overlay = make("rect", {x: margin.left, y: margin.top, width: plotWidth, height: priceBottom - margin.top, fill: "transparent"});
  const localPoint = event => {
    const point = svg.createSVGPoint(); point.x = event.clientX; point.y = event.clientY;
    return point.matrixTransform(svg.getScreenCTM().inverse());
  };
  overlay.addEventListener("mousemove", event => {
    if (drawing) return;
    const local = localPoint(event);
    const index = Math.max(0, Math.min(data.length - 1, Math.floor((local.x - margin.left) / plotWidth * data.length)));
    const row = data[index];
    tooltip.hidden = false;
    tooltip.innerHTML = `<b>${rowDate(row)}</b><br>시 ${formatPrice(row.open)} · 고 ${formatPrice(row.high)}<br>저 ${formatPrice(row.low)} · 종 ${formatPrice(row.close)}<br>거래량 ${Number(row.volume).toLocaleString("ko-KR")}`;
    tooltip.style.left = `${Math.min(wrap.clientWidth - 160, Math.max(8, event.offsetX + 12))}px`;
    tooltip.style.top = `${Math.max(8, event.offsetY - 72)}px`;
  });
  overlay.addEventListener("mouseleave", () => { tooltip.hidden = true; });
  overlay.addEventListener("click", event => {
    if (!drawing) return;
    const local = localPoint(event);
    const index = Math.max(0, Math.min(data.length - 1, Math.floor((local.x - margin.left) / plotWidth * data.length)));
    const point = {key: rowKey(data[index]), price: Math.round(priceAtY(Math.max(margin.top, Math.min(priceBottom, local.y))))};
    if (!pendingPoint) {
      pendingPoint = point;
      const guide = wrap.querySelector(".draw-guide");
      if (guide) guide.textContent = "추세선 끝점을 클릭하세요";
      render();
      return;
    }
    const lines = loadLines();
    lines.push({start: pendingPoint, end: point});
    saveLines(lines);
    setDrawing(false);
  });
  svg.append(overlay);
}

export async function setChartSymbol(nextSymbol) {
  const changed = symbol !== nextSymbol;
  const wasShowingAll = visibleCount >= Math.min(200, rows.length);
  symbol = nextSymbol;
  if (!symbol) return;
  if (changed) setDrawing(false);
  rows = await api.candles(symbol, period);
  const total = Math.min(200, rows.length);
  visibleCount = changed || wasShowingAll ? total : Math.max(Math.min(30, total), Math.min(visibleCount, total));
  render();
}

export async function setChartPeriod(nextPeriod) {
  period = nextPeriod;
  setDrawing(false);
  document.querySelectorAll(".period").forEach(button => button.classList.toggle("active", button.dataset.period === period));
  if (symbol) rows = await api.candles(symbol, period);
  visibleCount = Math.min(200, rows.length);
  render();
}

document.querySelectorAll(".period").forEach(button => button.addEventListener("click", () => setChartPeriod(button.dataset.period)));
document.getElementById("toggle-ma20").addEventListener("change", render);
document.getElementById("toggle-ma120").addEventListener("change", render);
document.getElementById("zoom-in").addEventListener("click", () => zoom(-20));
document.getElementById("zoom-out").addEventListener("click", () => zoom(20));
drawButton.addEventListener("click", () => setDrawing(!drawing));
document.getElementById("clear-lines").addEventListener("click", () => { saveLines([]); setDrawing(false); });
wrap.addEventListener("wheel", event => { event.preventDefault(); zoom(event.deltaY < 0 ? -20 : 20); }, {passive: false});
window.addEventListener("resize", render);
