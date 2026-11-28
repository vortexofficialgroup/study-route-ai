// Where the backend lives.
// - VITE_API_URL wins when set (e.g. a separately hosted backend).
// - In local dev, the FastAPI server on port 8000.
// - In a production build, the same site under /api (Vercel rewrites it to the backend).
//   The old default pointed production builds at 127.0.0.1, which is the
//   visitor's own computer, so every upload failed after deploying.
export const API = (
  import.meta.env.VITE_API_URL ?? (import.meta.env.DEV ? "http://127.0.0.1:8000" : "/api")
).replace(/\/$/, "");

// fetch() with readable errors: shows the server's own message when it sends one
export async function apiFetch(path, options = {}) {
  let res;
  try {
    res = await fetch(`${API}${path}`, options);
  } catch {
    throw new Error(
      import.meta.env.DEV
        ? "Cannot reach the backend. Start it with: uvicorn app.main:app --reload"
        : "Cannot reach the server. Check your connection and try again."
    );
  }
  if (!res.ok) {
    let detail = "";
    try {
      const body = await res.clone().json();
      detail = typeof body.detail === "string" ? body.detail : "";
    } catch {}
    if (res.status === 413) detail = "The upload is too large. Keep each file under 4 MB.";
    if (res.status === 404 && !detail) detail = "The server route was not found (check the API URL).";
    throw new Error(detail || `Server error ${res.status}`);
  }
  return res;
}

export const postJSON = (path, data) =>
  apiFetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
