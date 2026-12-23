// Offline outbox (IndexedDB). Reports, photos and assignment actions made without a connection
// are queued and replayed when the browser comes back online (and on every app start).
// Each report carries a client-generated `client_id`; the API treats it as an idempotency key,
// so a replay after a flaky connection never creates a second incident.

import { assignmentsAPI, incidentsAPI } from "./api"
import { ApiError } from "./auth"

const DB_NAME = "resqnet-outbox"
const STORE = "items"

export type OutboxItem =
  | { id: string; kind: "report"; createdAt: number; attempts: number; payload: Record<string, any>; photo?: Blob; photoName?: string; incidentId?: number }
  | { id: string; kind: "assignment"; createdAt: number; attempts: number; assignmentId: number; action: string; reason?: string }

type Listener = (pending: number) => void
const listeners = new Set<Listener>()

export function newClientId() {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID()
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`
}

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1)
    req.onupgradeneeded = () => req.result.createObjectStore(STORE, { keyPath: "id" })
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
}

async function tx<T>(mode: IDBTransactionMode, fn: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const db = await openDb()
  return new Promise((resolve, reject) => {
    const t = db.transaction(STORE, mode)
    const req = fn(t.objectStore(STORE))
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
}

export async function pendingItems(): Promise<OutboxItem[]> {
  if (typeof indexedDB === "undefined") return []
  const items = (await tx("readonly", (s) => s.getAll())) as OutboxItem[]
  return items.sort((a, b) => a.createdAt - b.createdAt)
}

async function put(item: OutboxItem) {
  await tx("readwrite", (s) => s.put(item))
  notify()
  requestBackgroundSync()
}

function requestBackgroundSync() {
  if (typeof navigator === "undefined" || !("serviceWorker" in navigator)) return
  navigator.serviceWorker.ready
    .then((reg: any) => reg.sync?.register("resqnet-outbox"))
    .catch(() => undefined) // Background Sync unsupported (e.g. iOS): the online listener covers it
}

async function remove(id: string) {
  await tx("readwrite", (s) => s.delete(id))
  notify()
}

async function notify() {
  const n = (await pendingItems()).length
  listeners.forEach((l) => l(n))
}

export function onOutboxChange(listener: Listener) {
  listeners.add(listener)
  notify()
  return () => {
    listeners.delete(listener)
  }
}

const isNetworkError = (e: unknown) => !(e instanceof ApiError) || e.status >= 500 || e.status === 429

/** Submit a report now if possible, otherwise queue it. Returns the API result or {queued: true}. */
export async function submitReport(payload: Record<string, any>, photo?: File | null) {
  const body = { ...payload, client_id: payload.client_id || newClientId() }
  const item: OutboxItem = { id: body.client_id, kind: "report", createdAt: Date.now(), attempts: 0, payload: body, photo: photo || undefined, photoName: photo?.name }
  if (typeof navigator !== "undefined" && !navigator.onLine) {
    await put(item)
    return { queued: true as const, client_id: body.client_id }
  }
  try {
    const res = await incidentsAPI.create(body)
    if (photo) {
      try {
        await incidentsAPI.uploadFile(res.incident_id, photo)
      } catch (e) {
        if (!isNetworkError(e)) throw e
        await put({ ...item, incidentId: res.incident_id }) // incident exists, photo still pending
      }
    }
    return { queued: false as const, ...res }
  } catch (e) {
    if (!isNetworkError(e)) throw e
    await put(item)
    return { queued: true as const, client_id: body.client_id }
  }
}

export async function queueAssignmentAction(assignmentId: number, action: string, reason?: string) {
  await put({ id: newClientId(), kind: "assignment", createdAt: Date.now(), attempts: 0, assignmentId, action, reason })
}

let flushing = false

/** Replay queued items in order. Items rejected by the server (4xx) are dropped. */
export async function flushOutbox() {
  if (flushing || (typeof navigator !== "undefined" && !navigator.onLine)) return
  flushing = true
  try {
    for (const item of await pendingItems()) {
      try {
        if (item.kind === "report") {
          let incidentId = item.incidentId
          if (!incidentId) {
            const res = await incidentsAPI.create(item.payload) // same client_id: server dedups
            incidentId = res.incident_id
          }
          if (item.photo && incidentId) {
            const file = new File([item.photo], item.photoName || "photo.jpg", { type: item.photo.type || "image/jpeg" })
            await incidentsAPI.uploadFile(incidentId, file)
          }
        } else {
          await assignmentsAPI.action(item.assignmentId, item.action as any, item.reason)
        }
        await remove(item.id)
      } catch (e) {
        if (!isNetworkError(e)) {
          await remove(item.id) // permanent rejection (validation / forbidden / conflict)
        } else {
          await put({ ...item, attempts: item.attempts + 1 } as OutboxItem)
          break // still offline or server down: keep order, retry later
        }
      }
    }
  } finally {
    flushing = false
  }
}

let installed = false

export function installOutboxSync() {
  if (installed || typeof window === "undefined") return
  installed = true
  window.addEventListener("online", () => flushOutbox())
  navigator.serviceWorker?.addEventListener("message", (e: MessageEvent) => {
    if (e.data?.type === "flush-outbox") flushOutbox()
  })
  setInterval(() => flushOutbox(), 30_000)
  flushOutbox()
}
