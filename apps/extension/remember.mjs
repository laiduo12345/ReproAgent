// Only the extension worker handles the remembered secret. IndexedDB can
// persist a non-exportable CryptoKey without converting it to a string.
const utf8 = new TextEncoder();
const db = new Promise((resolve, reject) => {
  const request = indexedDB.open("instance-credentials", 1);
  request.onupgradeneeded = () => request.result.createObjectStore("connection");
  request.onsuccess = () => resolve(request.result);
  request.onerror = () => reject(request.error);
});

async function record(mode, operation) {
  const database = await db;
  return new Promise((resolve, reject) => {
    const tx = database.transaction("connection", mode);
    const request = operation(tx.objectStore("connection"));
    tx.oncomplete = () => resolve(request.result);
    tx.onabort = () => reject(tx.error);
  });
}

export async function remember(site, password) {
  const key = await crypto.subtle.generateKey({ name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const data = await crypto.subtle.encrypt({ name: "AES-GCM", iv, additionalData: utf8.encode(site) },
    key, utf8.encode(password));
  await record("readwrite", store => store.put({ site, key, iv, data }, "last"));
}

export async function recall(site) {
  const saved = await record("readonly", store => store.get("last"));
  if (saved?.site !== site) return "";
  const bytes = await crypto.subtle.decrypt({ name: "AES-GCM", iv: saved.iv, additionalData: utf8.encode(site) },
    saved.key, saved.data);
  return new TextDecoder().decode(bytes);
}

export async function forget() {
  await record("readwrite", store => store.delete("last"));
  await chrome.storage.local.remove("remembered");
  await chrome.storage.session.remove("login");
}
