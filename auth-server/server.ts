import http from "node:http";
import { toNodeHandler } from "better-auth/node";
import { auth } from "./auth.ts";

const HOST = process.env.BETTER_AUTH_INTERNAL_HOST || "127.0.0.1";
const PORT = Number(process.env.BETTER_AUTH_PORT || "3001");
const authHandler = toNodeHandler(auth);

function toWebHeaders(rawHeaders: http.IncomingHttpHeaders): Headers {
  const headers = new Headers();
  for (const [k, v] of Object.entries(rawHeaders)) {
    if (v === undefined) continue;
    if (Array.isArray(v)) {
      for (const item of v) headers.append(k, item);
    } else {
      headers.set(k, v);
    }
  }
  return headers;
}

const server = http.createServer(async (req, res) => {
  const url = req.url || "/";

  if (url === "/internal/health") {
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ ok: true }));
    return;
  }

  if (url === "/internal/gmail-token" && req.method === "GET") {
    try {
      const headers = toWebHeaders(req.headers);
      const session = await auth.api.getSession({ headers });
      if (!session?.user) {
        res.writeHead(401, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ error: "Unauthorized" }));
        return;
      }

      const accounts = await auth.api.listUserAccounts({ headers });
      const googleAccount = Array.isArray(accounts)
        ? accounts.find((acc) => acc.providerId === "google")
        : null;
      if (!googleAccount?.id) {
        res.writeHead(400, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ error: "No linked Gmail account found." }));
        return;
      }

      const tokenRes = await auth.api.getAccessToken({
        body: {
          accountId: googleAccount.id,
        },
        headers,
      });

      const scopes =
        Array.isArray(tokenRes?.scopes) && tokenRes.scopes.length > 0
          ? tokenRes.scopes
          : Array.isArray(googleAccount.scopes)
            ? googleAccount.scopes
            : [];
      const hasGmailSend = scopes.includes("https://www.googleapis.com/auth/gmail.send");

      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          user: session.user,
          access_token: tokenRes?.accessToken || "",
          access_token_expires_at: tokenRes?.accessTokenExpiresAt || null,
          scopes,
          has_gmail_send: hasGmailSend,
        }),
      );
    } catch (err) {
      res.writeHead(500, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          error: err instanceof Error ? err.message : "Token lookup failed",
        }),
      );
    }
    return;
  }

  return authHandler(req, res);
});

server.listen(PORT, HOST, () => {
  console.log(`Better Auth handler listening on http://${HOST}:${PORT}`);
});
