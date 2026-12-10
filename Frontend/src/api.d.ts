// Types for api.js, so TypeScript files (auth.tsx, App.tsx) get checked calls.

export function getToken(): string | null;
export function setToken(token: string | null): void;

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string);
}

export function api<T = unknown>(
  path: string,
  options?: { method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE"; body?: unknown },
): Promise<T>;

export function fetchImageUrl(imageId: number | string, path?: string): Promise<string>;
