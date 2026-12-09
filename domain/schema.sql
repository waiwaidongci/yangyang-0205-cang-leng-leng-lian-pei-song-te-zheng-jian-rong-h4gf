CREATE TABLE cold_lane(
    code TEXT PRIMARY KEY,
    region TEXT NOT NULL,
    cargo TEXT NOT NULL,
    min_c INTEGER NOT NULL,
    max_c INTEGER NOT NULL CHECK(max_c>min_c)
);
CREATE TABLE probe(
    code TEXT PRIMARY KEY,
    lane TEXT NOT NULL REFERENCES cold_lane(code),
    metric TEXT NOT NULL CHECK(metric IN ('temperature','door_count','humidity')),
    priority INTEGER NOT NULL CHECK(priority BETWEEN 1 AND 10),
    mount TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1 CHECK(revision>0),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
    retired_reason TEXT,
    UNIQUE(lane,metric,priority),
    CHECK(enabled=1 OR retired_reason IS NOT NULL)
);
CREATE TABLE calibration(
    probe TEXT NOT NULL REFERENCES probe(code),
    revision INTEGER NOT NULL CHECK(revision>0),
    offset_milli INTEGER NOT NULL CHECK(offset_milli BETWEEN -5000 AND 5000),
    effective INTEGER NOT NULL CHECK(effective>=0),
    certificate TEXT NOT NULL,
    UNIQUE(probe,certificate),
    PRIMARY KEY(probe,revision)
);
CREATE INDEX lane_metric_sources ON probe(lane,metric,enabled,priority);
