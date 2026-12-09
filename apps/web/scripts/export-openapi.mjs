import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const result = spawnSync(
  "uv",
  [
    "run",
    "--locked",
    "python",
    "-m",
    "reproagent.api.export_openapi",
    "--output",
    fileURLToPath(new URL("../openapi.json", import.meta.url)),
  ],
  {
    cwd: fileURLToPath(new URL("../../../backend/", import.meta.url)),
    stdio: "inherit",
  },
);
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
