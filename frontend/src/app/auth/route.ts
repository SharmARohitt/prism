import { NextRequest, NextResponse } from "next/server";
import {
  createSessionToken,
  normalizeUsername,
  passwordsMatch,
  SESSION_COOKIE_NAME,
  SESSION_MAX_AGE_SECONDS,
  verifySessionToken,
} from "@/lib/auth";

function authUnavailable() {
  return NextResponse.json(
    { detail: "Authentication is not configured. Set ADMIN_PASSWORD and AUTH_SESSION_SECRET." },
    { status: 503, headers: { "Cache-Control": "no-store" } },
  );
}

export async function GET(request: NextRequest) {
  const username = verifySessionToken(
    request.cookies.get(SESSION_COOKIE_NAME)?.value,
    process.env.AUTH_SESSION_SECRET,
  );
  if (!username) {
    return NextResponse.json(
      { detail: "Authentication required." },
      { status: 401, headers: { "Cache-Control": "no-store" } },
    );
  }
  return NextResponse.json({ username }, { headers: { "Cache-Control": "no-store" } });
}

export async function POST(request: NextRequest) {
  const sessionSecret = process.env.AUTH_SESSION_SECRET;
  if (
    !process.env.ADMIN_PASSWORD
    || !sessionSecret
    || Buffer.byteLength(sessionSecret, "utf8") < 32
  ) {
    return authUnavailable();
  }

  let credentials: unknown;
  try {
    credentials = await request.json();
  } catch {
    return NextResponse.json({ detail: "Enter a username and password." }, { status: 400 });
  }

  if (!credentials || typeof credentials !== "object") {
    return NextResponse.json({ detail: "Enter a username and password." }, { status: 400 });
  }
  const body = credentials as { username?: unknown; password?: unknown };
  const username = normalizeUsername(body.username);
  if (!username || typeof body.password !== "string") {
    return NextResponse.json({ detail: "Enter a username and password." }, { status: 400 });
  }
  if (!passwordsMatch(body.password, process.env.ADMIN_PASSWORD)) {
    return NextResponse.json(
      { detail: "The password is incorrect." },
      { status: 401, headers: { "Cache-Control": "no-store" } },
    );
  }

  const response = NextResponse.json(
    { username },
    { headers: { "Cache-Control": "no-store" } },
  );
  response.cookies.set({
    name: SESSION_COOKIE_NAME,
    value: createSessionToken(username, sessionSecret),
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "lax",
    path: "/",
    maxAge: SESSION_MAX_AGE_SECONDS,
  });
  return response;
}

export async function DELETE() {
  const response = NextResponse.json(
    { success: true },
    { headers: { "Cache-Control": "no-store" } },
  );
  response.cookies.set({
    name: SESSION_COOKIE_NAME,
    value: "",
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "lax",
    path: "/",
    maxAge: 0,
  });
  return response;
}
