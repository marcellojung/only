import { existsSync } from "node:fs";
import { spawn } from "node:child_process";
import path from "node:path";

const root = process.cwd();
const windows = process.platform === "win32";
const python = path.join(root, ".venv", windows ? "Scripts/python.exe" : "bin/python");

if (!existsSync(python)) {
  console.error("FastAPI 가상환경이 없습니다. 먼저 `pnpm setup:backend`를 실행해 주세요.");
  process.exit(1);
}

const backend = spawn(python, ["-m", "uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"], { cwd: root, stdio: "inherit" });
const frontend = spawn(windows ? "pnpm.cmd" : "pnpm", ["dev"], { cwd: root, stdio: "inherit" });
// 개발 모드에서는 trader/.env가 있을 때만 자동매매를 함께 띄운다(종료돼도 나머지는 유지).
const trader = existsSync(path.join(root, "trader", ".env"))
  ? spawn(python, [path.join(root, "trader", "app.py")], { cwd: path.join(root, "trader"), stdio: "inherit", env: { ...process.env, TRADER_OPEN_BROWSER: "false" } })
  : null;

function stop(signal = "SIGTERM") {
  backend.kill(signal);
  frontend.kill(signal);
  trader?.kill(signal);
}

process.on("SIGINT", () => stop("SIGINT"));
process.on("SIGTERM", () => stop("SIGTERM"));
backend.on("exit", (code) => { frontend.kill(); trader?.kill(); process.exit(code ?? 0); });
frontend.on("exit", (code) => { backend.kill(); trader?.kill(); process.exit(code ?? 0); });
