const CACHE_NAME = "plift-pwa-v21";
const OFFLINE_URL = "/pwa/offline.html";

// Arquivos essenciais para funcionar offline (shell do aplicativo)
const SHELL_FILES = [
  "/pwa/index.html",
  "/pwa/login.html",
  "/pwa/cadastro.html",
  "/pwa/lojas.html",
  "/pwa/catalogo.html",
  "/pwa/carrinho.html",
  "/pwa/pedido.html",
  "/pwa/pagamento-sucesso.html",
  "/pwa/meus-pedidos.html",
  "/pwa/perfil.html",
  "/pwa/completar-cadastro.html",
  "/pwa/offline.html",
  "/pwa/css/design.css",
  "/pwa/js/api.js",
  "/pwa/js/auth.js",
  "/pwa/js/cadastro.js",
  "/pwa/js/app.js",
  "/pwa/manifest.json",
];

// Instala o Service Worker e faz cache do shell
self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll(SHELL_FILES);
    })
  );
  self.skipWaiting();
});

// Ativa e remove caches antigos
self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => {
      return Promise.all(
        keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))
      );
    })
  );
  self.clients.claim();
});

// Estratégia: rede primeiro (mantém o app sempre atualizado quando há
// internet) com o cache como fallback offline; a API também é rede primeiro.
self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);

  // Requisições para a API do Plift Sys (rede primeiro, com fallback cache)
  if (url.pathname.startsWith("/api/cliente/")) {
    event.respondWith(
      fetch(event.request)
        .then((response) => {
          // Clona a resposta para guardar no cache (só GETs com sucesso)
          if (event.request.method === "GET" && response.ok) {
            const clone = response.clone();
            caches.open(CACHE_NAME).then((cache) => {
              cache.put(event.request, clone);
            });
          }
          return response;
        })
        .catch(() => {
          return caches.match(event.request).then((cached) => {
            if (cached) return cached;
            return new Response(
              JSON.stringify({ ok: false, erro: "Sem conexão com a internet." }),
              { status: 503, headers: { "Content-Type": "application/json" } }
            );
          });
        })
    );
    return;
  }

  // Arquivos estáticos do PWA (rede primeiro, cache como fallback)
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        if (response && response.ok && event.request.method === "GET") {
          const clone = response.clone();
          caches
            .open(CACHE_NAME)
            .then((cache) => cache.put(event.request, clone))
            .catch(() => {});
        }
        return response;
      })
      .catch(() =>
        caches.match(event.request).then((cached) => {
          if (cached) return cached;
          if (event.request.mode === "navigate") {
            return caches.match(OFFLINE_URL);
          }
          return new Response("Recurso não disponível offline.", { status: 404 });
        })
      )
  );
});

// Notificações push (esqueleto - exige servidor de push configurado para funcionar de verdade)
self.addEventListener("push", (event) => {
  if (!event.data) return;
  const data = event.data.json();
  const options = {
    body: data.body || "Você tem um novo pedido no Plift Sys.",
    icon: "/pwa/icons/icon-192x192.png",
    badge: "/pwa/icons/icon-72x72.png",
    tag: "pedido-pwa",
    renotify: true,
    actions: [
      { action: "abrir", title: "Ver pedidos" },
      { action: "fechar", title: "Fechar" },
    ],
  };
  event.waitUntil(self.registration.showNotification(data.title || "Plift Sys", options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  if (event.action === "abrir") {
    event.waitUntil(
      clients.openWindow("/pwa/meus-pedidos.html")
    );
  }
});
