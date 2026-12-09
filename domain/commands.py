"仓冷 · 冷链配送特征兼容操作入口。"
from domain import fleet, telemetry, contracts, projection, loadrisk

ALL = ("viewer", "operator", "admin")
TEAM = ("operator", "admin")
ADMIN = ("admin",)

OPERATIONS = {
    'cold-lanes-by-cargo': (fleet.lanes_by_cargo, ALL),
    'quarantine-summary': (telemetry.rejected_by_reason, TEAM),
    'compare-contract-fields': (contracts.diff, ALL),
    'feature-source-trace': (projection.freshness_explanation, ALL),
    'transfer-fitness': (projection.transfer_check, TEAM),
    'loading-review-inbox': (loadrisk.pending_review, TEAM),
    'enroll-cold-lane': (fleet.enroll_lane, ADMIN),
    'install-probe': (fleet.add_sensor, TEAM),
    'approve-calibration': (fleet.calibrate, ADMIN),
    'retire-probe': (fleet.retire, ADMIN),
    'route-profile': (fleet.route_profile, ALL),
    'probe-certifications': (fleet.certifications, TEAM),
    'receive-probe-packet': (telemetry.received, TEAM),
    'quarantined-packets': (telemetry.pending, TEAM),
    'probe-timeline': (telemetry.timeline, TEAM),
    'draft-feature-contract': (contracts.draft, TEAM),
    'set-contract-field': (contracts.field, TEAM),
    'publish-contract': (contracts.publish, ADMIN),
    'client-contract': (contracts.inspect, ALL),
    'read-online-features': (projection.read, ALL),
    'compare-projections': (projection.compare, ALL),
    'feature-fallback-summary': (projection.missing_report, ALL),
    'create-loading-advice': (loadrisk.issue, TEAM),
    'loading-advice': (loadrisk.inspect, TEAM),
    'confirm-loading': (loadrisk.confirm, ADMIN),
    'loading-register': (loadrisk.register, TEAM),
    'explain-loading': (loadrisk.explain, TEAM),
}

NO_REPLAY = frozenset({
    'cold-lanes-by-cargo', 'quarantine-summary', 'compare-contract-fields', 'feature-source-trace',
    'transfer-fitness', 'loading-review-inbox',
    'route-profile',
    'probe-certifications',
    'quarantined-packets',
    'probe-timeline',
    'client-contract',
    'read-online-features',
    'compare-projections',
    'feature-fallback-summary',
    'loading-advice',
    'confirm-loading',
    'loading-register',
    'explain-loading',
})
