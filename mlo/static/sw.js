// Service worker mínimo: sem cache e sem interceptar nenhuma requisição (o áudio com Range passa direto).
// Existe só para o navegador oferecer "Instalar o Tagwise".
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
