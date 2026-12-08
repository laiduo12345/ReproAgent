import { spawnSync } from "node:child_process";
import { writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const result = spawnSync(
  "uv",
  [
    "run",
    "--locked",
    "python",
    "-c",
    "import json; from reproagent.api.main import app; print(json.dumps(app.openapi(), ensure_ascii=True, indent=2))",
  ],
  {
    cwd: fileURLToPath(new URL("../../../backend/", import.meta.url)),
    encoding: "utf8",
  },
);
if (result.error) throw result.error;
if (result.status !== 0) {
  process.stderr.write(result.stderr);
  process.exit(result.status ?? 1);
}
const schema = JSON.parse(result.stdout);
writeFileSync(
  new URL("../openapi.json", import.meta.url),
  JSON.stringify(schema, null, 2) + "\n",
);
