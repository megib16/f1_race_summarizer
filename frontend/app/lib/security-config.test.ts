import { describe, expect, it } from "vitest";
import { apiOrigin, contentSecurityPolicy } from "./security-config";

describe("browser security policy", () => {
  it("allows only an explicit HTTPS public API origin in production", () => {
    expect(apiOrigin("https://api.example.com/", true)).toBe("https://api.example.com");
    expect(apiOrigin("http://localhost:8000", true)).toBe("http://localhost:8000");
    for (const input of ["http://api.example.com", "https://user:password@api.example.com", "https://api.example.com/path", "https://api.example.com;script-src*"]) {
      expect(() => apiOrigin(input, true)).toThrow();
    }
  });

  it("requires a nonce for scripts without allowing inline scripts or eval in production", () => {
    const policy = contentSecurityPolicy("SGVsbG9Ob25jZQ==", "https://api.example.com", false);
    const script = policy.split("; ").find((part) => part.startsWith("script-src"));
    expect(script).toContain("'nonce-SGVsbG9Ob25jZQ=='");
    expect(script).toContain("'strict-dynamic'");
    expect(script).not.toContain("'unsafe-inline'");
    expect(script).not.toContain("'unsafe-eval'");
    expect(policy).toContain("connect-src 'self' https://api.example.com;");
    expect(policy).toContain("frame-ancestors 'none'");
    expect(() => contentSecurityPolicy("bad'; script-src *", "https://api.example.com", false)).toThrow();
  });
});
