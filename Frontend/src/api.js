// One place for every call to the Django API.
// Each request carries the login token in the "Authorization" header, which is
// what Django REST Framework's TokenAuthentication checks.

const TOKEN_KEY = "anpr_token";

export const getToken = () => localStorage.getItem(TOKEN_KEY);
export const setToken = (token) =>
  token ? localStorage.setItem(TOKEN_KEY, token) : localStorage.removeItem(TOKEN_KEY);

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function authHeaders() {
  const token = getToken();
  return token ? { Authorization: `Token ${token}` } : {};
}

function firstError(data) {
  // DRF validation errors look like {"plate": ["This field is required."]}
  const value = Object.values(data || {})[0];
  return Array.isArray(value) ? value[0] : null;
}

export async function api(path, { method = "GET", body } = {}) {
  const res = await fetch(`/api${path}`, {
    method,
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401) {
    setToken(null);
    window.dispatchEvent(new Event("auth:expired")); // AuthProvider listens and shows the login page
    throw new ApiError(401, "Your session ended. Sign in again.");
  }
  if (res.status === 204) return null; // e.g. review queue is empty
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, data.detail || firstError(data) || `Request failed (${res.status})`);
  return data;
}

// <img src="..."> can't send headers, so we fetch the image with the token
// and turn it into a temporary local URL the <img> can show.
// `path` is for images that live somewhere else in the API (the Compare page: /compare/images/<id>/file/).
export async function fetchImageUrl(imageId, path = `/images/${imageId}/file/`) {
  const res = await fetch(`/api${path}`, { headers: authHeaders() });
  if (!res.ok) throw new ApiError(res.status, "Image not available");
  return URL.createObjectURL(await res.blob());
}