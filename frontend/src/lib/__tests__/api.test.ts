import { afterEach, describe, expect, it, vi } from "vitest";
import { APIError, api, apiFetch } from "../api";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("apiFetch", () => {
  it("throws a typed error with HTTP status and FastAPI detail", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ detail: { message: "Branch is inaccessible" } }),
      { status: 409, headers: { "Content-Type": "application/json" } },
    )));

    const error = await apiFetch("/api/repositories/repo/branches/select").catch((value: unknown) => value);
    expect(error).toBeInstanceOf(APIError);
    expect((error as APIError).status).toBe(409);
    expect((error as APIError).detail).toEqual({ message: "Branch is inaccessible" });
  });

  it("merges caller headers without losing the JSON content type", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }));
    vi.stubGlobal("fetch", fetchMock);

    await apiFetch("/health", { headers: { "X-Request-Id": "request-1" } });
    expect(fetchMock.mock.calls[0][0]).toBe("/health");
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    const headers = new Headers(init.headers);
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.get("X-Request-Id")).toBe("request-1");
  });

  it("requests the recorded-commit digest without a day window", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({}), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }));
    vi.stubGlobal("fetch", fetchMock);

    await api.getActivityDigest("repo", true, "main");

    expect(fetchMock.mock.calls[0][0]).toBe(
      "/api/repositories/repo/commits/digest?refresh=true&branch=main",
    );
  });
});
