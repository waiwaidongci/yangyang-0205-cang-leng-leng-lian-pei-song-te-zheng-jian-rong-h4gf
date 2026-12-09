CREATE VIEW feature_source_channels AS
    SELECT p.lane,p.code,p.metric,p.priority,p.revision,p.enabled,c.effective
    FROM probe p JOIN calibration c ON c.probe=p.code AND c.revision=p.revision;
CREATE VIEW lane_probe_redundancy AS
    SELECT lane,metric,count(*) AS installed,sum(enabled) AS usable
    FROM probe GROUP BY lane,metric;
CREATE INDEX observation_as_known ON observation(probe,arrived,observed DESC);
CREATE INDEX live_probe_calibration ON probe(lane,metric,revision) WHERE enabled=1;
CREATE INDEX projection_age ON feature_field(contract,max_age,metric);
CREATE VIEW configured_contract_coverage AS
    SELECT contract,count(*) AS field_count,sum(fallback IS NOT NULL) AS optional_defaults
    FROM feature_field GROUP BY contract;
