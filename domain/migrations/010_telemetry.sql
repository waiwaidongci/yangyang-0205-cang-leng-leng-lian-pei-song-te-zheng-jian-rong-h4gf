CREATE TABLE observation(
    probe TEXT NOT NULL REFERENCES probe(code),
    sequence INTEGER NOT NULL CHECK(sequence>0),
    observed INTEGER NOT NULL CHECK(observed>=0),
    arrived INTEGER NOT NULL CHECK(arrived>=0),
    calibration INTEGER NOT NULL CHECK(calibration>0),
    checksum TEXT NOT NULL,
    normalized REAL,
    quarantine TEXT,
    CHECK((normalized IS NULL)=(quarantine IS NOT NULL)),
    PRIMARY KEY(probe,sequence)
);
CREATE INDEX latest_probe_time ON observation(probe,observed DESC,sequence DESC);
CREATE INDEX probe_pending_review ON observation(probe,sequence) WHERE quarantine IS NOT NULL;
CREATE INDEX valid_probe_readings ON observation(probe,calibration,observed) WHERE quarantine IS NULL;
CREATE VIEW observed_quarantine_summary AS
    SELECT probe,quarantine,count(*) AS packets,min(arrived) AS first_time,max(arrived) AS last_time
    FROM observation WHERE quarantine IS NOT NULL GROUP BY probe,quarantine;
