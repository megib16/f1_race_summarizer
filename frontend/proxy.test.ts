import { afterEach, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { proxy } from "./proxy";

afterEach(() => vi.unstubAllEnvs());

it("generates a new nonce for each request and replaces client-chosen security headers", () => {
  vi.stubEnv("NODE_ENV", "production");
  vi.stubEnv("NEXT_PUBLIC_API_URL", "https://api.example.com");
  const request = new NextRequest("https://dashboard.example.com/", {
    headers: { "x-nonce": "attacker", "Content-Security-Policy": "script-src 'unsafe-inline'" },
  });
  const one = proxy(request);
  const two = proxy(request);
  const policy = one.headers.get("content-security-policy")!;
  expect(policy).not.toEqual(two.headers.get("content-security-policy"));
  expect(policy).not.toContain("attacker");
  expect(one.headers.get("x-middleware-request-content-security-policy")).toEqual(policy);
  const nonce = one.headers.get("x-middleware-request-x-nonce");
  expect(policy).toContain(`'nonce-${nonce}'`);
  expect(one.headers.get("cache-control")).toBe("private, no-store");
  expect(one.headers.get("strict-transport-security")).toBe("max-age=31536000");
});
