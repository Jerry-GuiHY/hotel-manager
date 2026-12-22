import { api } from "./api.js";

const KEY = "hz_current_conference";

let cache = { items: [], loaded: false };

export function getConferenceId() {
  return localStorage.getItem(KEY) || "";
}

export function setConferenceId(id) {
  if (!id) localStorage.removeItem(KEY);
  else localStorage.setItem(KEY, id);
}

export async function conferences(force = false) {
  if (!cache.loaded || force) {
    const data = await api.get("/api/conferences");
    cache.items = data.items || [];
    cache.loaded = true;
    const saved = getConferenceId();
    if (!saved || !cache.items.some((c) => c.conference_id === saved)) {
      const active = cache.items.find((c) => c.status === "active") || cache.items[0];
      if (active) setConferenceId(active.conference_id);
    }
  }
  return cache.items;
}

export async function currentConference(force = false) {
  const items = await conferences(force);
  const id = getConferenceId();
  return items.find((c) => c.conference_id === id) || null;
}

export function pageConference(params) {
  return (params && params.query && params.query.get("conference")) || getConferenceId();
}
