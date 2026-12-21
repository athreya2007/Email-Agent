import "./loadEnv.ts";
import { betterAuth } from "better-auth";
import { admin } from "better-auth/plugins";
import { Pool } from "pg";

const rawDbUrl =
  (process.env.LAYERBASE_DATABASE_URL || process.env.DATABASE_URL || "").trim();

const connectionString = rawDbUrl.startsWith("postgres://")
  ? `postgresql://${rawDbUrl.slice("postgres://".length)}`
  : rawDbUrl;

const needsSsl =
  connectionString.length > 0 &&
  !connectionString.includes("localhost") &&
  !connectionString.includes("127.0.0.1");

const baseURL = (
  process.env.BETTER_AUTH_URL ||
  process.env.RENDER_EXTERNAL_URL ||
  "http://localhost:8000"
).replace(/\/+$/, "");

const extraOrigins = (process.env.CORS_ORIGINS || "")
  .split(",")
  .map((s) => s.trim())
  .filter(Boolean);

const trustedOrigins = Array.from(
  new Set([
    baseURL,
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    ...(process.env.RENDER_EXTERNAL_URL
      ? [process.env.RENDER_EXTERNAL_URL.replace(/\/+$/, "")]
      : []),
    ...extraOrigins,
  ]),
);

const pool = new Pool({
  connectionString,
  ssl: needsSsl ? { rejectUnauthorized: false } : undefined,
  max: 5,
  connectionTimeoutMillis: 20000,
});

export const auth = betterAuth({
  baseURL,
  secret: process.env.BETTER_AUTH_SECRET || process.env.SESSION_SECRET,
  database: pool,
  emailAndPassword: {
    enabled: false,
  },
  socialProviders: {
    google: {
      clientId: process.env.GOOGLE_CLIENT_ID || "",
      clientSecret: process.env.GOOGLE_CLIENT_SECRET || "",
      accessType: "offline",
      prompt: "select_account consent",
      scope: [
        "openid",
        "email",
        "profile",
        "https://www.googleapis.com/auth/gmail.send",
      ],
    },
  },
  trustedOrigins,
  advanced: {
    database: {
      joins: true,
    },
  },
  plugins: [admin()],
});
