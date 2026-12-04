// callback.html holds no token: it hands session_id and state to the chat tab over a
// BroadcastChannel (same origin, same browser).

export const CONSENT_CHANNEL = "team-assistant-consent";

export interface ConsentReturn {
  sessionUri: string;
  state: string;
}

export interface ConsentAck {
  ok: boolean;
  message: string;
}

export type Acceptance = "send" | "unknown-state" | "nothing-waiting";

export function readReturn(url: URL): ConsentReturn | null {
  const sessionUri = url.searchParams.get("session_id") ?? "";
  const state = url.searchParams.get("state") ?? "";
  return sessionUri && state ? { sessionUri, state } : null;
}

export function asReturn(value: unknown): ConsentReturn | null {
  if (typeof value !== "object" || value === null) return null;
  const { sessionUri, state } = value as Record<string, unknown>;
  return typeof sessionUri === "string" && typeof state === "string" && sessionUri && state
    ? { sessionUri, state }
    : null;
}

// Whether the chat tab may send this return: only for the state its question waits for.
export function acceptReturn(waiting: string | null, got: ConsentReturn): Acceptance {
  if (waiting === null) return "nothing-waiting";
  return got.state === waiting ? "send" : "unknown-state";
}

export function readAck(value: unknown, state: string): ConsentAck | null {
  if (typeof value !== "object" || value === null) return null;
  const { ack, ok, message } = value as Record<string, unknown>;
  if (ack !== state || typeof ok !== "boolean") return null;
  return { ok, message: typeof message === "string" ? message : "" };
}
