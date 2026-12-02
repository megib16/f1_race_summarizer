/** Canonical origins only: these values are also embedded in security headers. */
export function apiOrigin(value: string | undefined, production: boolean): string {
  if (!value) {
    if (production) throw new Error("Set NEXT_PUBLIC_API_URL before building the frontend");
    return "http://localhost:8000";
  }
  const url = new URL(value);
  if (!["http:", "https:"].includes(url.protocol)) throw new Error("NEXT_PUBLIC_API_URL must be an HTTP(S) origin");
  if (url.pathname !== "/" || url.search || url.hash || url.username || url.password) {
    throw new Error("NEXT_PUBLIC_API_URL must be an origin without a path, credentials or query");
  }
  if (!/^[a-z0-9.[\]:-]+$/i.test(url.hostname)) throw new Error("Invalid API hostname");
  const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  if (production && url.protocol !== "https:" && !loopback) throw new Error("Public production API origins must use HTTPS");
  return url.origin;
}

export function contentSecurityPolicy(nonce: string, origin: string, development: boolean): string {
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(nonce)) throw new Error("Invalid CSP nonce");
  const api = apiOrigin(origin, !development);
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${development ? " 'unsafe-eval'" : ""}`,
    // React team colours and Recharts sizing use style attributes, not executable scripts.
    "style-src 'self' 'unsafe-inline'",
    `connect-src 'self' ${api}${development ? " ws: wss:" : ""}`,
    "img-src 'self' data: blob:",
    "font-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
    "worker-src 'self'",
  ].join("; ");
}
