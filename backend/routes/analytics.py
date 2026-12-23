from flask import Blueprint, jsonify, request

from auth.decorators import STAFF, require_auth
from utils.analytics_utils import (
    get_dashboard_analytics,
    get_incident_statistics,
    get_personnel_efficiency,
    get_resource_utilization,
    calculate_response_time
)

analytics_bp = Blueprint('analytics', __name__)

@analytics_bp.route('/analytics/dashboard', methods=['GET'])
@require_auth(STAFF)
def get_dashboard_stats():
    """Get comprehensive dashboard analytics"""
    analytics = get_dashboard_analytics()

    return jsonify({
        'success': True,
        'analytics': analytics
    })

@analytics_bp.route('/analytics/incidents', methods=['GET'])
@require_auth(STAFF)
def get_incident_analytics():
    """Get incident-specific analytics"""
    time_period = request.args.get('days', type=int, default=30)

    stats = get_incident_statistics(time_period)

    return jsonify({
        'success': True,
        'statistics': stats
    })

@analytics_bp.route('/analytics/personnel', methods=['GET'])
@require_auth(STAFF)
def get_personnel_analytics():
    """Get personnel efficiency analytics"""
    efficiency = get_personnel_efficiency()

    return jsonify({
        'success': True,
        'efficiency': efficiency
    })

@analytics_bp.route('/analytics/resources', methods=['GET'])
@require_auth(STAFF)
def get_resource_analytics():
    """Get resource utilization analytics"""
    utilization = get_resource_utilization()

    return jsonify({
        'success': True,
        'utilization': utilization
    })

@analytics_bp.route('/analytics/response-time/<int:incident_id>', methods=['GET'])
@require_auth(STAFF)
def get_incident_response_time(incident_id):
    """Get response time for a specific incident"""
    response_time = calculate_response_time(incident_id)

    if response_time is None:
        return jsonify({
            'success': False,
            'error': 'Could not calculate response time'
        }), 404

    return jsonify({
        'success': True,
        'incident_id': incident_id,
        'response_time_minutes': response_time
    })


@analytics_bp.route('/analytics/incidents/<int:incident_id>/timings', methods=['GET'])
@require_auth(STAFF)
def get_incident_unit_timings(incident_id):
    """Per-unit dispatch/accept/arrival timings from the assignments table."""
    from utils.analytics_utils import get_unit_timings

    return jsonify({'success': True, 'incident_id': incident_id, 'units': get_unit_timings(incident_id)})


@analytics_bp.route('/analytics/heatmap', methods=['GET'])
@require_auth(STAFF)
def get_heatmap():
    """[lat, lng, weight] points for the dashboard heatmap layer (weight by severity)."""
    from database import db

    days = request.args.get('days', type=int, default=30)
    weights = {'low': 0.25, 'medium': 0.5, 'high': 0.75, 'critical': 1.0}
    with db() as conn:
        rows = conn.execute(
            "SELECT lat, lng, severity, report_count FROM incidents WHERE julianday(created_at) >= julianday('now', ?)",
            (f'-{int(days)} days',),
        ).fetchall()
    points = [[r['lat'], r['lng'], weights.get(r['severity'], 0.5) * min(r['report_count'] or 1, 5)] for r in rows]
    return jsonify({'success': True, 'points': points, 'count': len(points), 'days': days})
