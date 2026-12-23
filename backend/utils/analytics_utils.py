from database import get_db_connection
from utils.timeutil import parse

def calculate_response_time(incident_id):
    """Minutes from incident creation to the first unit on scene (from assignments)."""
    conn = get_db_connection()
    try:
        row = conn.execute(
            """SELECT (julianday(MIN(a.on_scene_at)) - julianday(i.created_at)) * 24 * 60 AS minutes
               FROM incidents i JOIN assignments a ON a.incident_id = i.id
               WHERE i.id = ? AND a.on_scene_at IS NOT NULL""",
            (incident_id,),
        ).fetchone()
    finally:
        conn.close()
    if not row or row["minutes"] is None:
        return None
    return round(row["minutes"], 2)


def get_unit_timings(incident_id):
    """Per-unit dispatch -> accept -> en route -> on scene -> completed timings in minutes."""
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """SELECT a.*, p.name FROM assignments a JOIN personnel p ON p.id = a.personnel_id
               WHERE a.incident_id = ? ORDER BY a.id""",
            (incident_id,),
        ).fetchall()
    finally:
        conn.close()

    def mins(a, b):
        if not a or not b:
            return None
        return round((parse(b) - parse(a)).total_seconds() / 60, 2)

    return [
        {
            "assignment_id": r["id"],
            "personnel_id": r["personnel_id"],
            "name": r["name"],
            "state": r["state"],
            "to_accept_min": mins(r["dispatched_at"], r["accepted_at"]),
            "to_scene_min": mins(r["dispatched_at"], r["on_scene_at"]),
            "on_scene_min": mins(r["on_scene_at"], r["completed_at"]),
        }
        for r in rows
    ]


def get_incident_statistics(time_period_days=30):
    """
    Get comprehensive incident statistics
    """
    conn = get_db_connection()
    cursor = conn.cursor()

    window = f"-{int(time_period_days)} days"

    # Total incidents
    cursor.execute('''
        SELECT COUNT(*) as total,
               SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END) as active,
               SUM(CASE WHEN status = 'resolved' THEN 1 ELSE 0 END) as resolved,
               SUM(CASE WHEN severity = 'critical' THEN 1 ELSE 0 END) as critical
        FROM incidents
        WHERE julianday(created_at) >= julianday('now', ?)
    ''', (window,))

    incident_stats = dict(cursor.fetchone())

    # Incidents by type
    cursor.execute('''
        SELECT type, COUNT(*) as count
        FROM incidents
        WHERE julianday(created_at) >= julianday('now', ?)
        GROUP BY type
        ORDER BY count DESC
    ''', (window,))

    incidents_by_type = [dict(row) for row in cursor.fetchall()]

    # Incidents by severity
    cursor.execute('''
        SELECT severity, COUNT(*) as count
        FROM incidents
        WHERE julianday(created_at) >= julianday('now', ?)
        GROUP BY severity
    ''', (window,))

    incidents_by_severity = [dict(row) for row in cursor.fetchall()]

    # Average response time: creation -> first unit on scene
    cursor.execute('''
        SELECT AVG(minutes) AS avg_response_time FROM (
            SELECT (julianday(MIN(a.on_scene_at)) - julianday(i.created_at)) * 24 * 60 AS minutes
            FROM incidents i JOIN assignments a ON a.incident_id = i.id
            WHERE julianday(i.created_at) >= julianday('now', ?) AND a.on_scene_at IS NOT NULL
            GROUP BY i.id
        )
    ''', (window,))
    avg_response = cursor.fetchone()
    avg_response_time = round(avg_response['avg_response_time'], 2) if avg_response['avg_response_time'] else 0

    # Average resolution time (Creation to Resolved status)
    cursor.execute('''
        SELECT AVG(
            (julianday(resolved_at) - julianday(created_at)) * 24 * 60
        ) as avg_resolution_time
        FROM incidents
        WHERE julianday(created_at) >= julianday('now', ?) AND status = 'resolved' AND resolved_at IS NOT NULL
    ''', (window,))

    avg_res = cursor.fetchone()
    avg_resolution_time = round(avg_res['avg_resolution_time'], 2) if avg_res['avg_resolution_time'] else 0

    conn.close()

    return {
        'incident_stats': incident_stats,
        'incidents_by_type': incidents_by_type,
        'incidents_by_severity': incidents_by_severity,
        'avg_response_time_minutes': avg_response_time,
        'avg_resolution_time_minutes': avg_resolution_time,
        'time_period_days': time_period_days
    }

def get_personnel_efficiency():
    """
    Calculate personnel efficiency metrics
    """
    conn = get_db_connection()
    cursor = conn.cursor()

    # Personnel by status
    cursor.execute('''
        SELECT status, COUNT(*) as count
        FROM personnel
        GROUP BY status
    ''')

    personnel_by_status = [dict(row) for row in cursor.fetchall()]

    # Personnel by role
    cursor.execute('''
        SELECT role, COUNT(*) as count,
               SUM(CASE WHEN status = 'on-scene' THEN 1 ELSE 0 END) as active
        FROM personnel
        GROUP BY role
    ''')

    personnel_by_role = [dict(row) for row in cursor.fetchall()]

    # Active assignments
    cursor.execute('''
        SELECT COUNT(DISTINCT assigned_incident_id) as active_assignments
        FROM personnel
        WHERE assigned_incident_id IS NOT NULL
    ''')

    active_assignments = cursor.fetchone()['active_assignments']

    conn.close()

    return {
        'personnel_by_status': personnel_by_status,
        'personnel_by_role': personnel_by_role,
        'active_assignments': active_assignments
    }

def get_resource_utilization():
    """
    Calculate resource utilization metrics
    """
    conn = get_db_connection()
    cursor = conn.cursor()

    # Resources by status
    cursor.execute('''
        SELECT status, COUNT(*) as count
        FROM resources
        GROUP BY status
    ''')

    resources_by_status = [dict(row) for row in cursor.fetchall()]

    # Resources by type
    cursor.execute('''
        SELECT type, COUNT(*) as count,
               SUM(CASE WHEN status = 'deployed' THEN 1 ELSE 0 END) as deployed
        FROM resources
        GROUP BY type
    ''')

    resources_by_type = [dict(row) for row in cursor.fetchall()]

    # Total resources
    cursor.execute('SELECT COUNT(*) as total FROM resources')
    total_resources = cursor.fetchone()['total']

    # Deployed resources
    cursor.execute('SELECT COUNT(*) as deployed FROM resources WHERE status = ?', ('deployed',))
    deployed_resources = cursor.fetchone()['deployed']

    utilization_rate = (deployed_resources / total_resources * 100) if total_resources > 0 else 0

    conn.close()

    return {
        'resources_by_status': resources_by_status,
        'resources_by_type': resources_by_type,
        'total_resources': total_resources,
        'deployed_resources': deployed_resources,
        'utilization_rate': round(utilization_rate, 2)
    }

def get_dashboard_analytics():
    """
    Get comprehensive analytics for dashboard
    """
    return {
        'incidents': get_incident_statistics(),
        'personnel': get_personnel_efficiency(),
        'resources': get_resource_utilization()
    }
