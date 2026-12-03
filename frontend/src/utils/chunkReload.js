// After a server update the screen files get new names; a tab opened before
// the update still asks for the old ones and fails ("Failed to fetch
// dynamically imported module", 3 Dec 2026). Reload the tab once to pick up
// the new files - the login stays (it lives in this tab's sessionStorage).
const KEY = "dx_chunk_reload_at";

export const isChunkError = (e) =>
  /dynamically imported module|Importing a module script failed|error loading dynamically imported|Unable to preload CSS/i
    .test(String(e?.message || e || ""));

// true when a reload was started; false if one was tried in the last 30 s
// (then the error shows, so a real fault never loops).
export function reloadForNewVersion() {
  try {
    const last = Number(sessionStorage.getItem(KEY) || 0);
    if (Date.now() - last < 30000) return false;
    sessionStorage.setItem(KEY, String(Date.now()));
  } catch { /* private mode - still reload once */ }
  window.location.reload();
  return true;
}

export function installChunkReload() {
  window.addEventListener("vite:preloadError", (ev) => {
    if (reloadForNewVersion()) ev.preventDefault();
  });
}
