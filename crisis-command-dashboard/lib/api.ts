import { authFetch } from "./auth";

// All requests carry the bearer token; 401s trigger one refresh-and-retry (see lib/auth.ts).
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

  assign: async (id: number, data: { personnel_ids?: number[]; resource_ids?: number[] }) => {
    return fetchAPI(`/incidents/${id}/assign`, {
      method: 'POST',
      body: JSON.stringify(data),
    });
  },

  getTimeline: async (id: number) => {
    return fetchAPI(`/incidents/${id}/timeline`);
  },

  addTimelineEvent: async (id: number, data: any) => {
    return fetchAPI(`/incidents/${id}/timeline`, {
      method: 'POST',
      body: JSON.stringify(data),
    });
  },

  uploadFile: async (id: number, file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    return fetchAPI(`/incidents/${id}/upload`, { method: 'POST', body: formData });
  },

  getReviewQueue: async () => fetchAPI('/incidents/review-queue'),

  setTrust: async (id: number, decision: 'confirm' | 'reject', reason?: string) =>
    fetchAPI(`/incidents/${id}/trust`, { method: 'POST', body: JSON.stringify({ decision, reason }) }),

  getVerifications: async (id: number) => fetchAPI(`/incidents/${id}/verifications`),

  getAllAttachments: async (limit = 100) => {
    return fetchAPI(`/attachments?limit=${limit}`);
  },

  getAttachments: async (id: number) => {
    return fetchAPI(`/incidents/${id}/attachments`);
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

  getAvailable: async () => {
    return fetchAPI('/personnel/available');
  },
};

// Auth API
export const authAPI = {
  login: async (data: any) => {
    return fetchAPI('/auth/login', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  },

  logout: async () => {
    return fetchAPI('/auth/logout', {
      method: 'POST',
    });
  },

  getMe: async () => {
    return fetchAPI('/auth/me');
  },

  registerResponder: async (data: any) => {
    return fetchAPI('/auth/register-responder', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }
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

  markAsRead: async (id: number) => {
    return fetchAPI(`/comms/${id}/read`, {
      method: 'PUT',
    });
  },

  getUnread: async (incidentId?: number) => {
    const query = incidentId ? `?incident_id=${incidentId}` : '';
    return fetchAPI(`/comms/unread${query}`);
  },
};

// Analytics API
export const analyticsAPI = {
  getDashboard: async () => {
    return fetchAPI('/analytics/dashboard');
  },

  getIncidentStats: async (days = 30) => {
    return fetchAPI(`/analytics/incidents?days=${days}`);
  },

  getPersonnelEfficiency: async () => {
    return fetchAPI('/analytics/personnel');
  },

  getResourceUtilization: async () => {
    return fetchAPI('/analytics/resources');
  },

  getResponseTime: async (incidentId: number) => {
    return fetchAPI(`/analytics/response-time/${incidentId}`);
  },

  getUnitTimings: async (incidentId: number) => fetchAPI(`/analytics/incidents/${incidentId}/timings`),

  getHeatmap: async (days = 30) => fetchAPI(`/analytics/heatmap?days=${days}`),
};

// Alerts API
export const alertsAPI = {
  getNearby: async (lat: number, lng: number, radius?: number) => {
    const params = new URLSearchParams({ lat: lat.toString(), lng: lng.toString() });
    if (radius) params.append('radius', radius.toString());
    return fetchAPI(`/alerts/nearby?${params.toString()}`);
  },

  create: async (data: any) => {
    return fetchAPI('/alerts', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  },

  checkGeofence: async (lat: number, lng: number) => {
    return fetchAPI('/alerts/geofence/check', {
      method: 'POST',
      body: JSON.stringify({ lat, lng }),
    });
  },

  getGeofenceZones: async (activeOnly = true) => {
    return fetchAPI(`/alerts/geofence?active_only=${activeOnly}`);
  },

  createGeofenceZone: async (data: any) => {
    return fetchAPI('/alerts/geofence', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  },

  deleteGeofenceZone: async (id: number) => fetchAPI(`/alerts/geofence/${id}`, { method: 'DELETE' }),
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

  broadcast: async (data: { title: string; message: string; incident_id?: number; priority?: string }) => {
    return fetchAPI('/notifications/broadcast', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  },
};

// Resources API
export const resourcesAPI = {
  getAll: async (filters?: { status?: string; type?: string; is_public?: boolean }) => {
    const params = new URLSearchParams();
    if (filters?.status) params.append('status', filters.status);
    if (filters?.type) params.append('type', filters.type);
    if (filters?.is_public !== undefined) params.append('is_public', filters.is_public.toString());

    const query = params.toString() ? `?${params.toString()}` : '';
    return fetchAPI(`/resources${query}`);
  },

  getAllPublic: async () => {
    return fetchAPI('/resources/public');
  },

  create: async (data: any) => {
    return fetchAPI('/resources', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  },

  update: async (id: number, data: any) => {
    return fetchAPI(`/resources/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    });
  },
};

// Assignments API (dispatch lifecycle)
export const assignmentsAPI = {
  list: async (filters: { incident_id?: number; personnel_id?: number; active?: boolean } = {}) => {
    const params = new URLSearchParams();
    if (filters.incident_id) params.append('incident_id', String(filters.incident_id));
    if (filters.personnel_id) params.append('personnel_id', String(filters.personnel_id));
    if (filters.active) params.append('active', '1');
    return fetchAPI(`/assignments?${params.toString()}`);
  },
  cancel: async (id: number, reason?: string) =>
    fetchAPI(`/assignments/${id}/cancel`, { method: 'POST', body: JSON.stringify({ reason }) }),
};

// AI status / shadow-mode audit
export const aiAPI = {
  health: async () => fetchAPI('/ai/health'),
  audit: async () => fetchAPI('/ai/audit'),
};

// IoT API
export const iotAPI = {
  getConfigs: async () => {
    return fetchAPI('/iot/configs');
  },
  
  updateConfig: async (data: any) => {
    return fetchAPI('/iot/configs', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  },
  
  getLogs: async (systemId: string, limit = 50) => {
    return fetchAPI(`/iot/logs/${systemId}?limit=${limit}`);
  },
  
  streamData: async (data: any) => {
    return fetchAPI('/iot/stream', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }
};

export default {
  incidents: incidentsAPI,
  personnel: personnelAPI,
  resources: resourcesAPI,
  comms: commsAPI,
  analytics: analyticsAPI,
  alerts: alertsAPI,
  notifications: notificationsAPI,
  iot: iotAPI,
  assignments: assignmentsAPI,
  ai: aiAPI,
};
