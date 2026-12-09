CREATE TABLE loading_advice(
    reference TEXT PRIMARY KEY,
    lane TEXT NOT NULL REFERENCES cold_lane(code),
    contract INTEGER NOT NULL REFERENCES contract(id),
    observed_at INTEGER NOT NULL CHECK(observed_at>=0),
    risk TEXT NOT NULL CHECK(risk IN ('hold','clear','review')),
    notes TEXT NOT NULL,
    digest TEXT NOT NULL,
    features TEXT NOT NULL,
    signed_by TEXT,
    signed_at INTEGER,
    overseen_by TEXT,
    CHECK(signed_at IS NULL OR signed_at>=observed_at),
    CHECK((signed_by IS NULL)=(signed_at IS NULL)),
    CHECK(risk<>'hold' OR signed_at IS NULL)
);
CREATE INDEX load_check_route ON loading_advice(lane,observed_at,reference);
CREATE INDEX load_check_contract ON loading_advice(contract,risk);
CREATE VIEW pending_load_checks AS
    SELECT reference,lane,contract,risk,observed_at,digest FROM loading_advice
    WHERE signed_at IS NULL;
