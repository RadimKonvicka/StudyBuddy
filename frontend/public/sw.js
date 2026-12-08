// Service worker: aplikace jde nainstalovat na telefon a bez internetu ukáže naposledy otevřené
// stránky (data z API se ale bez internetu nenačtou) nebo stránku „Jsi offline“.
// Volání backendu (jiná adresa na Renderu) se vůbec nezachytávají – jdou vždy přímo na server.
const CACHE = "studybuddy-v1";
const SHELL = ["/offline.html", "/favicon.svg", "/manifest.webmanifest", "/icons/icon-192.png"];

// Klíč stránky v cache: jen cesta bez lomítka na konci (/lesson i /lesson/ je stejná stránka).
const pageKey = (url) => new URL(url).pathname.replace(/(.)\/$/, "$1");

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)));
  self.skipWaiting();
});

// stará verze cache po aktualizaci aplikace pryč
self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== location.origin) return;

  // Stránky: vždy nejdřív ze sítě (ať je aplikace aktuální), bez sítě z cache, jinak offline stránka.
  // Klíčem je jen cesta, protože stránka je pro každé ?id= stejná – data si načte z API.
  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request)
        .then((response) => {
          if (response.ok) {
            const copy = response.clone();
            caches.open(CACHE).then((cache) => cache.put(pageKey(response.url || request.url), copy));
          }
          return response;
        })
        .catch(async () => (await caches.match(pageKey(request.url))) || caches.match("/offline.html")),
    );
    return;
  }

  // Skripty a styly z /_astro/ mají v názvu otisk obsahu a nemění se → stačí je stáhnout jednou.
  if (url.pathname.startsWith("/_astro/") || url.pathname.startsWith("/icons/")) {
    event.respondWith(
      caches.match(request).then((cached) => cached || fetch(request).then((response) => {
        if (response.ok) {
          const copy = response.clone();
          caches.open(CACHE).then((cache) => cache.put(request, copy));
        }
        return response;
      })),
    );
  }
});
