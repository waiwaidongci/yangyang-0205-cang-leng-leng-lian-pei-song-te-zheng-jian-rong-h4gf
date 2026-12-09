CREATE TABLE contract(
    id INTEGER PRIMARY KEY,
    parent INTEGER REFERENCES contract(id),
    note TEXT NOT NULL,
    signed_by TEXT,
    CHECK(parent IS NULL OR parent<id)
);
CREATE TABLE latest_contract(
    slot INTEGER PRIMARY KEY CHECK(slot=1),
    contract INTEGER NOT NULL UNIQUE REFERENCES contract(id)
);
CREATE TABLE feature_field(
    contract INTEGER NOT NULL REFERENCES contract(id),
    metric TEXT NOT NULL CHECK(metric IN ('temperature','door_count','humidity')),
    alias TEXT NOT NULL,
    unit TEXT NOT NULL,
    max_age INTEGER NOT NULL CHECK(max_age BETWEEN 1 AND 720),
    fallback REAL,
    PRIMARY KEY(contract,metric),
    UNIQUE(contract,alias)
);
CREATE INDEX field_metric_versions ON feature_field(metric,contract);
CREATE VIEW published_contract_fields AS
    SELECT c.id,f.metric,f.alias,f.unit,f.max_age,f.fallback,c.signed_by
    FROM contract c JOIN feature_field f ON c.id=f.contract
    WHERE c.signed_by IS NOT NULL;
