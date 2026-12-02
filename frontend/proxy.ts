import { randomBytes } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import { apiOrigin, contentSecurityPolicy } from "./app/lib/security-config";

export function proxy(request: NextRequest) {
  const nonce = randomBytes(16).toString("base64");
  const development = process.env.NODE_ENV === "development";
  const origin = apiOrigin(process.env.NEXT_PUBLIC_API_URL, !development);
  const csp = contentSecurityPolicy(nonce, origin, development);
  const headers = new Headers(request.headers);
  // Never accept an attacker-selected policy or nonce from request headers.
  headers.set("x-nonce", nonce);
  headers.set("Content-Security-Policy", csp);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", csp);
  response.headers.set("Cache-Control", "private, no-store");
  if (request.nextUrl.protocol === "https:") {
    response.headers.set("Strict-Transport-Security", "max-age=31536000");
  }
  return response;
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico|fonts/).*)"],
};
