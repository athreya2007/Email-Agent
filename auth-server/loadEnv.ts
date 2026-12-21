import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const AUTH_DIR = path.dirname(fileURLToPath(import.meta.url));
const ROOT_DIR = path.resolve(AUTH_DIR, "..");

function parseAndApplyEnv(filePath: string): void {
  if (!fs.existsSync(filePath)) return;
  const raw = fs.readFileSync(filePath, "utf8").replace(/^\uFEFF/, "");
  for (const line of raw.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const eq = trimmed.indexOf("=");
    if (eq === -1) continue;
    let key = trimmed.slice(0, eq).trim().toUpperCase().replace(/\s+/g, "_");
    if (key === "GROQ_API") key = "GROQ_API_KEY";
    let val = trimmed.slice(eq + 1).trim();
    if (
      (val.startsWith('"') && val.endsWith('"')) ||
      (val.startsWith("'") && val.endsWith("'"))
    ) {
      val = val.slice(1, -1);
    }
    if (key && process.env[key] === undefined) {
      process.env[key] = val;
    }
  }
}

parseAndApplyEnv(path.join(ROOT_DIR, ".env"));
parseAndApplyEnv(path.join(ROOT_DIR, "database", "email-agent-credentials.env"));
