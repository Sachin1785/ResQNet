import { authFetch } from './auth';

// Every call carries the bearer token and refreshes once on 401 (lib/auth.ts).
async function fetchAPI(endpoint: string, options: RequestInit = {}) {
    return authFetch(endpoint, options);
}

// Incidents API
export const incidentsAPI = {
    getAll: async (filters?: { status?: string; severity?: string; type?: string }) => {
        const params = new URLSearchParams();
        if (filters?.status) params.append('status', filters.status);
        if (filters?.severity) params.append('severity', filters.severity);
        if (filters?.type) params.append('type', filters.type);

        const query = params.toString() ? `?${params.toString()}` : '';
        return fetchAPI(`/incidents${query}`);
    },

    getById: async (id: number) => {
        return fetchAPI(`/incidents/${id}`);
    },

    create: async (data: any) => {
        return fetchAPI('/incidents', {
            method: 'POST',
            body: JSON.stringify(data),
        });
    },

    update: async (id: number, data: any) => {
        return fetchAPI(`/incidents/${id}`, {
            method: 'PUT',
            body: JSON.stringify(data),
        });
    },

    resolve: async (id: number, confirm: boolean = true, action: 'resolve' | 'cancel' = 'resolve', reason?: string) => {
        return fetchAPI(`/incidents/${id}/resolve`, {
            method: 'POST',
            body: JSON.stringify({ confirm, action, reason }),
        });
    },

    uploadFile: async (id: number, file: File) => {
        const formData = new FormData();
        formData.append('file', file);
        return fetchAPI(`/incidents/${id}/upload`, { method: 'POST', body: formData });
    },

    mine: async () => fetchAPI('/incidents?mine=1'),
};

// Alerts API
export const alertsAPI = {
    getNearby: async (lat: number, lng: number, radius?: number) => {
        const params = new URLSearchParams({ lat: lat.toString(), lng: lng.toString() });
        if (radius) params.append('radius', radius.toString());
        return fetchAPI(`/alerts/nearby?${params.toString()}`);
    },

    checkGeofence: async (lat: number, lng: number) => {
        return fetchAPI('/alerts/geofence/check', {
            method: 'POST',
            body: JSON.stringify({ lat, lng }),
        });
    },

    getZones: async (activeOnly = true) => {
        return fetchAPI(`/alerts/geofence?active_only=${activeOnly}`);
    },
};

// Personnel API
export const personnelAPI = {
    getAll: async (filters?: { status?: string; role?: string; incident_id?: number }) => {
        const params = new URLSearchParams();
        if (filters?.status) params.append('status', filters.status);
        if (filters?.role) params.append('role', filters.role);
        if (filters?.incident_id) params.append('incident_id', filters.incident_id.toString());

        const query = params.toString() ? `?${params.toString()}` : '';
        return fetchAPI(`/personnel${query}`);
    },

    getById: async (id: number) => {
        return fetchAPI(`/personnel/${id}`);
    },

    getByUserId: async (userId: number) => {
        return fetchAPI(`/personnel/user/${userId}`);
    },

    getAvailable: async () => {
        return fetchAPI('/personnel/available');
    },

    updateLocation: async (id: number, lat: number, lng: number) => {
        return fetchAPI(`/personnel/${id}/location`, {
            method: 'PUT',
            body: JSON.stringify({ lat, lng }),
        });
    },

    updateStatus: async (id: number, status: string) => {
        return fetchAPI(`/personnel/${id}/status`, {
            method: 'PUT',
            body: JSON.stringify({ status }),
        });
    },

    assign: async (personnelId: number, incidentId: number) => {
        return fetchAPI(`/personnel/${personnelId}/assign`, {
            method: 'POST',
            body: JSON.stringify({ incident_id: incidentId })
        });
    },
};

// Assignment lifecycle (accept -> en route -> on scene -> complete, or decline)
export const assignmentsAPI = {
    mine: async (personnelId: number) => fetchAPI(`/assignments?personnel_id=${personnelId}&active=1`),
    action: async (assignmentId: number, action: 'accept' | 'decline' | 'en-route' | 'on-scene' | 'complete', reason?: string) =>
        fetchAPI(`/assignments/${assignmentId}/${action}`, { method: 'POST', body: JSON.stringify({ reason }) }),
};

// Communications API
export const commsAPI = {
    getIncidentMessages: async (incidentId: number, limit = 100) => {
        return fetchAPI(`/comms/incident/${incidentId}?limit=${limit}`);
    },

    sendMessage: async (data: { incident_id: number; message: string; sender_name?: string }) => {
        return fetchAPI('/comms', {
            method: 'POST',
            body: JSON.stringify(data),
        });
    },
};

// Notifications API
export const notificationsAPI = {
    getAll: async (userId?: number, limit = 50) => {
        const params = new URLSearchParams({ limit: limit.toString() });
        if (userId) params.append('user_id', userId.toString());
        return fetchAPI(`/notifications?${params.toString()}`);
    },

    markAsRead: async (id: number) => {
        return fetchAPI(`/notifications/${id}/read`, {
            method: 'PUT',
        });
    },
};

// Resources API
export const resourcesAPI = {
    getPublic: async () => {
        return fetchAPI('/resources/public');
    },

    getAll: async (filters?: { status?: string; type?: string; is_public?: boolean }) => {
        const params = new URLSearchParams();
        if (filters?.status) params.append('status', filters.status);
        if (filters?.type) params.append('type', filters.type);
        if (filters?.is_public !== undefined) params.append('is_public', filters.is_public.toString());

        const query = params.toString() ? `?${params.toString()}` : '';
        return fetchAPI(`/resources${query}`);
    }
};

// Voice Bot API
export const voiceBotAPI = {
    chat: async (text: string, history: any[] = []) => {
        return fetchAPI('/voice-bot/chat', {
            method: 'POST',
            body: JSON.stringify({ text, history }),
        });
    },

    // Turns the finished conversation into a real incident report (needs GPS).
    finalize: async (history: any[], lat: number, lng: number, clientId: string) =>
        fetchAPI('/voice-bot/finalize', { method: 'POST', body: JSON.stringify({ history, lat, lng, client_id: clientId }) }),
};

export default {
    incidents: incidentsAPI,
    alerts: alertsAPI,
    personnel: personnelAPI,
    comms: commsAPI,
    notifications: notificationsAPI,
    resources: resourcesAPI,
    voiceBot: voiceBotAPI,
    assignments: assignmentsAPI,
};
