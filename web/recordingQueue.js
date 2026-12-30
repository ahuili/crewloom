// Keep only unacknowledged fragments. Retrying a lost reply must reuse the same request ID and payload.
let database;
function open() {
  if (!database)
    database = new Promise((resolve, reject) => {
      const request = indexedDB.open('crewloom-meeting-outbox', 1);
      request.onupgradeneeded = () => {
        const store = request.result.createObjectStore('pending', { keyPath: 'request' });
        store.createIndex('scope', 'scope');
      };
      request.onerror = () => {
        database = null;
        reject(request.error);
      };
      request.onsuccess = () => {
        const db = request.result;
        db.onversionchange = () => {
          db.close();
          database = null;
        };
        resolve(db);
      };
    });
  return database;
}
async function transact(mode, action) {
  const db = await open();
  return new Promise((resolve, reject) => {
    const tx = db.transaction('pending', mode);
    const result = action(tx.objectStore('pending'));
    tx.oncomplete = () => resolve(result?.result);
    tx.onabort = () => reject(tx.error);
  });
}
function saveRecording(identity, payload, order) {
  return transact('readwrite', (store) =>
    store.put({ ...identity, request: payload.request, order, payload }),
  );
}
async function savedRecordings(scope) {
  const items = await transact('readonly', (store) => store.index('scope').getAll(scope));
  return items.sort((a, b) => a.order - b.order);
}
function clearRecordings(requests) {
  if (!requests.length) return Promise.resolve();
  return transact('readwrite', (store) => {
    for (const key of requests) store.delete(key);
  });
}
export { saveRecording, savedRecordings, clearRecordings };
