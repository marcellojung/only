import {initMarket, refreshMarket} from "./market.js?v=20260717-3";
import {initConditions} from "./conditions.js";

const toast = document.getElementById("toast");
let toastTimer;
function notify(message, isError = false) {
  clearTimeout(toastTimer);
  toast.textContent = message;
  toast.style.background = isError ? "#df3f54" : "#172235";
  toast.hidden = false;
  toastTimer = setTimeout(() => { toast.hidden = true; }, 3000);
}

document.querySelectorAll(".nav-item").forEach(button => button.addEventListener("click", () => {
  document.querySelectorAll(".nav-item").forEach(item => item.classList.toggle("active", item === button));
  document.querySelectorAll(".view").forEach(view => view.classList.toggle("active", view.id === `${button.dataset.view}-view`));
}));

function updateClock() {
  document.getElementById("clock").textContent = new Intl.DateTimeFormat("ko-KR", {dateStyle: "short", timeStyle: "medium", hour12: false}).format(new Date());
}
updateClock();
setInterval(updateClock, 1000);

try {
  await Promise.all([initMarket(notify), initConditions(notify)]);
  setInterval(() => refreshMarket().catch(error => notify(error.message, true)), 5000);
} catch (error) {
  notify(error.message, true);
}
