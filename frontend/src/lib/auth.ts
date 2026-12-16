import { createHmac, timingSafeEqual } from "node:crypto";

export const SESSION_COOKIE_NAME = "commitsense_session";
export const SESSION_MAX_AGE_SECONDS = 8 * 60 * 60;

type SessionPayload = {
  username: string;
  expiresAt: number;
};

export function normalizeUsername(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const username = value.trim();
  if (
    !username
    || Array.from(username).length > 64
    || /[\u0000-\u001f\u007f]/u.test(username)
  ) {
    return null;
  }
  return username;
}

export function passwordsMatch(input: unknown, configured: string | undefined): boolean {
  if (typeof input !== "string" || !configured) return false;
  const inputBytes = Buffer.from(input, "utf8");
  const configuredBytes = Buffer.from(configured, "utf8");
  return inputBytes.length === configuredBytes.length
    && timingSafeEqual(inputBytes, configuredBytes);
}

export function createSessionToken(
  username: string,
  secret: string,
  now = Math.floor(Date.now() / 1000),
): string {
  if (Buffer.byteLength(secret, "utf8") < 32) {
    throw new Error("AUTH_SESSION_SECRET must be at least 32 bytes.");
  }
  const payload: SessionPayload = {
    username,
    expiresAt: now + SESSION_MAX_AGE_SECONDS,
  };
  const encodedPayload = Buffer.from(JSON.stringify(payload), "utf8").toString("base64url");
  const signature = createHmac("sha256", secret).update(encodedPayload).digest("base64url");
  return `${encodedPayload}.${signature}`;
}

export function verifySessionToken(
  token: string | undefined,
  secret: string | undefined,
  now = Math.floor(Date.now() / 1000),
): string | null {
  if (!token || !secret || Buffer.byteLength(secret, "utf8") < 32 || token.length > 2048) {
    return null;
  }
  const parts = token.split(".");
  if (parts.length !== 2) return null;

  const [encodedPayload, providedSignature] = parts;
  const expectedSignature = createHmac("sha256", secret)
    .update(encodedPayload)
    .digest();
  const actualSignature = Buffer.from(providedSignature, "base64url");
  if (
    actualSignature.length !== expectedSignature.length
    || !timingSafeEqual(actualSignature, expectedSignature)
  ) {
    return null;
  }

  try {
    const payload = JSON.parse(
      Buffer.from(encodedPayload, "base64url").toString("utf8"),
    ) as Partial<SessionPayload>;
    const username = normalizeUsername(payload.username);
    if (
      !username
      || username !== payload.username
      || !Number.isInteger(payload.expiresAt)
      || (payload.expiresAt ?? 0) <= now
    ) {
      return null;
    }
    return username;
  } catch {
    return null;
  }
}
